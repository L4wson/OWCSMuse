"""Validate a StructuredQuery against the real schema.

`SchemaInfo` is a snapshot of what actually exists: stat keys per season (from
stat_coverage_season), maps, modes, seasons, championships and regions in
scope. It is loaded from the database in production and constructed by hand in
tests, so validation itself is pure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import get_close_matches
from typing import Any, Optional, Union

import psycopg

from ..lan import RATIO_KEY, STAT_KEYS as LAN_STATS
from ..regions import ASIA_NOTE, LIQUIPEDIA_ONLY, counts_asia, label
from ..resolve import fold
from .schema import DERIVED_METRICS, StructuredQuery, Unanswerable

# FACEIT stat key -> typed column suffix in agg_player_stats / agg_player_season.
TYPED_STATS: dict[str, str] = {
    "Eliminations": "eliminations",
    "Final Blows": "final_blows",
    "Deaths": "deaths",
    "Assists": "assists",
    "Solo Kills": "solo_kills",
    "Multi Kills": "multi_kills",
    "Environmental Kills": "environmental_kills",
    "Damage Dealt": "damage_dealt",
    "Healing Done": "healing_done",
    "Damage Mitigated": "damage_mitigated",
    "Objective Time": "objective_time",
    "Time Played": "time_played",
}

PLAYER_DERIVED = {"kd_ratio", "maps", "matches", "map_win_rate", "map_wins", "map_losses", "wins", "losses"}


@dataclass
class SchemaInfo:
    stat_keys: dict[str, set[int]] = field(default_factory=dict)   # key -> seasons with the key
    stat_kinds: dict[str, str] = field(default_factory=dict)       # key -> countable | derived_rate | non_numeric
    maps: set[str] = field(default_factory=set)
    modes: set[str] = field(default_factory=set)
    seasons: set[int] = field(default_factory=set)
    championships: dict[str, str] = field(default_factory=dict)    # id -> FACEIT's stored name (included only)
    # id -> the name people see (championship_display_name). A question may use either: the stored FACEIT name is
    # what the data says, the displayed name is what an answer calls the competition, and a name that is shown
    # must be a name that can be searched.
    championship_display: dict[str, str] = field(default_factory=dict)
    championship_season: dict[str, int] = field(default_factory=dict)
    championship_region: dict[str, str] = field(default_factory=dict)
    regions: set[str] = field(default_factory=set)
    # Capability (Stage 3): per championship, whether any source gives it map results / player stats; per declared
    # region, whether any source records player stats there at all (korea: no, by construction).
    capabilities: dict[str, dict[str, Any]] = field(default_factory=dict)
    region_player_stats: dict[str, bool] = field(default_factory=dict)
    # first and last series per championship (the series view), for reading "this stage" and saying when it was played
    championship_dates: dict[str, tuple[Any, Any]] = field(default_factory=dict)
    # championships whose only source is Liquipedia (`lp:`, Stage 4): no player stats, whether or not any of their series
    # has loaded yet, unless LAN stats are loaded for one (061: `capabilities` then says player_stats)
    liquipedia_only: set[str] = field(default_factory=set)
    # championships whose player stats all come from match pages (062): FACEIT competitions FACEIT recorded no player
    # for, such as 2026 Stage 3's regular seasons. Like a Liquipedia-only one, they hold the six page stats and no other.
    page_stats_only: set[str] = field(default_factory=set)
    # season-scoped team groups (043): the seasons each group has members in
    group_seasons: dict[str, set[int]] = field(default_factory=dict)

    @classmethod
    def from_db(cls, conn: psycopg.Connection) -> "SchemaInfo":
        info = cls()
        with conn.cursor() as cur:
            cur.execute("SELECT stat_key, season, stat_kind FROM stat_coverage_season")
            for r in cur.fetchall():
                info.stat_keys.setdefault(r["stat_key"], set()).add(r["season"])
                info.stat_kinds[r["stat_key"]] = r["stat_kind"]
            cur.execute("SELECT DISTINCT map_name, game_mode, season, region FROM agg_map_modes")
            for r in cur.fetchall():
                if r["map_name"]:
                    info.maps.add(r["map_name"])
                if r["game_mode"]:
                    info.modes.add(r["game_mode"])
                if r["season"] is not None:
                    info.seasons.add(r["season"])
                if r["region"]:
                    info.regions.add(r["region"])
            cur.execute("SELECT championship_id, map_results, player_stats, series FROM source_capabilities")
            for r in cur.fetchall():
                info.capabilities[r["championship_id"]] = {"map_results": bool(r["map_results"]),
                                                           "player_stats": bool(r["player_stats"]), "series": int(r["series"])}
            cur.execute("SELECT region, player_stats FROM region_sources")
            for r in cur.fetchall():
                info.region_player_stats[r["region"]] = bool(r["player_stats"])
            cur.execute("SELECT group_key, season FROM team_groups GROUP BY group_key, season")
            for r in cur.fetchall():
                info.group_seasons.setdefault(r["group_key"], set()).add(r["season"])
            cur.execute("""SELECT DISTINCT f.championship_id FROM fact_lan_player_maps f
                            WHERE NOT EXISTS (SELECT 1 FROM matches m JOIN match_players mp ON mp.match_id = m.match_id
                                               WHERE m.championship_id = f.championship_id)""")
            info.page_stats_only = {r["championship_id"] for r in cur.fetchall()}
            cur.execute("SELECT championship_id, min(played_at) AS first_at, max(played_at) AS last_at FROM series "
                        "WHERE championship_id IS NOT NULL GROUP BY championship_id")
            for r in cur.fetchall():
                info.championship_dates[r["championship_id"]] = (r["first_at"], r["last_at"])
            cur.execute("SELECT championship_id, name, championship_display_name(name) AS display_name, season, "
                        "scope_region, source FROM championships WHERE include")
            for r in cur.fetchall():
                cid = r["championship_id"]
                info.championships[cid] = r["name"]
                if r["source"] == "liquipedia":
                    info.liquipedia_only.add(cid)
                info.championship_display[cid] = r["display_name"] or r["name"]
                if r["scope_region"]:
                    info.championship_region[cid] = r["scope_region"]
                if r["season"] is not None:
                    info.seasons.add(r["season"])
                    info.championship_season[cid] = r["season"]
        conn.commit()
        return info

    # ---- relative periods
    def stages(self, region: Optional[str] = None, season: Optional[int] = None) -> list[tuple[int, int, list[str]]]:
        """(season, stage number, championship ids) of every stage with series in scope, oldest first.

        A stage is every included championship whose OWCS name says "Stage N" in that season ("Regular Season",
        "Playoffs" and "Relegation" alike), in the given region when one is asked for. NA and EMEA run their stages
        side by side, so without a region a stage is both.
        """
        out: dict[tuple[int, int], list[str]] = {}
        for cid in self.championship_dates:
            if cid not in self.championships or self.championship_season.get(cid) is None:
                continue
            if region is not None and self.championship_region.get(cid) not in (None, region):
                continue
            if season is not None and self.championship_season[cid] != season:
                continue
            m = re.search(r"\bstage\s*(\d+)\b", fold(self.championship_display.get(cid, self.championships[cid])))
            if m:
                out.setdefault((self.championship_season[cid], int(m.group(1))), []).append(cid)
        return [(se, n, sorted(cids)) for (se, n), cids in sorted(out.items())]

    def seasons_played(self) -> list[int]:
        """Seasons with series in scope, oldest first."""
        return sorted({self.championship_season[c] for c in self.championship_dates
                       if c in self.championships and self.championship_season.get(c) is not None})

    # ---- lookups used by validation and compilation
    # Sorted: a set's order is the process's hash seed, so with "Control" and "control" both stored, one process
    # answered every Control question from 2 maps and another from 1,218. 048 keeps one spelling stored; this keeps the
    # choice the same in every process regardless, and never takes a rarer spelling because a question typed it.
    def match_map(self, name: str) -> Optional[str]:
        f = fold(name)
        maps = sorted(self.maps)
        return next((m for m in maps if fold(m) == f), None) or next((m for m in maps if f and f in fold(m)), None)

    def match_mode(self, name: str) -> Optional[str]:
        f = fold(name)
        return next((m for m in sorted(self.modes) if fold(m) == f), None)

    def match_championships(self, text: str, season: Optional[int] = None, region: Optional[str] = None) -> list[tuple[str, str]]:
        """All included championships one of whose names contains every word of `text` (folded).

        A championship answers to its FACEIT name and to its displayed OWCS name; the words must all come from the
        same one, so "stage 2 playoffs" cannot be assembled from two different names. Season and region are read
        from the championship's own columns when known (FACEIT League names carry no year), else from its name.
        """
        folded = fold(text)
        # "stage 2" is one thing: its digit must follow the word, and may not be read out of "2026".
        stages = re.findall(r"\bstage\s*(\d+)\b", folded)
        words = [w for w in re.sub(r"\bstage\s*\d+\b", " ", folded).split() if w not in {"the", "in", "at", "of"}]

        def has_all(name: str) -> bool:
            if "road" not in words:             # Korea's Road to World Finals is not the World Finals
                name = name.replace("road to world finals", " ")
            tokens = re.findall(r"[a-z0-9]+", name)
            return (all(re.search(rf"\bstage {n}\b", name) for n in stages)
                    and all(w in tokens or (len(w) >= 3 and any(t.startswith(w) for t in tokens)) for w in words))

        out = []
        for cid, stored in self.championships.items():
            shown = self.championship_display.get(cid, stored)
            names = [fold(n) for n in dict.fromkeys((stored, shown))]
            if not any(has_all(n) for n in names):
                continue
            if season is not None:
                known = self.championship_season.get(cid)
                if (known != season) if known is not None else not any(str(season) in n for n in names):
                    continue
            if region is not None and region != "international":
                known = self.championship_region.get(cid)
                if (known != region) if known is not None else not any(f" {region} " in f" {n} " for n in names):
                    continue
            out.append((cid, shown))
        return sorted(out, key=lambda x: x[1])


@dataclass
class Validated:
    query: StructuredQuery
    championship_ids: list[str] = field(default_factory=list)   # resolved championship filter (may be several)
    map_name: Optional[str] = None
    mode_name: Optional[str] = None
    notes: list[str] = field(default_factory=list)
    results_only_parts: list[str] = field(default_factory=list)   # competitions in the slice that carry no player stats
    # the same, for a page to fold away: {"missing", "note" (its sentence in `notes`), "events": [{"name", "season"}]}
    results_only: Optional[dict[str, Any]] = None
    stat_kind: Optional[str] = None                                # countable | derived_rate | non_numeric, for a stat key


# ------------------------------------------------------------------ capability

_LAN_METRICS = frozenset(LAN_STATS.values()) | {RATIO_KEY}
_WHERE_STATS = ("player stats exist only where FACEIT recorded a map (NA and EMEA) or match-page stats are "
                "loaded for the event (the LANs and 2026 Stage 3).")


def needs(q: StructuredQuery, info: SchemaInfo) -> str:
    """What a question needs from its slice: 'player_stats', 'maps' or 'series'."""
    if q.metric and q.metric in info.stat_keys:
        return "player_stats"
    if q.intent == "versus":
        return "maps"            # a player's record too: it counts every map played, with stats or without (045)
    if q.metric == "kd_ratio" or (q.entity == "player" and q.intent in ("leaderboard", "entity_stat", "map_stats")):
        return "player_stats"
    if q.intent in ("map_stats", "season_compare") or (q.metric or "").startswith("map"):
        return "maps"
    return "series"


def slice_championships(q: StructuredQuery, info: SchemaInfo, champ_ids: list[str]) -> list[str]:
    """The championships a question draws on: the resolved filter, else every included one in its season/region."""
    if champ_ids:
        return list(champ_ids)
    f = q.filters
    return [cid for cid in info.championships
            if (f.season is None or info.championship_season.get(cid) in (None, f.season))
            and (f.region is None or info.championship_region.get(cid) in (None, f.region)
                 or (counts_asia(q) and info.championship_region.get(cid) == "asia"))]


def capability(q: StructuredQuery, info: SchemaInfo, champ_ids: list[str]) -> tuple[str, list[str]]:
    """('full' | 'partial' | 'none', the results-only competitions) for what this question needs.

    'none' means no championship in the slice can answer it, or the region is declared results-only and holds no
    data yet; 'partial' names the competitions that cannot, so the answer can say which part it could not rank.
    """
    need = needs(q, info)
    if need == "series":
        return "full", []
    key = "player_stats" if need == "player_stats" else "map_results"
    cids = slice_championships(q, info, champ_ids)
    if not cids:
        region = q.filters.region
        if region and info.region_player_stats.get(region) is False and need == "player_stats":
            return "none", [label(region)]
        return "full", []
    # an included championship with no series at all is empty, not results-only: leave that to the no-data path. A
    # Liquipedia-only one has player stats only where LAN stats are loaded (061), and then only the six they hold;
    # its map results are Liquipedia's own (041) and count like any other.
    lan_has = lan_records(q.metric, info)
    lacking = [cid for cid in cids
               if ((cid in info.liquipedia_only or cid in info.page_stats_only) and key == "player_stats"
                   and not (lan_has and info.capabilities.get(cid, {}).get("player_stats")))
               or (info.capabilities.get(cid, {}).get(key) is False and info.capabilities.get(cid, {}).get("series", 0) > 0)]
    if not lacking:
        return "full", []
    names = sorted({info.championship_display.get(cid, info.championships.get(cid, cid)) for cid in lacking})
    return ("none" if len(lacking) == len(cids) else "partial"), names


def lan_records(metric: Optional[str], info: SchemaInfo) -> bool:
    """Whether LAN pages carry what this metric reads: one of their six stats, or a rate worked out from them."""
    return metric not in info.stat_keys or metric in _LAN_METRICS


def _has_lan_stats(display_name: str, info: SchemaInfo) -> bool:
    return any(info.capabilities.get(cid, {}).get("player_stats") for cid in info.liquipedia_only | info.page_stats_only
               if info.championship_display.get(cid, info.championships.get(cid, cid)) == display_name)


def no_player_stats(region: str) -> str:
    return f"there are no player stats for {region}: its results come from Liquipedia, which records none"


STATS_WHERE = ("Records, head-to-heads and map win rates are answerable there. Player stats exist for NA and EMEA, and for "
               "the LAN events and 2026 Stage 3, whose match-page stats are loaded.")


def and_list(names: list[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


LAN_LIST = and_list(list(LAN_STATS.values()))
LAN_TIP = "Ask for one of those stats, or for K/D."


def _named(parts: list[str], info: SchemaInfo) -> list[str]:
    """The results-only competitions as a note names them: Korea, China and Asia each once, not their 36 events."""
    region_of = {info.championship_display.get(cid, n): info.championship_region.get(cid) for cid, n in info.championships.items()}
    out = [n for n in parts if region_of.get(n) not in LIQUIPEDIA_ONLY]
    for region in LIQUIPEDIA_ONLY:
        events = [n for n in parts if region_of.get(n) == region]
        if events:
            out.append(events[0] if len(events) == 1 else f"{label(region)} ({len(events)} events)")
    return out


ValidationResult = Union[Validated, Unanswerable]


_PERIOD_WORDS = {"this_season": "this year / this season", "last_season": "last year / last season", "this_stage": "this stage",
                 "last_stage": "last stage"}


def resolve_period(q: StructuredQuery, info: SchemaInfo) -> Union[tuple[StructuredQuery, Optional[str]], Unanswerable]:
    """Read "this year", "last season", "this stage", "last stage" against the data: (query with a season and, for a
    stage, a championship filter; the note that says what it was read as).

    The current season is the most recent season in scope and the current stage the most recent stage with series
    (by season, then stage number), in the asked region if there is one. Nothing reads today's date: between stages
    "this stage" is the stage just finished, and the note gives its dates so a reader can see it is over; in January,
    before the new season's first series, "this year" is still the last season played, and the note says which.
    A year asked for as well ("this stage in 2025") picks the period within that year.
    """
    f = q.filters
    if not f.period:
        return q, None
    words = _PERIOD_WORDS[f.period]

    def read_as(**found: Any) -> StructuredQuery:
        return q.model_copy(update={"filters": f.model_copy(update={**found, "period": None})})

    if f.period in ("this_season", "last_season"):
        played = info.seasons_played() or sorted(info.seasons)
        if f.season is not None:
            return read_as(), f"'{words}' was given with {f.season}; the year asked for is used"
        if not played or (f.period == "last_season" and len(played) < 2):
            return Unanswerable(code="no_data", reason=f"there is no {words} in scope: seasons with data: "
                                + (", ".join(map(str, played)) or "none"))
        season = played[-1] if f.period == "this_season" else played[-2]
        why = "the most recent season in scope" if f.period == "this_season" else "the season before the most recent in scope"
        return read_as(season=season), f"'{words}' is read as the {season} season, {why}."
    stages = info.stages(f.region, f.season)
    need = 1 if f.period == "this_stage" else 2
    if len(stages) < need:
        where = f" in {label(f.region)}" if f.region else ""
        return Unanswerable(code="no_data", reason=f"there is no {words}{where} in scope: no stage has series"
                            + (f" in {f.season}" if f.season else ""))
    season, n, cids = stages[-need]
    dates = [d for c in cids for d in info.championship_dates.get(c, ()) if d is not None]
    regions = sorted({label(info.championship_region.get(c)) for c in cids} - {""})
    played = f", played {min(dates):%Y-%m-%d} to {max(dates):%Y-%m-%d}" if dates else ""
    why = "the most recent stage in scope" if f.period == "this_stage" else "the stage before the most recent in scope"
    champ = f"stage {n}" + (f" {f.championship}" if f.championship else "")
    return (read_as(season=season, championship=champ),
            f"'{words}' is read as OWCS {season} Stage {n} ({and_list(regions) or 'all regions'}), {why}{played}.")


def _validate_placement(q: StructuredQuery, info: SchemaInfo) -> ValidationResult:
    """A placing belongs to one event: the question must name one, and it must be in scope."""
    f = q.filters
    if not f.championship:
        return Unanswerable(code="invalid_query", reason="a placing is per event: name the event, e.g. `who won the 2025 world finals`")
    matches = info.match_championships(f.championship, f.season, f.region)
    if not matches:
        return Unanswerable(code="no_data", reason=f"no tournament in scope matches '{f.championship}'"
                                                   + (f" in {f.season}" if f.season else ""))
    return Validated(query=q, championship_ids=[cid for cid, _ in matches],
                     notes=several_matched(f.championship, matches, "events; placings are listed for each"))


def several_matched(asked: str, matches: list[tuple[str, str]], covers: str) -> list[str]:
    """The note that a competition's words matched more than one, naming them; nothing when it was one."""
    if len(matches) < 2:
        return []
    return [f"'{asked}' matched {len(matches)} {covers}: " + "; ".join(n for _, n in matches)[:300]]


