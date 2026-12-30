"""The rows behind an answer: the aggregate is the claim, these are the proof.

Every answer that summarises something carries the individual rows that produce
it, at the grain the claim was made at - a map record returns each map, a series
record returns each series - newest first, paged. The rows come from the same
fact views the aggregate was computed from and carry the same filters, so a
reader can add them up and get the number back.

Only this module and `compile.py` produce SQL, and every value here is a bound
parameter.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import psycopg

from ..regions import region_filter
from .columns import describe
from .compile import Resolved, _group, _where, side_clause
from .schema import DERIVED_METRICS
from .validate import Validated

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 200

# A match room on FACEIT: the primary source for any row shown.
MATCH_URL = "'https://www.faceit.com/en/ow2/room/' || {col}"


@dataclass
class EvidenceQuery:
    sql: str
    params: list[Any]
    grain: str                       # map | series
    description: str


@dataclass
class Evidence:
    available: bool = False
    grain: Optional[str] = None
    description: Optional[str] = None
    rows: list[dict[str, Any]] = field(default_factory=list)
    page: int = 1
    page_size: int = DEFAULT_PAGE_SIZE
    total_rows: int = 0
    total_pages: int = 0
    has_more: bool = False
    columns: list[dict[str, Any]] = field(default_factory=list)   # {key, label, type} per shown column
    expanded_for: Optional[dict[str, Any]] = None   # which ranked row these rows belong to
    expandable_by: Optional[str] = None             # the column a UI passes back as evidence_for
    reason: Optional[str] = None                    # why there are no rows

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def clamp_page(page: Optional[int], page_size: Optional[int]) -> tuple[int, int]:
    p = max(1, int(page or 1))
    size = int(page_size or DEFAULT_PAGE_SIZE)
    return p, max(1, min(size, MAX_PAGE_SIZE))


# --------------------------------------------------------------- row templates

_PLAYER_MAP_COLUMNS = """
    s.match_id, s.round_number, s.started_at AS played_at, s.season,
    s.championship_id, championship_display_name(c.name) AS competition,
    s.display_name AS team, s.opponent_display_name AS opponent,
    s.map_name, s.game_mode,
    CASE WHEN mr.team1_team_id = s.team_id THEN mr.team1_score WHEN mr.match_id IS NOT NULL THEN mr.team2_score
         WHEN s.map_won THEN GREATEST(lr.score1, lr.score2) ELSE LEAST(lr.score1, lr.score2) END AS score,
    CASE WHEN mr.team1_team_id = s.team_id THEN mr.team2_score WHEN mr.match_id IS NOT NULL THEN mr.team1_score
         WHEN s.map_won THEN LEAST(lr.score1, lr.score2) ELSE GREATEST(lr.score1, lr.score2) END AS opponent_score,
    CASE WHEN s.map_won THEN 'won' WHEN s.map_drawn THEN 'drawn' ELSE 'lost' END AS result,
    s.role, s.eliminations, s.deaths, s.assists, s.damage_dealt, s.healing_done, s.damage_mitigated
"""

# A map in a player's record, which counts a map with no player row too (045: from the series' line-up, so no role and no
# stats). A series only Liquipedia has is `lp:<objectname>`: its page is the source, and its score has no FACEIT round.
_PLAYER_RECORD_COLUMNS = """
    s.match_id, s.round_number, s.started_at AS played_at, s.season,
    s.championship_id, championship_display_name(c.name) AS competition,
    s.display_name AS team, s.opponent_display_name AS opponent,
    s.map_name, s.game_mode,
    CASE WHEN mr.team1_team_id = s.team_id THEN mr.team1_score WHEN mr.match_id IS NOT NULL THEN mr.team2_score
         WHEN s.won THEN GREATEST(lr.score1, lr.score2) ELSE LEAST(lr.score1, lr.score2) END AS score,
    CASE WHEN mr.team1_team_id = s.team_id THEN mr.team2_score WHEN mr.match_id IS NOT NULL THEN mr.team1_score
         WHEN s.won THEN LEAST(lr.score1, lr.score2) ELSE GREATEST(lr.score1, lr.score2) END AS opponent_score,
    CASE WHEN s.won THEN 'won' WHEN s.drawn THEN 'drawn' ELSE 'lost' END AS result,
    coalesce(mp.role, ow.role) AS role, s.eliminations, s.deaths, s.assists, s.damage_dealt, s.healing_done, s.damage_mitigated
