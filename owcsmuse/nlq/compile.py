"""Compile a validated StructuredQuery into parameterized SQL over the agg_* layer.

Only this module produces SQL. Every WHERE value is a bound parameter; column
names come from a fixed whitelist (TYPED_STATS). The compiler reuses
stat_leaderboard() / stat_coverage_summary() wherever they fit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Union

from .schema import DERIVED_METRICS, StructuredQuery, Unanswerable
from .validate import TYPED_STATS, Validated


@dataclass
class Resolved:
    """Entity ids after resolution, keyed by filter role.

    `subject_type` / `opponent_type` are 'player', 'org' or 'team', which is what
    decides whether a versus question is answered from the player-vs-player, the
    player-vs-org or the org-vs-org fact.
    """
    player_id: Optional[str] = None
    team_id: Optional[str] = None
    opponent_id: Optional[str] = None
    subject_type: Optional[str] = None
    opponent_type: Optional[str] = None
    names: dict[str, str] = field(default_factory=dict)  # role -> display name

    def org_key(self, entity_id: Optional[str], entity_type: Optional[str]) -> Optional[str]:
        """How an org or unmapped team id is keyed in the fact views.

        None when there is no entity: the old version turned a missing team into
        the literal key "team:None", which is a filter nothing matches, so every
        player record and K/D question quietly returned no_data.
        """
        if not entity_id:
            return None
        return entity_id if entity_type == "org" else f"team:{entity_id}"


@dataclass
class Compiled:
    sql: str
    params: list[Any]
    description: str
    coverage_stat: Optional[str] = None          # stat key whose coverage should accompany the answer
    coverage_season: Optional[int] = None
    coverage_championship: Optional[str] = None  # only when exactly one championship is in play
    sample_columns: tuple[str, ...] = ("maps", "matches")
    min_maps_floor: Optional[int] = None         # LEADERBOARD_MIN_MAPS when it applied, so the answer can say so
    ranked_by: Optional[str] = None              # the column a ranking is ordered by: the number that was asked about


CompileResult = Union[Compiled, Unanswerable]

# The fewest maps a player needs to appear on a leaderboard that a small sample can win: an ascending total, a per-map
# average or a rate. Some players genuinely get little playing time and should still rank, but a manager or coach
# filling in for one series should not: Danny played 1 map (2024 and 2025), K0RTAL 3 (one series, 2024), and at 1
# map Spectra "had the least deaths in NA 2024" with 1. Fill-ins run 1-3 maps, the length of the one series they
# played, so the floor is 4. Of 513 player-seasons it leaves out 32 (production, 2026-10-08); a 2024 group stage
# alone is about 6 maps.
# A descending total needs no floor: few maps cannot top one. An explicit "at least N maps" overrides it.
LEADERBOARD_MIN_MAPS = 4


# how a table's caption says a metric
_METRIC_WORDS = {"wins": "series wins", "losses": "series losses", "matches": "series played", "win_rate": "series win rate",
                 "record": "series win rate", "map_wins": "map wins", "map_losses": "map losses",
                 "map_win_rate": "map win rate", "maps": "maps played"}
# a player's `wins` are map wins: a player does not win a series, the team does
_METRIC_WORDS_PLAYER = {**_METRIC_WORDS, "kd_ratio": "K/D", "wins": "map wins", "losses": "map losses"}


def _board(what: str, q: StructuredQuery, teams: bool = False) -> str:
    """A ranking's caption: "Eliminations per map leaderboard, Tank"."""
    each = " per map" if q.aggregation == "avg_per_map" else ""
    return (f"{what}{each} leaderboard" + (", teams" if teams else "")
            + (f", {q.filters.role}" if q.filters.role else ""))


def _min_maps(v: Validated) -> tuple[int, Optional[int]]:
    """(the HAVING floor to bind, LEADERBOARD_MIN_MAPS when that is what decided it)."""
    q = v.query
    if q.min_maps is not None:
        return q.min_maps, None
    small_sample_wins = (q.sort == "asc" or q.aggregation == "avg_per_map"
                         or q.metric in ("kd_ratio", "map_win_rate") or v.stat_kind == "derived_rate")
    if q.intent == "leaderboard" and q.entity == "player" and small_sample_wins:
        return LEADERBOARD_MIN_MAPS, LEADERBOARD_MIN_MAPS
    return 1, None



def _primary_role(clauses: list, role: Optional[str]) -> None:
    """A role leaderboard ranks the players whose role it is: a map counts only when the role is the player's primary
    role that season (migration 036). A single player's stat "as tank" keeps every map he played as tank.

    The roles are read once, as an array, like the group below: as an EXISTS the view, which counts every player's maps,
    was worked out again row by row, and on production "best K/D for a support" spent 19 s in one statement."""
    if role:
        clauses.append("fp.season || ':' || fp.role || ':' || fp.player_id = ANY (ARRAY("
                       "SELECT pr.season || ':' || pr.role || ':' || pr.player_id FROM player_primary_roles pr))")