def no_season(season: int, info: SchemaInfo) -> Unanswerable:
    have = ", ".join(str(s) for s in sorted(info.seasons)) or "none"
    return Unanswerable(code="no_data", reason=f"no data for the {season} season; seasons with data: {have}")


def no_region(region: str, info: SchemaInfo) -> Unanswerable:
    return Unanswerable(code="no_data", reason=f"no data for {label(region)}; regions with data: "
                                                f"{', '.join(sorted(map(label, info.regions)))}")


def _unknown_stat(metric: str, info: SchemaInfo, otherwise: list[str]) -> Unanswerable:
    """A stat the warehouse does not hold: the close names, or `otherwise`."""
    close = get_close_matches(metric, list(info.stat_keys), n=3, cutoff=0.6)
    return Unanswerable(code="unsupported_metric", reason=f"'{metric}' is not a stat in the warehouse",
                        suggestions=[f"did you mean: {', '.join(close)}"] if close else otherwise)


def validate(q: StructuredQuery, info: SchemaInfo) -> ValidationResult:
    notes: list[str] = []
    f = q.filters

    if not info.stat_keys and not info.seasons:
        return Unanswerable(code="no_data",
                            reason="the warehouse has no included, ingested matches yet, so nothing can be answered",
                            suggestions=["Review scope/classification_report.md, then `load-manifest --accept-proposals`, `backfill` and `refresh`."])

    # --- per-side seasons on a comparison
    for side in ("subject_season", "opponent_season"):
        val = getattr(f, side)
        if val is not None and val not in info.seasons:
            return no_season(val, info)

    if q.intent == "placement":
        return _validate_placement(q, info)
    if f.group:
        have = sorted(info.group_seasons.get(f.group, set()))
        if not have:
            return Unanswerable(code="no_data", reason=f"no {f.group} teams are recorded yet")
        if f.season is not None and f.season not in have:
            return Unanswerable(code="no_data",
                                reason=f"no {f.group} teams are recorded for {f.season}; seasons with them: "
                                       f"{', '.join(map(str, have))}")
        if q.intent == "team_group":
            return Validated(query=q)

    # --- metric
    if q.intent in ("versus", "season_compare"):
        if q.metric and q.metric not in DERIVED_METRICS and q.metric not in info.stat_keys:
            return Unanswerable(code="unsupported_metric",
                                reason=f"'{q.metric}' is not a stat in the warehouse")
    elif q.intent != "stat_availability":
        if q.metric is None:
            return Unanswerable(code="invalid_query", reason="no metric given")
        if q.metric in DERIVED_METRICS:
            if q.entity == "player" and q.metric not in PLAYER_DERIVED and q.intent in ("leaderboard", "entity_stat"):
                return Unanswerable(code="unsupported_metric", reason=f"{q.metric} is a team metric; ask about a team or use K/D for players")
        elif info.stat_kinds.get(q.metric) == "non_numeric":
            return Unanswerable(
                code="unsupported_metric",
                reason=f"'{q.metric}' is a label, not a number, so it cannot be ranked or totalled",
                suggestions=[f"'{q.metric}' can filter or group results once that is supported; "
                             "ask `what stats are available` for the numeric keys."])
        elif q.metric not in info.stat_keys:
            base = q.metric.replace("/10m", "")
            if q.metric.endswith("/10m") and base in info.stat_keys:
                return Unanswerable(code="unsupported_metric",
                                    reason=f"per-10-minute {base} is only available where FACEIT provides it (2026-era payloads); "
                                           f"no season in the warehouse carries '{q.metric}'",
                                    suggestions=[f"Ask for total or per-map {base} instead."])
            return _unknown_stat(q.metric, info, ["Ask `what stats are available`."])
    elif q.metric is not None and q.metric not in info.stat_keys:
        return _unknown_stat(q.metric, info, [])

    # --- season
    if f.season is not None and f.season not in info.seasons:
        return no_season(f.season, info)

    player_stats = needs(q, info) == "player_stats"

    # --- region
    if f.region is not None and info.regions and f.region not in info.regions:
        # a declared results-only region refuses a player-stat question for that reason, not for lack of data
        if info.region_player_stats.get(f.region) is False and player_stats:
            return Unanswerable(code="results_only",
                                reason=no_player_stats(label(f.region)), suggestions=[STATS_WHERE])
        return no_region(f.region, info)

    # --- map / mode
    map_name = mode_name = None
    if f.map:
        map_name = info.match_map(f.map)
        if not map_name:
            close = get_close_matches(fold(f.map), [fold(m) for m in info.maps], n=3, cutoff=0.6)
            return Unanswerable(code="no_data", reason=f"no maps named '{f.map}' in the warehouse",
                                suggestions=[f"maps with data: {', '.join(sorted(info.maps))}"] + ([f"did you mean: {', '.join(close)}"] if close else []))
    if f.mode:
        mode_name = info.match_mode(f.mode)
        if not mode_name:
            return Unanswerable(code="no_data", reason=f"no game mode '{f.mode}' in the warehouse; modes with data: {', '.join(sorted(info.modes))}")

    # --- championship
    champ_ids: list[str] = []
    if f.championship:
        matches = info.match_championships(f.championship, f.season, f.region)
        if not matches:
            return Unanswerable(code="no_data", reason=f"no tournament in scope matches '{f.championship}'",
                                suggestions=[f"tournaments in scope: {', '.join(sorted(set(info.championship_display.values() or info.championships.values())))[:400]}"])
        champ_ids = [cid for cid, _ in matches]
        notes += several_matched(f.championship, matches, "tournaments; results cover all of them")

    # --- K/D is a player's number: asked of teams it ranked them by maps or series and answered ok
    if q.metric == "kd_ratio" and q.entity == "team" and q.intent in ("leaderboard", "entity_stat", "team_record"):
        return Unanswerable(code="unsupported_metric", reason="K/D is worked out per player, not for a team as a whole",
                            suggestions=["Try `who has the best K/D`, or add a team: `best K/D for a Twisted Minds player`."])

    # --- role
    # Role is recorded per player per map (match_players.role), not per player:
    # a flex player who played tank in some maps and DPS in others belongs to
    # both leaderboards for the maps they actually played that role. That only
    # has a clean meaning at player + map grain, so it is scoped there rather
    # than silently ignored or guessed at elsewhere.
    if (f.role is not None and q.intent != "stat_availability"
            and not (q.intent in ("leaderboard", "entity_stat") and q.entity == "player")):
        return Unanswerable(code="unsupported_question",
                            reason=f"a role filter ('{f.role}') is only supported for a player leaderboard or a "
                                   "player's own stat, since role is recorded per map",
                            suggestions=["Try e.g. `tank with the most eliminations` or `KSAA eliminations as tank`."])

    # --- combinations the compiler supports
    stat_key = None if q.metric in DERIVED_METRICS else q.metric
    if (q.intent in ("leaderboard", "entity_stat") and q.entity == "player" and stat_key and stat_key not in TYPED_STATS
            and (map_name or mode_name or f.team or f.region or f.role)):
        reason = (f"'{stat_key}' can only be sliced by season or tournament, not by map, mode, team or region "
                  f"(only these stats support that: {', '.join(TYPED_STATS)})")
        if f.role:
            reason = (f"'{stat_key}' can only be filtered by role for these stats: {', '.join(TYPED_STATS)} "
                      "(role is per map, so it needs a stat that is tracked per map)")
        return Unanswerable(code="unsupported_metric", reason=reason)
    if q.intent == "season_compare" and f.subject_season == f.opponent_season:
        return Unanswerable(code="invalid_query", reason="both sides name the same season, so there is nothing to compare")
    if q.intent == "head_to_head" and (map_name or mode_name):
        return Unanswerable(code="unsupported_question", reason="head-to-head is tracked per series, not per map; drop the map/mode filter")
    if q.intent == "stat_availability" and (f.map or f.mode or f.championship or f.role):
        notes.append("stat availability is reported per season; map/mode/tournament/role filters ignored")

    # --- capability: does any source give this slice what the question needs? Asked before the season's stat
    # coverage: a slice that can carry no player stats at all (a Liquipedia-only event) refuses for that reason,
    # not because its season happens to lack this one stat elsewhere ("final blows at EWC 2024": 2024's FACEIT
    # payloads carry 9 keys, but EWC 2024 carries none).
    cap, parts = capability(q, info, champ_ids)
    missing = "player stats" if player_stats else "map results"

    # --- metric availability in the requested season slice
    if cap != "none" and stat_key and f.season is not None and f.season not in info.stat_keys.get(stat_key, ()):
        with_stat = ", ".join(map(str, sorted(info.stat_keys.get(stat_key, ())))) or "none"
        return Unanswerable(code="no_data", reason=f"'{stat_key}' is not recorded for the {f.season} season (seasons with it: {with_stat})")

    lan_only = [n for n in parts if _has_lan_stats(n, info)]      # has player stats, not this one
    if cap == "none" and lan_only == parts:
        return Unanswerable(code="results_only",
                            reason=f"no source records '{q.metric}' for {', '.join(parts)}: its match-page player stats "
                                   f"are only {LAN_LIST}", suggestions=[LAN_TIP])
    if cap == "none":
        if player_stats and f.region in LIQUIPEDIA_ONLY:
            return Unanswerable(code="results_only", reason=no_player_stats(label(f.region)), suggestions=[STATS_WHERE])
        where = ", ".join(parts)
        return Unanswerable(code="results_only",
                            reason=f"no source records {missing} for {where}: results only, so there is nothing to rank or average",
                            suggestions=["Records, head-to-heads and placings are answerable there; " + _WHERE_STATS])
    if counts_asia(q) and (f.subject or f.team or f.player or f.opponent or q.entity == "team"):
        notes.append(ASIA_NOTE)
    results_only = None
    if cap == "partial" and lan_only:
        notes.append(f"no source records '{q.metric}' for {', '.join(lan_only)} (match-page player stats are only "
                     f"{LAN_LIST}), so that part is not in this answer")
        parts = [n for n in parts if n not in lan_only]
    if cap == "partial" and parts:
        note = ("results only for " + ", ".join(_named(parts, info)) + f": no source records {missing} there, so that part is not in "
                "this answer")
        notes.append(note)
        season_of = {info.championship_display.get(cid, name): info.championship_season.get(cid)
                     for cid, name in info.championships.items()}
        results_only = {"missing": missing, "note": note,
                        "events": [{"name": name, "season": season_of.get(name)} for name in parts]}

    return Validated(query=q, championship_ids=champ_ids, map_name=map_name, mode_name=mode_name, notes=notes,
                     results_only_parts=parts, results_only=results_only,
                     stat_kind=info.stat_kinds.get(stat_key or ""))