"""

# the map's score, oriented to the player's side, from its round: FACEIT's, or Liquipedia's for a LAN map; and for a LAN
# map with player stats, their LAN row
_MAP_JOINS = """
    LEFT JOIN match_rounds mr ON mr.match_id = s.match_id AND mr.round_number = s.round_number
    LEFT JOIN liquipedia_matches lm ON s.match_id LIKE 'lp:%%' AND lm.objectname = substr(s.match_id, 4)
    LEFT JOIN liquipedia_rounds lr ON lr.lp_objectname = lm.objectname AND lr.round_number = s.round_number
    LEFT JOIN fact_lan_player_maps ow ON ow.match_id = s.match_id AND ow.round_number = s.round_number
                                      AND ow.player_id = s.player_id
"""

_PLAYER_RECORD_JOINS = _MAP_JOINS + """
    LEFT JOIN match_players mp ON mp.match_id = s.match_id AND mp.round_number = s.round_number AND mp.player_id = s.player_id
"""

# a player row's source link: the Liquipedia page of a series only Liquipedia has, else the FACEIT room
_ROW_URL = f"coalesce(lm.page_url, {MATCH_URL.format(col='s.match_id')})"

_TEAM_MAP_COLUMNS = """
    s.match_id, s.round_number, s.started_at AS played_at, s.season,
    s.championship_id, championship_display_name(c.name) AS competition,
    s.display_name AS team, s.opponent_display_name AS opponent,
    s.map_name, s.game_mode,
    s.score AS score, s.opp_score AS opponent_score,
    CASE WHEN s.won THEN 'won' WHEN s.drawn THEN 'drawn' ELSE 'lost' END AS result,
    s.sources
"""

_TEAM_SERIES_COLUMNS = """
    s.match_id, NULL::int AS round_number, s.started_at AS played_at, s.season,
    s.championship_id, championship_display_name(c.name) AS competition,
    s.display_name AS team, s.opponent_display_name AS opponent,
    s.best_of, s.map_wins AS score, s.map_losses AS opponent_score,
    CASE WHEN s.won THEN 'won' ELSE 'lost' END AS result,
    (s.ingest_state = 'complete' OR EXISTS (SELECT 1 FROM fact_lan_player_maps o WHERE o.match_id = s.match_id))
        AS map_stats_recorded,
    s.sources
"""

# A map row belonging to no one in particular: one row per map rather than one
# per side, so a warehouse-wide breakdown can still be read back map by map.
_NEUTRAL_MAP_INNER = """
    SELECT DISTINCT ON (s.match_id, s.round_number)
        s.match_id, s.round_number, s.started_at AS played_at, s.season,
        s.championship_id, championship_display_name(c.name) AS competition,
        s.display_name AS team, s.opponent_display_name AS opponent,
        s.map_name, s.game_mode, s.score, s.opp_score AS opponent_score,
        CASE WHEN s.drawn THEN 'draw' WHEN s.won THEN s.display_name ELSE s.opponent_display_name END AS winner
      FROM fact_team_maps s JOIN championships c ON c.championship_id = s.championship_id
     WHERE {where}
     ORDER BY s.match_id, s.round_number, s.team_id
"""

_ORDER = " ORDER BY played_at DESC NULLS LAST, match_id DESC, round_number NULLS FIRST"


def _paged(select: str, from_where: str, select_params: list[Any], where_params: list[Any],
           page: int, page_size: int, url: Optional[str] = None) -> tuple[str, list[Any]]:
    """One statement that returns the page and the size of the whole set.

    `url` is the column holding the row's source link; the default builds the FACEIT room URL from the match id.
    A player-grain row's is `_ROW_URL`. Team-grain rows come from `series` and carry `source_url`, the
    FACEIT room or, for a Liquipedia-only series, the Liquipedia page.
    """
    if page_size >= ALL_ROWS:
        # answer_matches asks for every row only to read their match ids: the same rows, without the window count, the
        # sort and the paging, which made the planner materialize each view whole - one 3.5 s query per ranked row, a
        # 10-row player leaderboard 36 s (2026-10-09).
        return f"SELECT DISTINCT s.match_id AS match_id FROM {from_where}", list(where_params)
    sql = (f"SELECT {select}, {url or MATCH_URL.format(col='s.match_id')} AS match_url, "
           f"count(*) OVER () AS total_rows FROM {from_where}{_ORDER} LIMIT %s OFFSET %s")
    return sql, select_params + where_params + [page_size, (page - 1) * page_size]


def _is(column: str, value: Any) -> str:
    """This entity's rows; for a list of them (answer_matches), all of theirs at once."""
    return f"{column} = ANY(%s)" if isinstance(value, list) else f"{column} = %s"