def _group(clauses: list[str], params: list[Any], alias: str, group: Optional[str]) -> None:
    """Rows of a team in the group in the row's own season (043): partner status changes year to year. Every shape a
    group can restrict - team records, team stats, player stats and records - reads it here, so none ignores it (a
    player leaderboard and the team-stat leaderboard did, while the answer's note said 'partner teams only').

    The members are read once, as an array: as an EXISTS the view was resolved again for the rows it was tested on, and
    "most healing by a partner team support" took 3.4 s against 0.5 s."""
    if group:
        clauses.append(f"{alias}.season || ':' || {alias}.org_key = ANY (ARRAY(SELECT g.season || ':' || g.org_key "
                       "FROM team_group_members g WHERE g.group_key = %s))")
        params.append(group)


def _where(clauses: list[str], params: list[Any], col: str, value: Any, op: str = "=") -> None:
    if value is None:
        return
    if isinstance(value, list):
        clauses.append(f"{col} = ANY(%s)")
        params.append(value)
    else:
        clauses.append(f"{col} {op} %s")
        params.append(value)


def _dir(sort: str) -> str:
    return "ASC" if sort == "asc" else "DESC"


# A player on one side of a series row (`fact_team_matches s`, or any alias): on that side's line-up (series_lineups,
# 042: FACEIT's declared roster, Liquipedia's for a Liquipedia-only series). An org or team: by org key, like a record.
_ON_LINEUP = ("EXISTS (SELECT 1 FROM series_lineups l WHERE l.match_id = {a}.match_id"
              " AND l.player_id = %s AND l.team_id = {a}.{side})")


def side_clause(entity_id: str, entity_type: Optional[str], r: Resolved, side: str, alias: str = "s") -> tuple[str, list[Any]]:
    """Restrict a series row to this entity being on `side` ('team_id': the row's own side; 'opponent_team_id': the
    other). Players do not win series, their teams do: a player is on a side by being on its line-up."""
    if entity_type == "player":
        return _ON_LINEUP.format(a=alias, side=side), [entity_id]
    column = "org_key" if side == "team_id" else "opponent_org_key"
    return f"{alias}.{column} = %s", [r.org_key(entity_id, entity_type)]


def compile_query(v: Validated, r: Resolved) -> CompileResult:
    c = _compile(v, r)
    if isinstance(c, Compiled):
        c.min_maps_floor = _min_maps(v)[1]
    return c


