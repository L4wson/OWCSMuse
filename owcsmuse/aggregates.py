"""Refresh and read helpers for the aggregation layer (migrations/003_aggregates.sql)."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import psycopg

from .log import get_logger, log_event

log = get_logger("owcsmuse.aggregates")

# Refresh order matters only in that entity_names is independent; the rest read
# the fact views directly. Kept explicit so the runbook and the code agree.
MATERIALIZED_VIEWS: tuple[str, ...] = (
    "fact_lan_player_maps",     # 061: before every aggregate over fact_player_maps, which reads it
    "agg_player_stats",
    "agg_player_season",
    "agg_player_stat_long",
    "stat_coverage",
    "stat_coverage_season",
    "agg_team_matches",
    "agg_team_maps",
    "agg_head_to_head",
    "agg_map_modes",
    "fact_player_map_results",   # before fact_player_versus, which pairs its rows (045)
    "fact_player_versus",
    "agg_org_versus_maps",
    "entity_names",
    "source_capabilities",
    "fact_hero_bans",            # 051: reads only plain views and tables (series, liquipedia_bans), so it can go last
)


def refresh(conn: psycopg.Connection, views: Optional[list[str]] = None) -> dict[str, float]:
    """REFRESH MATERIALIZED VIEW for each aggregate; returns seconds per view."""
    timings: dict[str, float] = {}
    for name in views or MATERIALIZED_VIEWS:
        if name not in MATERIALIZED_VIEWS:
            raise ValueError(f"unknown materialized view: {name}")
        t0 = time.perf_counter()
        try:
            with conn.cursor() as cur:
                cur.execute(f"REFRESH MATERIALIZED VIEW {name}")
            conn.commit()
        except Exception:
            conn.rollback()
            log_event(log, logging.ERROR, "refresh_failed", view=name, exc_info=True)
            raise
        timings[name] = round(time.perf_counter() - t0, 3)
        log_event(log, logging.INFO, "refreshed", view=name, seconds=timings[name])
    return timings


def stat_coverage_summary(conn: psycopg.Connection, stat: str, season: Optional[int] = None,
                          championship_id: Optional[str] = None, player_id: Optional[str] = None,
                          team_id: Optional[str] = None, map_name: Optional[str] = None,
                          game_mode: Optional[str] = None, region: Optional[str] = None) -> dict[str, Any]:
    """Coverage of `stat` within exactly the slice given, not the whole warehouse.

    The same answer as the SQL function stat_coverage_summary() (a test holds the two equal), read once from the tables
    under fact_player_maps. The function reads the view, which looks up both teams' identity for every row, and keeps
    every column of it, to count one stat: 1.9 s of every player leaderboard, against 0.05 s here.
    """
    clauses, lan, params, words = [], [], [], []
    for word, column, value in (("season", "c.season", season), ("championship", "m.championship_id", championship_id),
                                ("player", "mp.player_id", player_id), ("team", "mp.team_id", team_id),
                                ("map", "r.map_name", map_name), ("mode", "r.game_mode", game_mode),
                                ("region", "c.scope_region", region)):
        if value is not None:
            clauses.append(f"AND {column} = %s")
            lan.append(f"AND o.{'region' if word == 'region' else column.split('.')[1]} = %s")
            params.append(value)
            words.append(f"{word} {value}")
    with conn.cursor() as cur:
        cur.execute(
            f"""WITH scope AS (
                    SELECT c.season, match_time(m.started_at, m.finished_at, m.configured_at, m.scheduled_at) AS at,
                           stat_num(mp.stats ->> %s) IS NOT NULL AS has
                      FROM match_players mp
                      JOIN match_rounds r ON r.match_id = mp.match_id AND r.round_number = mp.round_number
                      JOIN matches m ON m.match_id = mp.match_id
                      JOIN championships c ON c.championship_id = m.championship_id
                     WHERE m.ingest_state = 'complete' AND c.include
                       AND NOT EXISTS (SELECT 1 FROM phantom_maps p
                                        WHERE p.match_id = mp.match_id AND p.round_number = mp.round_number)
                       {' '.join(clauses)}
                    UNION ALL       -- the LAN maps whose stats are from LAN pages (061)
                    SELECT o.season, o.started_at, stat_num(o.stats ->> %s) IS NOT NULL
                      FROM fact_lan_player_maps o WHERE true {' '.join(lan)}),
                 seasons AS (SELECT season, bool_or(has) AS has FROM scope WHERE season IS NOT NULL GROUP BY season)
                SELECT %s::text AS stat_key, stat_kind(%s) AS stat_kind,
                       count(*) AS maps_total, count(*) FILTER (WHERE has) AS maps_with_stat,
                       CASE WHEN count(*) > 0 THEN round(100.0 * count(*) FILTER (WHERE has) / count(*), 1) ELSE 0 END
                           AS coverage_pct,
                       (SELECT array_agg(season ORDER BY season) FROM seasons WHERE has) AS seasons_with_stat,
                       (SELECT array_agg(season ORDER BY season) FROM seasons WHERE NOT has) AS seasons_without_stat,
                       min(at) FILTER (WHERE has) AS first_at, max(at) FILTER (WHERE has) AS last_at,
                       %s::text AS slice
                  FROM scope""",
            [stat, *params, stat, *params, stat, stat, ", ".join(words)],
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else {}


def stat_leaderboard(conn: psycopg.Connection, stat: str, season: Optional[int] = None,
                     championship_id: Optional[str] = None, min_maps: int = 1, limit: int = 20,
                     order: str = "total") -> dict[str, Any]:
    """Leaderboard rows plus the coverage summary for the same slice, always together."""
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM stat_leaderboard(%s, %s, %s, %s, %s, %s)",
                    (stat, season, championship_id, min_maps, limit, order))
        rows = [dict(r) for r in cur.fetchall()]
    conn.commit()
    summary = stat_coverage_summary(conn, stat, season, championship_id)
    return {"stat": stat, "season": season, "championship_id": championship_id, "coverage": summary, "rows": rows}


def available_stats(conn: psycopg.Connection, season: Optional[int] = None,
                    include_non_numeric: bool = False) -> list[dict[str, Any]]:
    """Stat availability per season. Non-numeric keys (Role, Team, ...) are hidden by
    default because they can never be a metric."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT season, stat_key, stat_kind, rows_with_stat, rows_total, coverage_pct,
                   championships_with_stat, championships_total
            FROM stat_coverage_season
            WHERE (%s::int IS NULL OR season = %s)
              AND (%s OR stat_kind <> 'non_numeric')
            ORDER BY season, stat_kind, stat_key
            """,
            (season, season, include_non_numeric),
        )
        rows = [dict(r) for r in cur.fetchall()]
    conn.commit()
    return rows