def _filters(v: Validated, *, map_mode: bool = True) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    f = v.query.filters
    _where(clauses, params, "s.season", f.season)
    _where(clauses, params, "s.championship_id", v.championship_ids or None)
    if map_mode:
        _where(clauses, params, "s.map_name", v.map_name)
        _where(clauses, params, "s.game_mode", v.mode_name)
    region_filter(clauses, params, v.query, "s.")
    return clauses, params


def _from(table: str, clauses: list[str], joins: str = "") -> str:
    return (f"{table} s JOIN championships c ON c.championship_id = s.championship_id {joins}"
            "WHERE " + " AND ".join(clauses))


def _player_maps(v: Validated, player_id: str, extra: list[str], extra_params: list[Any],
                 page: int, page_size: int, stat_key: Optional[str] = None) -> tuple[str, list[Any]]:
    select = _PLAYER_MAP_COLUMNS
    select_params: list[Any] = []
    if stat_key:
        select = select + ", stat_num(s.stats ->> %s) AS stat_value, %s AS stat_key"
        select_params = [stat_key, stat_key]
    clauses, params = _filters(v)
    clauses = [_is("s.player_id", player_id)] + clauses + extra
    params = [player_id] + params + extra_params
    # the map's score, oriented to the player's side, straight from its round: fact_team_maps carries the same two
    # numbers but is a view over the whole series view, built once per query (3-5 s for a player on an org's team).
    # A player row is never on a phantom map (check: phantom_map_isolation), the one row fact_team_maps leaves out.
    # Only shown, never filtered on, so the match ids alone (answer_matches) skip it.
    joins = "" if page_size >= ALL_ROWS else _MAP_JOINS
    return _paged(select, _from("fact_player_maps", clauses, joins), select_params, params, page, page_size, url=_ROW_URL)


def _player_record_maps(v: Validated, table: str, player_id: str, extra: str, extra_param: Any,
                        page: int, page_size: int) -> tuple[str, list[Any]]:
    """The maps of a player's record against someone, from the table the record itself was counted on (compile, versus)."""
    clauses, params = _filters(v)
    joins = "" if page_size >= ALL_ROWS else _PLAYER_RECORD_JOINS       # only shown, never filtered on
    return _paged(_PLAYER_RECORD_COLUMNS, _from(table, ["s.player_id = %s", extra] + clauses, joins), [], [player_id, extra_param] + params, page, page_size,
                  url=_ROW_URL)


def _slice_clauses(v: Validated, r: Resolved, by_player: bool) -> tuple[list[str], list[Any]]:
    """What else the claim was cut by: the group, and for a player's numbers his role and the team he played them for.
    The same clauses compile.py puts on the claim."""
    clauses: list[str] = []
    params: list[Any] = []
    if by_player:
        _where(clauses, params, "s.role", v.query.filters.role)
        _where(clauses, params, "s.org_key", r.org_key(r.team_id, r.subject_type))
    _group(clauses, params, "s", v.query.filters.group)
    return clauses, params


def _team_maps(v: Validated, org_key: str, extra: list[str], extra_params: list[Any],
               page: int, page_size: int) -> tuple[str, list[Any]]:
    clauses, params = _filters(v)
    clauses = [_is("s.org_key", org_key)] + clauses + extra
    params = [org_key] + params + extra_params
    return _paged(_TEAM_MAP_COLUMNS, _from("fact_team_maps", clauses), [], params, page, page_size, url="s.source_url")


def _neutral_maps(v: Validated, extra: list[str], extra_params: list[Any],
                  page: int, page_size: int) -> tuple[str, list[Any]]:
    clauses, params = _filters(v)
    clauses = (clauses + extra) or ["true"]
    inner = _NEUTRAL_MAP_INNER.format(where=" AND ".join(clauses))
    return _paged("s.*", f"({inner}) s", [], params + extra_params, page, page_size)


def _team_series(v: Validated, column: str, value: str, extra: list[str], extra_params: list[Any],
                 page: int, page_size: int) -> tuple[str, list[Any]]:
    clauses, params = _filters(v, map_mode=False)
    clauses = [_is(f"s.{column}", value)] + clauses + extra
    params = [value] + params + extra_params
    return _paged(_TEAM_SERIES_COLUMNS, _from("fact_team_matches", clauses), [], params, page, page_size, url="s.source_url")