def _compile(v: Validated, r: Resolved) -> CompileResult:
    q = v.query
    f = q.filters
    champ = v.championship_ids or None
    single_champ = champ[0] if champ and len(champ) == 1 else None
    stat = None if (q.metric in DERIVED_METRICS or q.metric is None) else q.metric
    col = TYPED_STATS.get(stat) if stat else None
    min_maps = _min_maps(v)[0]

    # ------------------------------------------------------------- availability
    if q.intent == "stat_availability":
        clauses, params = [], []
        _where(clauses, params, "stat_key", q.metric)
        _where(clauses, params, "season", f.season)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return Compiled(
            sql="SELECT season, stat_key, stat_kind, rows_with_stat, rows_total, coverage_pct, "
                f"championships_with_stat, championships_total FROM stat_coverage_season{where} "
                "ORDER BY season, stat_key",
            params=params, description="stat availability per season", coverage_stat=None, sample_columns=("rows_total",),
        )

    # ------------------------------------------------------------------ versus
    # Map grain: the question "map record against X" is about maps, not series.
    if q.intent == "versus":
        if not (r.opponent_id and (r.player_id or r.team_id)):
            return Unanswerable(code="invalid_query", reason="a versus question needs both sides resolved")
        subject_is_player = r.subject_type == "player"
        opponent_is_player = r.opponent_type == "player"
        clauses, params = [], []
        _where(clauses, params, "season", f.season)
        _where(clauses, params, "championship_id", champ)
        _where(clauses, params, "region", f.region)
        _where(clauses, params, "map_name", v.map_name)
        _where(clauses, params, "game_mode", v.mode_name)

        if subject_is_player and opponent_is_player:
            head = ["player_id = %s", "opponent_player_id = %s"]
            lead = [r.player_id, r.opponent_id]
            table, desc = "fact_player_versus", "head-to-head, by map"
        # A player against an org reads one row per map he played (045: every played map, stats or not), so the
        # opposing line-up never has to be known and no map is counted once per opposing player.
        elif subject_is_player and not opponent_is_player:
            head = ["player_id = %s", "opponent_org_key = %s"]
            lead = [r.player_id, r.org_key(r.opponent_id, r.opponent_type)]
            table, desc = "fact_player_map_results", "head-to-head, by map"
        elif not subject_is_player and opponent_is_player:
            head = ["opponent_org_key = %s", "player_id = %s"]
            lead = [r.org_key(r.team_id, r.subject_type), r.opponent_id]
            table, desc = "fact_player_map_results", "head-to-head, by map"
        else:
            head = ["org_key = %s", "opponent_org_key = %s"]
            lead = [r.org_key(r.team_id, r.subject_type), r.org_key(r.opponent_id, r.opponent_type)]
            table, desc = "fact_team_maps", "head-to-head, by map"

        where = " WHERE " + " AND ".join(head + clauses)
        # org v player reads the player's own rows: his map won is the org's map lost (a draw is a draw either way).
        # Read unflipped it presented the player's record as the org's: "SpaceStation Gaming is 4-9 in maps against
        # zeruhh" for zeruhh's 4-9 against them.
        won = "(NOT won AND NOT drawn) AS won" if (not subject_is_player and opponent_is_player) else "won"
        if table != "fact_team_maps":
            base = (f"SELECT match_id, round_number, season, map_name, game_mode, {won}, drawn, started_at "
                    f"FROM {table}{where}")
        else:
            base = (f"SELECT match_id, round_number, season, map_name, game_mode, won, drawn, started_at "
                    f"FROM {table}{where}")
        sql = (
            "WITH m AS (" + base + ") "
            "SELECT %s AS subject, %s AS opponent, "
            "count(*) AS maps, count(DISTINCT match_id) AS matches, "
            "count(*) FILTER (WHERE won) AS map_wins, "
            "count(*) FILTER (WHERE NOT won AND NOT drawn) AS map_losses, "
            "count(*) FILTER (WHERE drawn) AS draws, "
            "round(100.0 * count(*) FILTER (WHERE won) / nullif(count(*), 0), 1) AS map_win_pct, "
            "array_agg(DISTINCT season ORDER BY season) AS seasons, "
            "min(started_at) AS first_map_at, max(started_at) AS last_map_at "
            "FROM m"
        )
        return Compiled(sql=sql, params=lead + params + [r.names.get("subject") or r.names.get("player") or r.names.get("team"),
                                                          r.names.get("opponent")],
                        description=desc, coverage_season=f.season, coverage_championship=single_champ,
                        sample_columns=("maps", "matches"))

    # ------------------------------------------------- one entity, two seasons
    if q.intent == "season_compare":
        if not (r.team_id or r.player_id):
            return Unanswerable(code="invalid_query", reason="a season comparison needs the entity resolved")
        seasons = [f.subject_season, f.opponent_season]
        if not all(seasons):
            return Unanswerable(code="invalid_query", reason="a season comparison needs a season on each side")
        by_player = bool(r.player_id and r.subject_type == "player")
        table = "fact_player_maps" if by_player else "fact_team_maps"
        clauses, params = [], []
        _where(clauses, params, "player_id" if by_player else "org_key",
               r.player_id if by_player else r.org_key(r.team_id, r.subject_type))
        _where(clauses, params, "season", seasons)
        # every filter cuts both seasons, as it cuts the evidence under them
        _where(clauses, params, "championship_id", champ)
        _where(clauses, params, "region", f.region)
        _where(clauses, params, "map_name", v.map_name)
        _where(clauses, params, "game_mode", v.mode_name)
        _group(clauses, params, table, f.group)
        source = f"FROM {table} WHERE {' AND '.join(clauses)} GROUP BY season ORDER BY season"
        if by_player:
            sql = ("SELECT season, %s AS entity, count(*) AS maps, count(DISTINCT match_id) AS matches, "
                   "count(*) FILTER (WHERE map_won) AS map_wins, "
                   "count(*) FILTER (WHERE NOT map_won AND NOT map_drawn) AS map_losses, "
                   "round(100.0 * count(*) FILTER (WHERE map_won) / nullif(count(*), 0), 1) AS map_win_pct, "
                   "sum(eliminations) AS eliminations, sum(deaths) AS deaths, "
                   "round(sum(eliminations)::numeric / nullif(sum(deaths), 0), 2) AS kd_ratio, "
                   "min(started_at) AS first_map_at, max(started_at) AS last_map_at "
                   + source)
            name = r.names.get("subject") or r.names.get("player")
        else:
            sql = ("SELECT season, %s AS entity, count(*) AS maps, count(DISTINCT match_id) AS matches, "
                   "count(*) FILTER (WHERE won) AS map_wins, "
                   "count(*) FILTER (WHERE NOT won AND NOT drawn) AS map_losses, "
                   "round(100.0 * count(*) FILTER (WHERE won) / nullif(count(*), 0), 1) AS map_win_pct, "
                   "sum(score) AS points_for, sum(opp_score) AS points_against, "
                   "min(started_at) AS first_map_at, max(started_at) AS last_map_at "
                   + source)
            name = r.names.get("subject") or r.names.get("team")
        return Compiled(sql=sql, params=[name] + params, description="season by season",
                        sample_columns=("maps", "matches"))

    # ------------------------------------------------------------- head to head
    if q.intent == "head_to_head":
        subject_id = r.player_id if r.subject_type == "player" else r.team_id
        if not (subject_id and r.opponent_id):
            return Unanswerable(code="invalid_query", reason="a series record needs two sides: name both")
        # From the first-named side's row of each series in the fact view: an org by org key, like a team record (the
        # aggregate agg_head_to_head is keyed by raw team id, so an org on either side matched nothing); a player by
        # being on that side's line-up, the series then scored from his team's side (042).
        a_sql, a_params = side_clause(subject_id, r.subject_type, r, "team_id", alias="fact_team_matches")
        b_sql, b_params = side_clause(r.opponent_id, r.opponent_type, r, "opponent_team_id", alias="fact_team_matches")
        clauses, params = [a_sql, b_sql], a_params + b_params
        _where(clauses, params, "season", f.season)
        _where(clauses, params, "championship_id", champ)
        _where(clauses, params, "region", f.region)
        sql = (
            "SELECT %s AS team, %s AS opponent, count(*) FILTER (WHERE won) AS wins, count(*) FILTER (WHERE NOT won) AS losses, "
            "sum(map_wins) AS map_wins, sum(map_losses) AS map_losses, count(*) AS matches, sum(maps_played) AS maps, "
            "min(started_at) AS first_match_at, max(started_at) AS last_match_at, "
            "array_agg(DISTINCT season ORDER BY season) AS seasons "
            "FROM fact_team_matches WHERE " + " AND ".join(clauses) + " HAVING count(*) > 0"
        )
        return Compiled(sql=sql, params=[r.names.get("team"), r.names.get("opponent")] + params,
                        description="head-to-head, by series", coverage_season=f.season, coverage_championship=single_champ)

    # ------------------------------------------------------------- team record
    if q.intent == "team_record" or (q.intent in ("entity_stat", "leaderboard") and q.entity == "team" and q.metric in DERIVED_METRICS):
        per_team = q.intent == "leaderboard"
        clauses, params = [], []
        if not per_team:
            if not r.team_id:
                return Unanswerable(code="invalid_query", reason="team record needs a resolved team")
            _where(clauses, params, "t.org_key", r.org_key(r.team_id, r.subject_type))
        _where(clauses, params, "t.season", f.season)
        _where(clauses, params, "t.championship_id", champ)
        _where(clauses, params, "t.region", f.region)
        _group(clauses, params, "t", f.group)
        use_maps = bool(v.map_name or v.mode_name) or q.metric in ("map_wins", "map_losses", "map_win_rate", "maps")
        if use_maps:
            _where(clauses, params, "t.map_name", v.map_name)
            _where(clauses, params, "t.game_mode", v.mode_name)
            # from the fact view: agg_team_maps is grouped per map and mode, so summing its `matches` counts a series once
            # per map played in it (Virtus pro: 57 "series" for 15)
            select = ("t.org_key, t.display_name AS team, count(*) AS maps, count(DISTINCT t.match_id) AS matches, "
                      "count(*) FILTER (WHERE t.won) AS map_wins, count(*) FILTER (WHERE NOT t.won AND NOT t.drawn) AS map_losses, "
                      "count(*) FILTER (WHERE t.drawn) AS draws, "
                      "round(100.0 * count(*) FILTER (WHERE t.won) / nullif(count(*), 0), 1) AS map_win_pct, "
                      "array_agg(DISTINCT t.season ORDER BY t.season) AS seasons")
            table, order_key = "fact_team_maps", {"map_win_rate": "map_win_pct", "map_wins": "map_wins", "map_losses": "map_losses"}.get(q.metric, "maps")
        else:
            select = ("t.org_key, t.display_name AS team, sum(t.matches) AS matches, sum(t.wins) AS wins, sum(t.losses) AS losses, "
                      "sum(t.map_wins) AS map_wins, sum(t.map_losses) AS map_losses, sum(t.maps) AS maps, "
                      "round(100.0 * sum(t.wins) / nullif(sum(t.matches), 0), 1) AS win_pct, "
                      "min(t.first_match_at) AS first_match_at, max(t.last_match_at) AS last_match_at, "
                      "array_agg(DISTINCT t.season ORDER BY t.season) AS seasons")
            table, order_key = "agg_team_matches", {"win_rate": "win_pct", "wins": "wins", "losses": "losses", "matches": "matches"}.get(q.metric, "win_pct")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT {select} FROM {table} t{where} GROUP BY t.org_key, t.display_name"
        if per_team:
            enough = "count(DISTINCT t.match_id)" if table == "fact_team_maps" else "sum(t.matches)"
            sql += f" HAVING {enough} >= %s ORDER BY {order_key} {_dir(q.sort)} NULLS LAST, matches DESC, t.org_key LIMIT %s"
            params += [min_maps, q.limit]
        return Compiled(sql=sql, params=params, coverage_season=f.season, coverage_championship=single_champ,
                        description=(f"team leaderboard: {_METRIC_WORDS.get(q.metric, 'series win rate')}" if per_team
                                     else "team record, by map" if use_maps else "team record"),
                        ranked_by=order_key if per_team else None)

    # ------------------------------------------------------------- map / mode rows
    if q.intent == "map_stats":
        group = "map_name" if q.entity == "map" else "game_mode"
        clauses, params = [], []
        _where(clauses, params, "season", f.season)
        _where(clauses, params, "championship_id", champ)
        _where(clauses, params, "region", f.region)
        if q.entity == "map":
            _where(clauses, params, "game_mode", v.mode_name)
        else:
            _where(clauses, params, "map_name", v.map_name)
        if r.team_id:
            _where(clauses, params, "org_key", r.org_key(r.team_id, r.subject_type))
            # the fact view, so a series with two maps of one mode counts once in that mode's `matches`
            select = (f"{group}, count(*) AS maps, count(DISTINCT match_id) AS matches, count(*) FILTER (WHERE won) AS wins, "
                      "count(*) FILTER (WHERE NOT won AND NOT drawn) AS losses, count(*) FILTER (WHERE drawn) AS draws, "
                      "round(100.0 * count(*) FILTER (WHERE won) / nullif(count(*), 0), 1) AS win_pct")
            table, order_key = "fact_team_maps", "win_pct" if q.metric in ("map_win_rate", "win_rate") else "maps"
        elif r.player_id:
            _where(clauses, params, "player_id", r.player_id)
            extra = ""
            if col:
                extra = f", sum(sum_{col}) AS {col}_total, round(sum(sum_{col}) / nullif(sum(maps_with_{col}), 0), 1) AS {col}_per_map"
            select = (f"{group}, sum(maps) AS maps, sum(matches) AS matches, sum(maps_won) AS wins, sum(maps) - sum(maps_won) - sum(maps_drawn) AS losses, "
                      f"round(100.0 * sum(maps_won) / nullif(sum(maps), 0), 1) AS win_pct{extra}")
            table = "agg_player_stats"
            order_key = f"{col}_per_map" if (col and q.aggregation == "avg_per_map") else (f"{col}_total" if col else ("win_pct" if q.metric in ("map_win_rate", "win_rate") else "maps"))
        else:
            select = (f"{group}, sum(maps) AS maps, sum(matches) AS matches, sum(team1_wins) AS team1_wins, sum(team2_wins) AS team2_wins, "
                      "sum(draws) AS draws, sum(maps_with_duration) AS maps_with_duration, "
                      "round(avg(avg_duration_seconds)) AS avg_duration_seconds")
            table, order_key = "agg_map_modes", "maps"
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        enough = "count(*)" if table == "fact_team_maps" else "sum(maps)"
        if table == "agg_player_stats":
            # agg_player_stats is grouped per map and mode too: a series counts once per {group}, from the fact view
            sql = (f"WITH m AS (SELECT {group}, count(DISTINCT match_id) AS matches FROM fact_player_maps{where} GROUP BY {group}) "
                   f"SELECT {select.replace('sum(matches) AS matches', 'max(m.matches) AS matches')} FROM {table} "
                   f"JOIN m USING ({group}){where} GROUP BY {group} HAVING sum(maps) >= %s "
                   f"ORDER BY {order_key} {_dir(q.sort)} NULLS LAST, maps DESC, {group} LIMIT %s")
            params = params + params
        else:
            sql = f"SELECT {select} FROM {table}{where} GROUP BY {group} HAVING {enough} >= %s ORDER BY {order_key} {_dir(q.sort)} NULLS LAST, maps DESC, {group} LIMIT %s"
        params += [min_maps, q.limit]
        return Compiled(sql=sql, params=params, description=f"{q.entity} breakdown", coverage_stat=stat,
                        coverage_season=f.season, coverage_championship=single_champ, ranked_by=order_key)

    # ------------------------------------------------------------- player stat / leaderboard
    if q.entity == "team" and stat:
        # team-level totals of a typed stat
        if not col:
            return Unanswerable(code="unsupported_metric", reason=f"'{stat}' is not available at team level; typed stats only: {', '.join(TYPED_STATS)}")
        clauses, params = [], []
        if q.intent == "entity_stat":
            if not r.team_id:
                return Unanswerable(code="invalid_query", reason="needs a resolved team")
            _where(clauses, params, "a.org_key", r.org_key(r.team_id, r.subject_type))
        _where(clauses, params, "a.season", f.season)
        _where(clauses, params, "a.championship_id", champ)
        _where(clauses, params, "a.region", f.region)
        _where(clauses, params, "a.map_name", v.map_name)
        _where(clauses, params, "a.game_mode", v.mode_name)
        _group(clauses, params, "a", f.group)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (f"SELECT a.org_key, coalesce(ti.display_name, a.org_key) AS team, sum(a.sum_{col}) AS total, "
               f"sum(a.maps_with_{col}) AS player_map_rows, "
               f"round(sum(a.sum_{col}) / nullif(sum(a.maps_with_{col}), 0), 1) AS avg_per_player_map, "
               f"array_agg(DISTINCT a.season ORDER BY a.season) AS seasons "
               f"FROM agg_player_stats a LEFT JOIN identity_keys ti ON ti.org_key = a.org_key{where} "
               f"GROUP BY a.org_key, ti.display_name")
        order_key = "avg_per_player_map" if q.aggregation == "avg_per_map" else "total"
        if q.intent == "leaderboard":
            sql += f" HAVING sum(a.maps_with_{col}) >= %s ORDER BY {order_key} {_dir(q.sort)} NULLS LAST, a.org_key LIMIT %s"
            params += [min_maps, q.limit]
        return Compiled(sql=sql, params=params, coverage_stat=stat, coverage_season=f.season,
                        description=_board(stat, q, teams=True) if q.intent == "leaderboard" else f"team {stat}",
                        coverage_championship=single_champ, sample_columns=("player_map_rows",),
                        ranked_by=order_key if q.intent == "leaderboard" else None)

    if q.metric == "kd_ratio" or (q.metric in ("maps", "matches", "map_wins", "map_losses", "map_win_rate", "wins", "losses") and q.entity == "player"):
        clauses, params = [], []
        # agg_player_stats has no role, and is grouped per map and mode, so it cannot count series either (a series would
        # count once per map played in it): both read the per-map rows
        per_map_rows = bool(f.role) or q.metric == "matches"
        alias = "fp" if per_map_rows else "a"
        if q.intent == "entity_stat":
            if not r.player_id:
                return Unanswerable(code="invalid_query", reason="needs a resolved player")
            _where(clauses, params, f"{alias}.player_id", r.player_id)
        _where(clauses, params, f"{alias}.season", f.season)
        _where(clauses, params, f"{alias}.championship_id", champ)
        _where(clauses, params, f"{alias}.region", f.region)
        _where(clauses, params, f"{alias}.org_key", r.org_key(r.team_id, r.subject_type))
        _where(clauses, params, f"{alias}.map_name", v.map_name)
        _where(clauses, params, f"{alias}.game_mode", v.mode_name)
        _where(clauses, params, f"{alias}.role", f.role)
        _group(clauses, params, alias, f.group)
        if q.intent == "leaderboard":
            _primary_role(clauses, f.role)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        if per_map_rows:
            # fact_player_maps has role and match ids but no pre-aggregated sums; the same
            # shape, computed from the raw rows instead of agg_player_stats.
            series = "count(DISTINCT fp.match_id) AS matches, " if q.metric == "matches" else ""
            sql = ("SELECT fp.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) AS nickname, count(*) AS maps, " + series +
                   "count(*) FILTER (WHERE fp.map_won) AS map_wins, "
                   "count(*) FILTER (WHERE NOT fp.map_won AND NOT fp.map_drawn) AS map_losses, "
                   "round(100.0 * count(*) FILTER (WHERE fp.map_won) / nullif(count(*), 0), 1) AS map_win_pct, "
                   "sum(fp.eliminations) AS eliminations, sum(fp.deaths) AS deaths, "
                   "round(sum(fp.eliminations)::numeric / nullif(sum(fp.deaths), 0), 2) AS kd_ratio, "
                   "array_agg(DISTINCT fp.season ORDER BY fp.season) AS seasons "
                   f"FROM fact_player_maps fp JOIN players p ON p.player_id = fp.player_id{where} GROUP BY fp.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name)")
        else:
            sql = ("SELECT a.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) AS nickname, sum(a.maps) AS maps, sum(a.maps_won) AS map_wins, "
                   "sum(a.maps) - sum(a.maps_won) - sum(a.maps_drawn) AS map_losses, "
                   "round(100.0 * sum(a.maps_won) / nullif(sum(a.maps), 0), 1) AS map_win_pct, "
                   "sum(a.sum_eliminations) AS eliminations, sum(a.sum_deaths) AS deaths, "
                   "round(sum(a.sum_eliminations)::numeric / nullif(sum(a.sum_deaths), 0), 2) AS kd_ratio, "
                   "array_agg(DISTINCT a.season ORDER BY a.season) AS seasons "
                   f"FROM agg_player_stats a JOIN players p ON p.player_id = a.player_id{where} GROUP BY a.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name)")
        order_key = {"kd_ratio": "kd_ratio", "maps": "maps", "matches": "matches", "map_wins": "map_wins", "map_losses": "map_losses",
                     "map_win_rate": "map_win_pct", "wins": "map_wins", "losses": "map_losses"}[q.metric]
        if q.intent == "leaderboard":
            sql += f" HAVING count(*) >= %s ORDER BY {order_key} {_dir(q.sort)} NULLS LAST, maps DESC LIMIT %s" if per_map_rows else \
                   f" HAVING sum(a.maps) >= %s ORDER BY {order_key} {_dir(q.sort)} NULLS LAST, maps DESC LIMIT %s"
            params += [min_maps, q.limit]
        return Compiled(sql=sql, params=params, description=(_board(_METRIC_WORDS_PLAYER[q.metric], q) if q.intent == "leaderboard"
                                     else "player record" + (f", {f.role}" if f.role else "")),
                        coverage_stat="Eliminations" if q.metric == "kd_ratio" else None,
                        coverage_season=f.season, coverage_championship=single_champ,
                        ranked_by=order_key if q.intent == "leaderboard" else None)

    if not stat:
        return Unanswerable(code="unsupported_metric", reason=f"cannot compute '{q.metric}' for {q.entity}")

    # a group restricts by team, which stat_leaderboard() and the long view cannot: it takes the sliced paths
    sliced = bool(v.map_name or v.mode_name or r.team_id or f.region or f.group)
    has_role = f.role is not None
    order_expr = "avg_per_map" if q.aggregation == "avg_per_map" else "total"

    if q.intent == "entity_stat":
        if not r.player_id:
            return Unanswerable(code="invalid_query", reason="needs a resolved player")
        if sliced or has_role:
            # agg_player_stat_long and agg_player_stats carry no role column, so a
            # role filter always reads the raw per-map rows instead. validate.py
            # guarantees `col` is set (a typed stat) whenever role is present.
            alias = "fp" if has_role else "a"
            clauses, params = [f"{alias}.player_id = %s"], [r.player_id]
            _where(clauses, params, f"{alias}.season", f.season)
            _where(clauses, params, f"{alias}.championship_id", champ)
            _where(clauses, params, f"{alias}.region", f.region)
            _where(clauses, params, f"{alias}.org_key", r.org_key(r.team_id, r.subject_type))
            _where(clauses, params, f"{alias}.map_name", v.map_name)
            _where(clauses, params, f"{alias}.game_mode", v.mode_name)
            _where(clauses, params, f"{alias}.role", f.role)
            _group(clauses, params, alias, f.group)
            if has_role:
                sql = (f"SELECT fp.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) AS nickname, count(fp.{col}) AS maps_with_stat, count(*) AS maps_played, "
                       f"round(100.0 * count(fp.{col}) / nullif(count(*), 0), 1) AS coverage_pct, "
                       f"sum(fp.{col}) AS total, round(sum(fp.{col})::numeric / nullif(count(fp.{col}), 0), 2) AS avg_per_map, "
                       "array_agg(DISTINCT fp.season ORDER BY fp.season) AS seasons "
                       f"FROM fact_player_maps fp JOIN players p ON p.player_id = fp.player_id "
                       f"WHERE {' AND '.join(clauses)} GROUP BY fp.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name)")
            else:
                sql = (f"SELECT a.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) AS nickname, sum(a.maps_with_{col}) AS maps_with_stat, sum(a.maps) AS maps_played, "
                       f"round(100.0 * sum(a.maps_with_{col}) / nullif(sum(a.maps), 0), 1) AS coverage_pct, "
                       f"sum(a.sum_{col}) AS total, round(sum(a.sum_{col}) / nullif(sum(a.maps_with_{col}), 0), 2) AS avg_per_map, "
                       "array_agg(DISTINCT a.season ORDER BY a.season) AS seasons "
                       f"FROM agg_player_stats a JOIN players p ON p.player_id = a.player_id WHERE {' AND '.join(clauses)} GROUP BY a.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name)")
        elif v.stat_kind == "derived_rate":
            # A rate is not summed: the long view's total is NULL for one, so "zeruhh deaths per 10" answered ok with
            # nothing to say. Time-weighted from its components, scaled as stat_leaderboard scales it (047: a "/10m"
            # rate over Time Played in seconds is x600), so one player's figure is the leaderboard's figure.
            clauses, params = ["f.player_id = %s"], [r.player_id]
            _where(clauses, params, "f.season", f.season)
            _where(clauses, params, "f.championship_id", champ)
            both = "FILTER (WHERE b.v IS NOT NULL AND b.num IS NOT NULL AND b.den IS NOT NULL)"   # the same maps on both sides
            rate = ("CASE WHEN (SELECT count(*) FROM comp) = 1 "
                    f"THEN round(stat_rate_scale(%s) * sum(b.num) {both} / nullif(sum(b.den) {both}, 0), 2) "
                    "ELSE round(avg(b.v), 2) END")
            sql = ("WITH comp AS (SELECT numerator, denominator FROM stat_rate_components(%s)), "
                   "base AS (SELECT f.player_id, f.season, stat_num(f.stats ->> %s) AS v, "
                   "stat_num(f.stats ->> (SELECT numerator FROM comp)) AS num, "
                   "stat_num(f.stats ->> (SELECT denominator FROM comp)) AS den "
                   "FROM fact_player_maps f WHERE " + " AND ".join(clauses) + ") "
                   "SELECT b.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) AS nickname, "
                   "count(*) FILTER (WHERE b.v IS NOT NULL) AS maps_with_stat, count(*) AS maps_played, "
                   "round(100.0 * count(*) FILTER (WHERE b.v IS NOT NULL) / nullif(count(*), 0), 1) AS coverage_pct, "
                   f"{rate} AS total, {rate} AS avg_per_map, "
                   "min(b.v) AS min_per_map, max(b.v) AS max_per_map, "
                   "array_agg(DISTINCT b.season ORDER BY b.season) FILTER (WHERE b.v IS NOT NULL) AS seasons "
                   "FROM base b JOIN players p ON p.player_id = b.player_id "
                   "GROUP BY b.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) "
                   "HAVING count(*) FILTER (WHERE b.v IS NOT NULL) > 0")
            params = [stat, stat] + params + [stat, stat]
        else:
            clauses, params = ["l.player_id = %s", "l.stat_key = %s"], [r.player_id, stat]
            _where(clauses, params, "l.season", f.season)
            _where(clauses, params, "l.championship_id", champ)
            s_clauses, s_params = ["s.player_id = %s"], [r.player_id]
            _where(s_clauses, s_params, "s.season", f.season)
            _where(s_clauses, s_params, "s.championship_id", champ)
            sql = ("WITH played AS (SELECT s.player_id, sum(s.maps) AS maps_played FROM agg_player_stats s WHERE "
                   + " AND ".join(s_clauses) + " GROUP BY s.player_id) "
                   "SELECT l.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) AS nickname, sum(l.maps_with_stat) AS maps_with_stat, max(played.maps_played) AS maps_played, "
                   "round(100.0 * sum(l.maps_with_stat) / nullif(max(played.maps_played), 0), 1) AS coverage_pct, "
                   "sum(l.total) AS total, round(sum(l.total) / nullif(sum(l.maps_with_stat), 0), 2) AS avg_per_map, "
                   "min(l.min_per_map) AS min_per_map, max(l.max_per_map) AS max_per_map, "
                   "array_agg(DISTINCT l.season ORDER BY l.season) AS seasons "
                   "FROM agg_player_stat_long l JOIN players p ON p.player_id = l.player_id "
                   "LEFT JOIN played ON played.player_id = l.player_id WHERE " + " AND ".join(clauses) + " GROUP BY l.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name)")
            params = s_params + params  # the CTE's placeholders come first in the statement
        return Compiled(sql=sql, params=params, description=stat, coverage_stat=stat,
                        coverage_season=f.season, coverage_championship=single_champ, sample_columns=("maps_with_stat", "maps_played"))

    # leaderboard over a stat key
    if not sliced and not has_role and len(champ or []) <= 1:
        # reuse the SQL function; asc sort needs a wrapper because the function ranks descending
        if q.sort == "asc":
            sql = (f"SELECT * FROM stat_leaderboard(%s, %s, %s, %s, 10000, %s) ORDER BY {order_expr} ASC NULLS LAST LIMIT %s")
            params = [stat, f.season, single_champ, min_maps, "avg" if q.aggregation == "avg_per_map" else "total", q.limit]
        else:
            sql = "SELECT * FROM stat_leaderboard(%s, %s, %s, %s, %s, %s)"
            params = [stat, f.season, single_champ, min_maps, q.limit, "avg" if q.aggregation == "avg_per_map" else "total"]
        return Compiled(sql=sql, params=params, description=_board(stat, q), ranked_by=order_expr, coverage_stat=stat, coverage_season=f.season,
                        coverage_championship=single_champ, sample_columns=("maps_with_stat", "maps_played"))

    if not sliced and has_role and len(champ or []) <= 1:
        # role-only (no map/mode/team/region): still the fast SQL-function path,
        # generic over any numeric stat key, just with p_role passed through.
        if q.sort == "asc":
            sql = (f"SELECT * FROM stat_leaderboard(%s, %s, %s, %s, 10000, %s, %s) ORDER BY {order_expr} ASC NULLS LAST LIMIT %s")
            params = [stat, f.season, single_champ, min_maps, "avg" if q.aggregation == "avg_per_map" else "total", f.role, q.limit]
        else:
            sql = "SELECT * FROM stat_leaderboard(%s, %s, %s, %s, %s, %s, %s)"
            params = [stat, f.season, single_champ, min_maps, q.limit, "avg" if q.aggregation == "avg_per_map" else "total", f.role]
        return Compiled(sql=sql, params=params, description=_board(stat, q), ranked_by=order_expr, coverage_stat=stat, coverage_season=f.season,
                        coverage_championship=single_champ, sample_columns=("maps_with_stat", "maps_played"))

    if not col:
        reason = f"'{stat}' cannot be sliced by map/mode/team/region/partner group"
        if has_role:
            reason = f"'{stat}' cannot be filtered by role; role is only tracked for these stats: {', '.join(TYPED_STATS)}"
        return Unanswerable(code="unsupported_metric", reason=reason)
    # agg_player_stats has no role column, so a role filter reads the raw
    # per-map rows instead (fact_player_maps), everything else unchanged.
    alias = "fp" if has_role else "a"
    clauses, params = [], []
    _where(clauses, params, f"{alias}.season", f.season)
    _where(clauses, params, f"{alias}.championship_id", champ)
    _where(clauses, params, f"{alias}.region", f.region)
    _where(clauses, params, f"{alias}.org_key", r.org_key(r.team_id, r.subject_type))
    _where(clauses, params, f"{alias}.map_name", v.map_name)
    _where(clauses, params, f"{alias}.game_mode", v.mode_name)
    _where(clauses, params, f"{alias}.role", f.role)
    _group(clauses, params, alias, f.group)
    _primary_role(clauses, f.role)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    if has_role:
        sql = (f"SELECT fp.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) AS nickname, count(fp.{col}) AS maps_with_stat, count(*) AS maps_played, "
               f"round(100.0 * count(fp.{col}) / nullif(count(*), 0), 1) AS coverage_pct, "
               f"sum(fp.{col}) AS total, round(sum(fp.{col})::numeric / nullif(count(fp.{col}), 0), 2) AS avg_per_map, "
               "array_agg(DISTINCT fp.season ORDER BY fp.season) AS seasons "
               f"FROM fact_player_maps fp JOIN players p ON p.player_id = fp.player_id{where} GROUP BY fp.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) "
               f"HAVING count(fp.{col}) >= %s ORDER BY {order_expr} {_dir(q.sort)} NULLS LAST, maps_with_stat DESC LIMIT %s")
    else:
        sql = (f"SELECT a.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) AS nickname, sum(a.maps_with_{col}) AS maps_with_stat, sum(a.maps) AS maps_played, "
               f"round(100.0 * sum(a.maps_with_{col}) / nullif(sum(a.maps), 0), 1) AS coverage_pct, "
               f"sum(a.sum_{col}) AS total, round(sum(a.sum_{col}) / nullif(sum(a.maps_with_{col}), 0), 2) AS avg_per_map, "
               "array_agg(DISTINCT a.season ORDER BY a.season) AS seasons "
               f"FROM agg_player_stats a JOIN players p ON p.player_id = a.player_id{where} GROUP BY a.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name) "
               f"HAVING sum(a.maps_with_{col}) >= %s ORDER BY {order_expr} {_dir(q.sort)} NULLS LAST, maps_with_stat DESC LIMIT %s")
    params += [min_maps, q.limit]
    return Compiled(sql=sql, params=params, description=_board(stat, q), ranked_by=order_expr,
                    coverage_stat=stat, coverage_season=f.season,
                    coverage_championship=single_champ, sample_columns=("maps_with_stat", "maps_played"))
