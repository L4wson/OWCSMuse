"""Postgres connection, plain-SQL migrations, and the raw payload store."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .log import get_logger, log_event

log = get_logger("owcsmuse.db")

_MIGRATION_RE = re.compile(r"^(\d+)_.+\.sql$")


_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _check_ident(schema: str) -> str:
    if not _IDENT_RE.match(schema):
        raise ValueError(f"invalid schema name: {schema!r}")
    return schema


def connect(database_url: str, autocommit: bool = False, schema: str = "public",
            connect_timeout: Optional[int] = None, statement_timeout_seconds: Optional[float] = None) -> psycopg.Connection:
    """Open a connection with search_path pinned to `schema` for the whole session.

    Pinning explicitly (rather than relying on the server default of
    "$user", public) keeps every unqualified table name in our SQL inside one
    known schema. On Supabase that is `public`; the integration tests use a
    scratch schema.

    The API passes both timeouts, so a stalled database or a refresh's lock cannot hold its few connections for good.
    The CLI passes neither: a refresh or a migration may run for minutes. It resets the statement timeout instead,
    since a pooler may hand it a server session the API has just used.
    """
    extra = {} if connect_timeout is None else {"connect_timeout": connect_timeout}
    conn = psycopg.connect(database_url, row_factory=dict_row, autocommit=autocommit, **extra)
    conn.execute(f"SET search_path TO {_check_ident(schema)}")
    conn.execute("RESET statement_timeout" if statement_timeout_seconds is None
                 else f"SET statement_timeout = {int(statement_timeout_seconds * 1000)}")
    if not autocommit:
        conn.commit()
    return conn


def migrate(conn: psycopg.Connection, migrations_dir: str | Path, schema: str = "public") -> list[str]:
    """Apply every migrations/NNN_*.sql not yet recorded, in order, inside `schema`.

    Each migration runs in its own transaction with `SET LOCAL search_path`
    so its objects land in `schema` explicitly, and `{{schema}}` in its text is
    replaced by that schema. Returns applied file names.
    """
    schema = _check_ident(schema)
    path = Path(migrations_dir)
    with conn.cursor() as cur:
        cur.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        cur.execute(f"SET LOCAL search_path TO {schema}")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version    text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        cur.execute("SELECT version FROM schema_migrations")
        done = {r["version"] for r in cur.fetchall()}
    conn.commit()

    files = sorted(p for p in path.iterdir() if _MIGRATION_RE.match(p.name)) if path.exists() else []
    applied: list[str] = []
    for f in files:
        if f.name in done:
            continue
        # `{{schema}}` in a migration is the schema it runs in: a LANGUAGE sql function body that names a table must
        # qualify it (PostgreSQL 17 plans a materialized-view refresh under search_path = pg_catalog, pg_temp, and
        # re-parses such bodies by name), and the schema is configuration, not something a migration may hard-code.
        sql = f.read_text(encoding="utf-8").replace("{{schema}}", schema)
        try:
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL search_path TO {schema}")
                cur.execute(sql)
                cur.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (f.name,))
            conn.commit()
        except Exception:
            conn.rollback()
            log_event(log, logging.ERROR, "migration_failed", migration=f.name, exc_info=True)
            raise
        applied.append(f.name)
        log_event(log, logging.INFO, "migration_applied", migration=f.name)
    return applied


class RawPayloadStore:
    """Writes every FACEIT or Liquipedia response to raw_payloads.

    Use a dedicated autocommit connection so the payload is durable even if the
    processing transaction that follows it fails.
    """

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn

    def store(
        self,
        *,
        endpoint: str,
        params: dict[str, Any],
        http_status: int,
        payload: Any,
        body_text: Optional[str],
        fetched_at: datetime,
        match_id: Optional[str] = None,
        championship_id: Optional[str] = None,
        headers: Optional[dict[str, str]] = None,
        source: str = "faceit",
    ) -> int:
        """The row id holding this response. A FACEIT 200 response identical to the latest stored one for the same
        endpoint, params and match is not stored again (050): that row records the sighting (`last_seen_at`,
        `times_seen`) and its id is returned, so every reader of the latest payload sees the same content. Liquipedia
        responses are always stored, because its hourly request budget counts the rows."""
        if source == "faceit" and http_status == 200 and payload is not None:
            with self.conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE raw_payloads SET last_seen_at = %s, times_seen = times_seen + 1
                     WHERE id = (SELECT id FROM raw_payloads
                                  WHERE source = 'faceit' AND endpoint = %s AND params = %s
                                    AND match_id IS NOT DISTINCT FROM %s
                                  ORDER BY fetched_at DESC, id DESC LIMIT 1)
                       AND http_status = 200 AND payload = %s
                    RETURNING id
                    """,
                    (fetched_at, endpoint, Jsonb(params), match_id, Jsonb(payload)),
                )
                same = cur.fetchone()
            if same:
                if not self.conn.autocommit:
                    self.conn.commit()
                return int(same["id"])
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO raw_payloads
                    (endpoint, params, http_status, payload, body_text, fetched_at, match_id, championship_id, headers, source)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    endpoint,
                    Jsonb(params),
                    http_status,
                    Jsonb(payload) if payload is not None else None,
                    body_text,
                    fetched_at,
                    match_id,
                    championship_id,
                    Jsonb(dict(headers)) if headers else None,
                    source,
                ),
            )
            row = cur.fetchone()
        if not self.conn.autocommit:
            self.conn.commit()
        return int(row["id"])

    def latest(self, endpoint: str, *, match_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Most recent successful payload for an endpoint (used by `reprocess`)."""
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, payload, fetched_at
                FROM raw_payloads
                WHERE endpoint = %s AND http_status = 200 AND (%s::text IS NULL OR match_id = %s)
                ORDER BY fetched_at DESC, id DESC
                LIMIT 1
                """,
                (endpoint, match_id, match_id),
            )
            return cur.fetchone()