def _entity_maps(v: Validated, kind: Optional[str], entity_id: str, extra: list[str], extra_params: list[Any],
                 page: int, page_size: int, stat_key: Optional[str]) -> tuple[str, list[Any]]:
    if kind == "player":
        return _player_maps(v, entity_id, extra, extra_params, page, page_size, stat_key)
    return _team_maps(v, entity_id, extra, extra_params, page, page_size)


def _pairing_series(v: Validated, r: Resolved, page: int, page_size: int, only: Optional[list[str]] = None,
                    url: Optional[str] = None) -> tuple[str, list[Any]]:
    """The series with the two named sides on opposite sides, by the clauses the record itself is counted on."""
    a_sql, a_params = side_clause(r.subject_id, r.subject_type, r, "team_id")
    b_sql, b_params = side_clause(r.opponent_id, r.opponent_type, r, "opponent_team_id")
    clauses, params = _filters(v, map_mode=False)
    return _paged(_TEAM_SERIES_COLUMNS, _from("fact_team_matches", (only or []) + [a_sql, b_sql] + clauses), [],
                  a_params + b_params + params, page, page_size, url=url)


def compile_missing_series(v: Validated, r: Resolved, page: int, page_size: int) -> Optional[EvidenceQuery]:
    """The series two entities played whose maps FACEIT never recorded.

    When a map record comes back empty because the stats are missing rather than
    because the pairing never happened, these rows are the proof of that: real
    series, real results, no maps.
    """
    if not (r.subject_id and r.opponent_id):
        return None
    sql, params = _pairing_series(v, r, page, page_size, only=["s.ingest_state = 'result_only'"])
    return EvidenceQuery(sql, params, "series", "series they played whose maps FACEIT never recorded")


# ------------------------------------------------------------------ compilation

# Metrics whose claim is about maps rather than series. Mirrors the aggregate
# compiler's choice of agg_team_maps over agg_team_matches.
_MAP_GRAIN_METRICS = frozenset({"map_wins", "map_losses", "map_win_rate", "maps"})


def is_map_grain(v: Validated) -> bool:
    """Whether the claim is about maps rather than series."""
    return bool(v.map_name or v.mode_name) or (v.query.metric in _MAP_GRAIN_METRICS)


def _subject_from(r: Resolved, expand: Optional[dict[str, Any]]) -> tuple[Optional[str], Optional[str]]:
    """(kind, id) of whoever the rows should be about: the ranked row when expanding, else the subject."""
    if expand and expand.get("id") and expand.get("type") in ("player", "org", "team"):
        return expand["type"], expand["id"]
    if r.player_id and r.subject_type == "player":
        return "player", r.player_id
    if r.team_id:
        return "org", r.org_key(r.team_id, r.subject_type)
    return None, None


def compile_evidence(v: Validated, r: Resolved, expand: Optional[dict[str, Any]] = None,
                     page: int = 1, page_size: int = DEFAULT_PAGE_SIZE,
                     stat_key: Optional[str] = None) -> Optional[EvidenceQuery]:
    """The rows behind this answer, or None when the answer has no row grain."""
    q = v.query
    intent = q.intent
    if intent == "stat_availability":
        return None

    kind, subject_id = _subject_from(r, expand)

    if intent == "versus":
        if not (r.opponent_id and subject_id):
            return None
        opponent_is_player = r.opponent_type == "player"
        if kind == "player":
            if opponent_is_player:
                table, extra, other = "fact_player_versus", "s.opponent_player_id = %s", r.opponent_id
            else:
                table, extra, other = ("fact_player_map_results", "s.opponent_org_key = %s",
                                       r.org_key(r.opponent_id, r.opponent_type))
            sql, params = _player_record_maps(v, table, subject_id, extra, other, page, page_size)
            return EvidenceQuery(sql, params, "map", "every map behind this record")
        if opponent_is_player:
            # org vs player: the maps where that player faced this org, from the org's side
            extra = ["EXISTS (SELECT 1 FROM fact_player_map_results o WHERE o.match_id = s.match_id"
                     " AND o.round_number = s.round_number AND o.player_id = %s"
                     " AND o.team_id IS DISTINCT FROM s.team_id)"]
            extra_params = [r.opponent_id]
        else:
            extra = ["s.opponent_org_key = %s"]
            extra_params = [r.org_key(r.opponent_id, r.opponent_type)]
        sql, params = _team_maps(v, subject_id, extra, extra_params, page, page_size)
        return EvidenceQuery(sql, params, "map", "every map behind this record")

    if intent == "head_to_head":
        if not (r.subject_id and r.opponent_id):
            return None
        sql, params = _pairing_series(v, r, page, page_size, url="s.source_url")
        return EvidenceQuery(sql, params, "series", "every series behind this record")

    if intent == "season_compare":
        seasons = [s for s in (q.filters.subject_season, q.filters.opponent_season) if s]
        if not (subject_id and seasons):
            return None
        cut, cut_params = _slice_clauses(v, r, by_player=False)       # a season comparison takes no role and no team
        sql, params = _entity_maps(v, kind, subject_id, ["s.season = ANY(%s)"] + cut, [seasons] + cut_params, page,
                                   page_size, stat_key)
        return EvidenceQuery(sql, params, "map", "every map in both seasons")

    if intent == "map_stats":
        extra, extra_params = [], []
        if expand and expand.get("type") in ("map", "mode") and expand.get("id"):
            column = "map_name" if expand["type"] == "map" else "game_mode"
            extra, extra_params = [_is(f"s.{column}", expand["id"])], [expand["id"]]
        if subject_id:
            sql, params = _entity_maps(v, kind, subject_id, extra, extra_params, page, page_size, stat_key)
        else:
            sql, params = _neutral_maps(v, extra, extra_params, page, page_size)
        label = (expand or {}).get("id")
        return EvidenceQuery(sql, params, "map",
                             f"every map played on {label}" if label else "every map in this breakdown")

    if not subject_id:
        return None
    cut, cut_params = _slice_clauses(v, r, by_player=kind == "player")

    # An org's series record is a series-grain claim, whether it was asked of one
    # team or ranked across many, so its evidence is series either way.
    if kind != "player" and q.entity == "team" and stat_key and stat_key not in DERIVED_METRICS:
        # a team's total of a player stat: the maps its players have rows on, not every series it played
        has_rows = ("EXISTS (SELECT 1 FROM fact_player_maps p WHERE p.match_id = s.match_id"
                    " AND p.round_number = s.round_number AND p.team_id = s.team_id)")
        sql, params = _team_maps(v, subject_id, [has_rows] + cut, cut_params, page, page_size)
        return EvidenceQuery(sql, params, "map", "every map behind this number")
    if kind != "player" and (intent == "team_record" or q.entity == "team") and not is_map_grain(v):
        sql, params = _team_series(v, "org_key", subject_id, cut, cut_params, page, page_size)
        return EvidenceQuery(sql, params, "series", "every series behind this record")

    # entity_stat, leaderboard row expansion
    sql, params = _entity_maps(v, kind, subject_id, cut, cut_params, page, page_size, stat_key)
    return EvidenceQuery(sql, params, "map", "every map behind this number")


# ------------------------------------------------------------------- execution

def entity_of(row: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The entity a ranked row is about: its id, its kind and its name.

    Carried on the row itself so expansion is mechanical - no client has to work
    out that a leaderboard is keyed on `player_id` and labelled by `nickname`.
    """
    if row.get("player_id"):
        return {"id": row["player_id"], "type": "player", "name": row.get("nickname"), "column": "player_id"}
    if row.get("org_key"):
        return {"id": row["org_key"], "type": "org", "name": row.get("team") or row.get("display_name"),
                "column": "org_key"}
    if row.get("hero"):
        return {"id": row["hero"], "type": "hero", "name": row["hero"], "column": "hero"}
    if row.get("map_name"):
        return {"id": row["map_name"], "type": "map", "name": row["map_name"], "column": "map_name"}
    if row.get("game_mode"):
        return {"id": row["game_mode"], "type": "mode", "name": row["game_mode"], "column": "game_mode"}
    return None


def expansion_target(rows: list[dict[str, Any]], evidence_for: Optional[str]) -> Optional[dict[str, Any]]:
    """Which ranked row to show proof for: the one asked for, else the top one.

    A leaderboard's claim is about every row, so one page of evidence can only
    ever be about one of them; saying which is part of the answer.
    """
    if not rows:
        return None
    if evidence_for:
        for row in rows:
            if evidence_for in (row.get("player_id"), row.get("org_key"), row.get("map_name"), row.get("game_mode")):
                return entity_of(row)
        # an id that is not in this page is still a legitimate ask
        kind = "org" if evidence_for.startswith("team:") or "-" not in evidence_for else "player"
        return {"id": evidence_for, "type": kind, "name": None, "column": f"{kind}_id"}
    return entity_of(rows[0])


def fetch_rows(conn: psycopg.Connection, sql: str, params: list[Any]) -> list[dict[str, Any]]:
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [dict(x) for x in cur.fetchall()]
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return rows


def page_of(fetched: list[dict[str, Any]], page: int, page_size: int, **fields: Any) -> Evidence:
    """One fetched page and its paging state, from the `total_rows` every row carries."""
    total = int(fetched[0]["total_rows"]) if fetched else 0
    for row in fetched:
        row.pop("total_rows", None)
    return Evidence(rows=fetched, columns=describe(fetched), page=page, page_size=page_size, total_rows=total,
                    total_pages=(total + page_size - 1) // page_size, has_more=page * page_size < total, **fields)


def _run(conn: psycopg.Connection, compiled: EvidenceQuery, page: int, page_size: int,
         expand: Optional[dict[str, Any]] = None, expandable_by: Optional[str] = None) -> Evidence:
    fetched = fetch_rows(conn, compiled.sql, compiled.params)
    return page_of(fetched, page, page_size, available=True, grain=compiled.grain, description=compiled.description,
                   expanded_for=expand, expandable_by=expandable_by,
                   reason=None if fetched else "no rows match this slice")


def fetch_missing_series(conn: psycopg.Connection, v: Validated, r: Resolved,
                         page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> Evidence:
    """Evidence for an empty map record: the series that have no maps."""
    page, page_size = clamp_page(page, page_size)
    compiled = compile_missing_series(v, r, page, page_size)
    if compiled is None:
        return Evidence(reason="this pairing has no series to show")
    return _run(conn, compiled, page, page_size)


def fetch_evidence(conn: psycopg.Connection, v: Validated, r: Resolved, rows: list[dict[str, Any]],
                   evidence_for: Optional[str] = None, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE,
                   stat_key: Optional[str] = None) -> Evidence:
    """Run the evidence query for an answer and wrap it with its paging state."""
    page, page_size = clamp_page(page, page_size)
    q = v.query
    if q.intent == "stat_availability":
        return Evidence(reason="stat availability is already a per-season listing; there are no rows behind it")

    ranked = q.intent in ("leaderboard", "map_stats")
    expand = expansion_target(rows, evidence_for) if ranked or evidence_for else None
    if ranked and not expand:
        return Evidence(reason="this ranking has no row that can be expanded")

    compiled = compile_evidence(v, r, expand, page, page_size, stat_key)
    if compiled is None:
        return Evidence(reason="this answer has no per-row grain")

    return _run(conn, compiled, page, page_size, expand=expand, expandable_by=expand["column"] if ranked else None)


# ------------------------------------------------------------------- what the answer drew on

ALL_ROWS = 1_000_000      # one page that holds every row: the sources of an answer are not paged


def answer_matches(conn: psycopg.Connection, v: Validated, r: Resolved, rows: list[dict[str, Any]],
                   stat_key: Optional[str] = None, missing_series: bool = False) -> dict[str, set[str]]:
    """Every match behind an answer, by grain ('map' or 'series'): what its attribution must cover.

    Not the evidence page a reader is looking at: page 2 of a record, the rows of a leaderboard other than the one
    expanded, or an answer asked without evidence still presented values from these matches. A versus answer's
    missing series (a note counts their maps by series score) are series-grain too.
    """
    if v.query.intent in ("leaderboard", "map_stats"):
        # every ranked row in one query: one each was ten passes over fact_team_maps, 2 s of a team leaderboard
        ids: dict[str, list[str]] = {}
        for row in rows:
            target = row.get("entity") or entity_of(row)
            if target:
                ids.setdefault(target["type"], []).append(target["id"])
        queries = [compile_evidence(v, r, {"type": kind, "id": each}, 1, ALL_ROWS, stat_key) for kind, each in ids.items()]
    else:
        queries = [compile_evidence(v, r, None, 1, ALL_ROWS, stat_key)]
    if missing_series:
        queries.append(compile_missing_series(v, r, 1, ALL_ROWS))
    out: dict[str, set[str]] = {}
    try:
        with conn.cursor() as cur:
            for q in filter(None, queries):
                cur.execute(f"SELECT DISTINCT match_id FROM ({q.sql}) x", q.params)
                out.setdefault(q.grain, set()).update(x["match_id"] for x in cur.fetchall() if x["match_id"])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return out
