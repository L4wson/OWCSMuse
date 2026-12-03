"""Grid's clue types for mixed puzzles: one small typed class each. Still a closed list, not a rules engine.

Every clue answers three questions about itself, from the same fact rows the Phase 0 modules load (`data.py`):

- `outcome(facts).answers`: every player who satisfies it, with one short line saying why
  ("14 maps together on SpaceStation Gaming, 2026 NA Stage 1").
- `outcome(facts).unverifiable`: the players it cannot judge, because the data that would decide is missing, not
  because they fail. Someone in a team's line-up for a series with no map stats may or may not have played.
- what it is: a short `label` for a phone-width header, a one-line `definition` that states its scope, and the
  sentence shown for a guess it cannot check.

A cell is the players who satisfy both of its clues, each on its own evidence (`cell()`), with one exception kept
from the beta: a role beside a season or a region means that role *in* that season or region, on the same maps.

Scope, unless a clue says otherwise: OWCS NA and EMEA main series (stages and playoffs), from FACEIT map stats.
Relegation and international events are not counted. "A map" always means a map FACEIT recorded player stats for.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from typing import Optional, Union

from conditions import STATS, per10_rates
from data import ROLES, Appearance, MapRow, Warehouse

MIN_ROLE_MAPS = 10          # the beta's floor for "played the role"
STAT_MIN_MAPS = 20          # maps in the role, in the season, before a per-10 rate is ranked
STAT_TOP_SHARE = 0.25
MAX_MAPS_A_SERIES = 7       # a best-of-7 at most: the bound on what an unrecorded series could add
SCOPE_REGIONS = ("na", "emea")
DALLAS = "OWCS 2024 Dreamhack Dallas"

ROLE_LABEL = {"Tank": "Tank", "Damage": "DPS", "Support": "Support"}
REGION_LABEL = {"na": "NA", "emea": "EMEA"}
STAGE_NAME = re.compile(r"^OWCS (\d{4}) (NA|EMEA) Stage (\d)")


@dataclass(frozen=True)
class Outcome:
    answers: dict[str, str]                 # player id -> why
    unverifiable: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Stage:
    key: str
    name: str
    season: int
    region: str
    playoff_championships: frozenset[str]
    winner: str                             # org_key
    runner_up: str
    source: str


@dataclass(frozen=True)
class Award:
    player_id: str
    award: str
    event: str
    date: Optional[str]
    source_url: str


def load_stages(path: Path) -> list[Stage]:
    """The stages whose records agree. A stage with a disagreement is no clue's evidence until a person settles it."""
    if not path.exists():
        return []
    return [
        Stage(s["key"], s["name"], s["season"], s["region"], frozenset(s["playoff_championships"]),
              s["winner"]["org_key"], s["runner_up"]["org_key"], s["source"])
        for s in json.loads(path.read_text(encoding="utf-8"))["stages"] if s.get("agree")
    ]


def load_awards(path: Path, include_unreviewed: bool = False) -> list[Award]:
    """Reviewed awards with a resolved player. `include_unreviewed` is for dry runs only."""
    if not path.exists():
        return []
    return [
        Award(a["player_id"], a["award"], a["event"], a.get("date"), a["source_url"])
        for a in json.loads(path.read_text(encoding="utf-8"))["awards"]
        if a.get("player_id") and (a.get("reviewed") or include_unreviewed)
    ]


def series_of(m: MapRow) -> str:
    return f"faceit:{m.match_id}"


def short_competition(name: str) -> str:
    """"OWCS 2026 NA Stage 1 Regular Season" -> "2026 NA Stage 1"."""
    m = STAGE_NAME.match(name)
    return f"{m.group(1)} {m.group(2)} Stage {m.group(3)}" if m else name.removeprefix("OWCS ")


def plural(n: int, word: str) -> str:
    """"1 series", "4 series", "1 map", "3 maps"."""
    return f"{n} {word}" if n == 1 or word.endswith("s") else f"{n} {word}s"


def years(seasons) -> str:
    seasons = sorted(set(seasons))
    return str(seasons[0]) if len(seasons) == 1 else f"{seasons[0]}-{seasons[-1]}"


def is_mapped(org_key: str) -> bool:
    """A reviewed organisation. `team:<id>` is a team id no org decision covers, standing as itself."""
    return not org_key.startswith("team:")


@dataclass
class Facts:
    """Everything a clue reads. `scoped` is NA and EMEA main series; `full` adds relegation and international."""
    full: Warehouse
    stages: list[Stage] = field(default_factory=list)
    awards: list[Award] = field(default_factory=list)

    @cached_property
    def scoped(self) -> Warehouse:
        keep = {cid for cid, c in self.full.championships.items() if c.tier == "main" and c.region in SCOPE_REGIONS}
        return replace(
            self.full,
            appearances=[a for a in self.full.appearances if a.championship_id in keep],
            map_rows=[m for m in self.full.map_rows if m.championship_id in keep],
            team_series=[], placements=[],
            championships={cid: c for cid, c in self.full.championships.items() if cid in keep},
        )

    @cached_property
    def maps(self) -> list[MapRow]:
        return self.scoped.map_rows

    @cached_property
    def lineups(self) -> list[Appearance]:
        return self.scoped.appearances

    @cached_property
    def main_presence(self) -> set[str]:
        """Everyone in a main-tier line-up anywhere, international events included."""
        main = {cid for cid, c in self.full.championships.items() if c.tier == "main"}
        return {a.player_id for a in self.full.appearances if a.championship_id in main}

    @cached_property
    def maps_by_player(self) -> dict[str, list[MapRow]]:
        out: dict[str, list[MapRow]] = defaultdict(list)
        for m in self.maps:
            out[m.player_id].append(m)
        return out

    @cached_property
    def lineups_by_player(self) -> dict[str, list[Appearance]]:
        out: dict[str, list[Appearance]] = defaultdict(list)
        for a in self.lineups:
            out[a.player_id].append(a)
        return out

    @cached_property
    def recorded_series(self) -> dict[str, set[str]]:
        """player -> the series they have at least one recorded map in."""
        out: dict[str, set[str]] = defaultdict(set)
        for m in self.maps:
            out[m.player_id].add(series_of(m))
        return out

    def unrecorded_series(self, player_id: str, keep=lambda a: True) -> int:
        """Series the player was in the line-up for with no map of theirs on record: what the data cannot see."""
        seen = self.recorded_series.get(player_id, set())
        return len({a.series_id for a in self.lineups_by_player.get(player_id, []) if keep(a) and a.series_id not in seen})

    def name(self, player_id: str) -> str:
        return self.full.player_names.get(player_id) or "(no name)"

    def org(self, org_key: str) -> str:
        return self.full.org_names.get(org_key) or org_key

    def competition(self, championship_id: str) -> str:
        c = self.full.championships.get(championship_id)
        return c.name if c else championship_id


NO_MAP_DATA = "We don't have map data for this player {where}, so this can't be checked."

# Owner, 2026-12-03: a line-up is proof of play. Liquipedia's line-ups for the stages with no map stats list no
# player who did not play, and FACEIT's hold a substitute only when he played a map. So a player in a series'
# line-up played it: every "did they play" clue counts a line-up as well as a map. A line-up still says nothing about
# how many maps, in which role or with which stats, so those clues keep needing maps.
LINEUP_NOTE = "a map on record, or a series line-up where there are no map stats"


# ---- role, season, region: the beta's clues, now also usable beside any other ---------------------------------------

@dataclass(frozen=True)
class RoleClue:
    role: str                               # Tank | Damage | Support
    family = "role"
    anchor = None

    def __post_init__(self):
        if self.role not in ROLES:
            raise ValueError(f"unknown role {self.role!r}")

    @property
    def key(self) -> str:
        return f"role:{ROLE_LABEL[self.role].lower()}"

    @property
    def label(self) -> str:
        return ROLE_LABEL[self.role]

    @property
    def definition(self) -> str:
        return (f"{MIN_ROLE_MAPS}+ maps as {ROLE_LABEL[self.role]} in OWCS NA/EMEA main series (FACEIT map stats). "
                "Beside a season or region, the maps must be in that season or region.")

    cannot_verify = "We don't have role data for this player: their maps are in stages with no map stats."

    def params(self) -> dict:
        return {"type": "role", "role": self.role}

    def outcome(self, f: Facts) -> Outcome:
        n = Counter(m.player_id for m in f.maps if m.role == self.role)
        with_role = {m.player_id for m in f.maps if m.role}
        return Outcome({p: f"{c} {ROLE_LABEL[self.role]} maps" for p, c in n.items() if c >= MIN_ROLE_MAPS},
                       frozenset(f.main_presence - with_role))


@dataclass(frozen=True)
class SeasonClue:
    season: int
    family = "season"
    anchor = None

    @property
    def key(self) -> str:
        return f"season:{self.season}"

    @property
    def label(self) -> str:
        return f"Played in {self.season}"

    @property
    def definition(self) -> str:
        return f"Played in OWCS NA/EMEA main series in the {self.season} season: {LINEUP_NOTE}."

    @property
    def cannot_verify(self) -> str:
        return NO_MAP_DATA.format(where=f"in the {self.season} stages they were rostered in")

    def params(self) -> dict:
        return {"type": "season", "season": self.season}

    def on(self, row) -> bool:
        return row.season == self.season

    def outcome(self, f: Facts) -> Outcome:
        n = Counter(m.player_id for m in f.maps if m.season == self.season)
        answers = {p: f"{c} maps in {self.season}" for p, c in n.items()}
        series = Counter(a.player_id for a in f.lineups if a.season == self.season and a.player_id not in answers)
        answers |= {p: f"{plural(c, 'series')} in {self.season}" for p, c in series.items()}
        return Outcome(answers)


@dataclass(frozen=True)
class AllSeasonsClue:
    family = "season"
    anchor = None
    key = "season:all3"
    label = "Played all 3 seasons"
    definition = f"Played in OWCS NA/EMEA main series in each of 2024, 2025 and 2026: {LINEUP_NOTE}, each season."
    cannot_verify = NO_MAP_DATA.format(where="in one of the seasons they were rostered in")

    def params(self) -> dict:
        return {"type": "all_seasons"}

    def outcome(self, f: Facts) -> Outcome:
        played: dict[str, Counter] = defaultdict(Counter)
        for m in f.maps:
            played[m.player_id][m.season] += 1
        listed: dict[str, set[int]] = defaultdict(set)
        for a in f.lineups:
            listed[a.player_id].add(a.season)
        answers = {p: f"{sum(c.values())} maps across 2024, 2025 and 2026" for p, c in played.items() if len(c) == 3}
        answers |= {p: "In line-ups in 2024, 2025 and 2026" for p, s in listed.items()
                    if p not in answers and len(s | set(played.get(p, ()))) == 3}
        return Outcome(answers)


@dataclass(frozen=True)
class RegionClue:
    region: str                             # na | emea: where the competition was, not where the player is from
    family = "region"
    anchor = None

    def __post_init__(self):
        if self.region not in SCOPE_REGIONS:
            raise ValueError(f"unknown region {self.region!r}")

    @property
    def key(self) -> str:
        return f"region:{self.region}"

    @property
    def label(self) -> str:
        return f"Played in {REGION_LABEL[self.region]}"

    @property
    def definition(self) -> str:
        return f"Played in an OWCS {REGION_LABEL[self.region]} main-series competition: {LINEUP_NOTE}."

    @property
    def cannot_verify(self) -> str:
        return NO_MAP_DATA.format(where=f"in the {REGION_LABEL[self.region]} stages they were rostered in")

    def params(self) -> dict:
        return {"type": "region", "region": self.region}

    def on(self, row) -> bool:
        return row.region == self.region

    def outcome(self, f: Facts) -> Outcome:
        n = Counter(m.player_id for m in f.maps if m.region == self.region)
        answers = {p: f"{c} maps in {REGION_LABEL[self.region]}" for p, c in n.items()}
        series = Counter(a.player_id for a in f.lineups if a.region == self.region and a.player_id not in answers)
        answers |= {p: f"{plural(c, 'series')} in {REGION_LABEL[self.region]}" for p, c in series.items()}
        return Outcome(answers)


@dataclass(frozen=True)
class BothRegionsClue:
    family = "region"
    anchor = None
    key = "region:both"
    label = "Played in NA and EMEA"
    definition = f"Played in an OWCS NA competition and an OWCS EMEA one, main series: {LINEUP_NOTE}, in each."
    cannot_verify = NO_MAP_DATA.format(where="in one of the regions they were rostered in")

    def params(self) -> dict:
        return {"type": "both_regions"}

    def outcome(self, f: Facts) -> Outcome:
        played: dict[str, Counter] = defaultdict(Counter)
        for m in f.maps:
            played[m.player_id][m.region] += 1
        listed: dict[str, set[str]] = defaultdict(set)
        for a in f.lineups:
            listed[a.player_id].add(a.region)
        answers = {p: f"{c['na']} maps in NA, {c['emea']} in EMEA" for p, c in played.items() if c["na"] and c["emea"]}
        answers |= {p: "In NA and EMEA line-ups" for p, r in listed.items()
                    if p not in answers and len(r | {k for k, v in played.get(p, Counter()).items() if v}) == 2}
        return Outcome(answers)


# ---- teammates and teams ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class TeammateClue:
    player_id: str
    name: str                               # a label only; the id decides
    family = "teammate"

    @property
    def anchor(self) -> str:
        return self.player_id

    @property
    def key(self) -> str:
        return f"teammate:{self.player_id}"

    @property
    def label(self) -> str:
        return f"Teammate of {self.name}"

    @property
    def definition(self) -> str:
        return (f"Played for the same team as {self.name} in the same stage, OWCS NA/EMEA main series: a map "
                f"together, or both in that organisation's line-ups in that stage (line-ups count as played where "
                f"there are no map stats). {self.name} is not an answer.")

    @property
    def cannot_verify(self) -> str:
        return f"There is no line-up on record that would tell whether they were on {self.name}'s team."

    def params(self) -> dict:
        return {"type": "teammate", "player_id": self.player_id}

    def outcome(self, f: Facts) -> Outcome:
        # the anchor's maps, as (match, map number, the team they were on for it)
        mine = {(m.match_id, m.round_number, m.org_key) for m in f.maps_by_player.get(self.player_id, [])}
        shared: dict[str, Counter] = defaultdict(Counter)
        for m in f.maps:
            if m.player_id != self.player_id and (m.match_id, m.round_number, m.org_key) in mine:
                shared[m.player_id][(m.org_key, short_competition(f.competition(m.championship_id)))] += 1
        answers = {}
        for player, where in shared.items():
            total = sum(where.values())
            (org_key, stage), most = where.most_common(1)[0]
            if most == total:
                answers[player] = f"{total} map{'s' if total != 1 else ''} together on {f.org(org_key)}, {stage}"
            else:
                answers[player] = f"{total} maps together, most on {f.org(org_key)} in {stage}"
        # Owner, 2026-12-03: a line-up is proof of play, and players on one organisation's line-ups in the same
        # stage are teammates. That reaches the stages with no map stats (Team Peps in 2026 Stage 3). A season is too
        # wide: Bliss (SpaceStation Gaming, 2025 Stage 1) and Kronik (the same org, 2025 Stage 3) never played
        # together. A stage's regular season and playoffs are one stage. An unmapped team id stands as itself.
        def stage(a: Appearance) -> str:
            return short_competition(f.competition(a.championship_id))

        mine_stages = {(a.org_key, stage(a)) for a in f.lineups_by_player.get(self.player_id, [])}
        rostered: dict[str, dict[tuple[str, str], int]] = defaultdict(dict)
        for a in f.lineups:
            if a.player_id != self.player_id and a.player_id not in answers and (a.org_key, stage(a)) in mine_stages:
                rostered[a.player_id][(a.org_key, stage(a))] = a.season
        for player, where in rostered.items():
            (org_key, name), _season = sorted(where.items(), key=lambda w: (-w[1], w[0]))[0]   # the latest stage
            more = f", and {len(where) - 1} more stage" + ("s" if len(where) > 2 else "") if len(where) > 1 else ""
            answers[player] = f"Both on {f.org(org_key)} in {name}{more}"
        return Outcome(answers, frozenset())


@dataclass(frozen=True)
class OrgClue:
    org_key: str
    name: str
    family = "org"
    anchor = None

    def __post_init__(self):
        if not is_mapped(self.org_key):
            raise ValueError(f"{self.org_key} is a team id no org decision covers: only a mapped org can be a clue")

    @property
    def key(self) -> str:
        return f"org:{self.org_key}"

    @property
    def label(self) -> str:
        return f"Played for {self.name}"

    @property
    def definition(self) -> str:
        return (f"Played for {self.name} in OWCS NA/EMEA main series: {LINEUP_NOTE}. The team is the "
                "organisation as reviewed in OWCS Muse, at the time of each series.")

    @property
    def cannot_verify(self) -> str:
        return f"They were rostered for {self.name} only in series we have no map data for."

    def params(self) -> dict:
        return {"type": "org", "org_key": self.org_key}

    def outcome(self, f: Facts) -> Outcome:
        n: Counter = Counter()
        seasons: dict[str, set[int]] = defaultdict(set)
        for m in f.maps:
            if m.org_key == self.org_key:
                n[m.player_id] += 1
                seasons[m.player_id].add(m.season)
        answers = {p: f"{c} maps for {self.name}, {years(seasons[p])}" for p, c in n.items()}
        listed: dict[str, set[str]] = defaultdict(set)
        for a in f.lineups:
            if a.org_key == self.org_key and a.player_id not in answers:
                listed[a.player_id].add(a.series_id)
                seasons[a.player_id].add(a.season)
        answers |= {p: f"In {self.name}'s line-up for {plural(len(s), 'series')}, {years(seasons[p])}"
                    for p, s in listed.items()}
        return Outcome(answers)


@dataclass(frozen=True)
class OrgCountClue:
    n: int
    family = "org"
    anchor = None

    @property
    def key(self) -> str:
        return f"orgs:{self.n}"

    @property
    def label(self) -> str:
        return f"Played for {self.n}+ orgs"

    @property
    def definition(self) -> str:
        return (f"Played for {self.n} or more reviewed organisations in OWCS NA/EMEA main series ({LINEUP_NOTE}). "
                "A team not yet mapped to an organisation is not counted.")

    cannot_verify = "Some of their teams are not mapped to an organisation yet, so we can't count their orgs."

    def params(self) -> dict:
        return {"type": "org_count", "n": self.n}

    def outcome(self, f: Facts) -> Outcome:
        played: dict[str, set[str]] = defaultdict(set)          # a map or a line-up: both are proof of play
        for m in f.maps:
            if is_mapped(m.org_key):
                played[m.player_id].add(m.org_key)
        unmapped: set[str] = set()
        for a in f.lineups:
            if is_mapped(a.org_key):
                played[a.player_id].add(a.org_key)
            else:
                unmapped.add(a.player_id)
        answers = {
            p: f"{len(orgs)} orgs: " + ", ".join(sorted(f.org(k) for k in orgs))
            for p, orgs in played.items() if len(orgs) >= self.n
        }
        # not provably short: an unmapped stint could be one more org
        return Outcome(answers, frozenset(unmapped - set(answers)))


# ---- stages, awards, international events -----------------------------------------------------------------------

def _stage_players(f: Facts, stages: list[Stage], finalists: bool) -> Outcome:
    """Players with 1+ playoff map for a stage's champion (or either finalist), and those only rostered there."""
    teams = {(cid, org) for s in stages for cid in s.playoff_championships
             for org in ((s.winner, s.runner_up) if finalists else (s.winner,))}
    stage_of = {cid: s for s in stages for cid in s.playoff_championships}
    maps: dict[str, Counter] = defaultdict(Counter)
    for m in f.maps:
        if (m.championship_id, m.org_key) in teams:
            maps[m.player_id][(stage_of[m.championship_id].key, m.org_key)] += 1
    answers = {}
    for player, where in maps.items():
        (stage_key, org_key), n = sorted(where.items(), key=lambda kv: (kv[0][0], kv[0][1]))[0]
        stage = next(s for s in stages if s.key == stage_key)
        verb = "Won" if org_key == stage.winner else "Runner-up in"
        more = f", and {len(where) - 1} more" if len(where) > 1 else ""
        answers[player] = f"{verb} {short_competition(stage.name)} with {f.org(org_key)} ({n} playoff maps){more}"
    rostered: dict[str, set[tuple[str, str]]] = defaultdict(set)     # a playoff line-up is proof of play too
    for a in f.lineups:
        if (a.championship_id, a.org_key) in teams and a.player_id not in answers:
            rostered[a.player_id].add((stage_of[a.championship_id].key, a.org_key))
    for player, where in rostered.items():
        stage_key, org_key = sorted(where)[0]
        stage = next(s for s in stages if s.key == stage_key)
        verb = "Won" if org_key == stage.winner else "Runner-up in"
        more = f", and {len(where) - 1} more" if len(where) > 1 else ""
        answers[player] = f"{verb} {short_competition(stage.name)} with {f.org(org_key)} (in the playoff line-up){more}"
    return Outcome(answers)


def _stage_scope(region: Optional[str], season: Optional[int]) -> tuple[str, str]:
    """("an NA stage in 2025", "an OWCS NA stage's playoffs in the 2025 season"): the label's and the definition's words."""
    which = f"an {REGION_LABEL[region]} stage" if region else "a stage"
    where = f"OWCS {REGION_LABEL[region]}" if region else "OWCS NA or EMEA"
    when = f" in {season}" if season else ""
    return f"{which}{when}", f"an {where} stage's playoffs" + (f" in the {season} season" if season else "")


def _stage_key(kind: str, region: Optional[str], season: Optional[int]) -> str:
    return f"{kind}:{region or 'any'}" + (f":{season}" if season else "")


@dataclass(frozen=True)
class StageWinClue:
    region: Optional[str] = None            # None: either region
    season: Optional[int] = None            # None: any season
    family = "stage"
    anchor = None

    @property
    def key(self) -> str:
        return _stage_key("stage_win", self.region, self.season)

    @property
    def label(self) -> str:
        if not self.region and not self.season:
            return "Won an OWCS stage"
        return f"Won {_stage_scope(self.region, self.season)[0]}"

    @property
    def definition(self) -> str:
        return (f"Played in the playoffs for the team that won {_stage_scope(self.region, self.season)[1]}: "
                f"{LINEUP_NOTE}.")

    cannot_verify = ("They were on a stage winner's playoff roster, but we have no map data for those playoffs, "
                     "so we can't tell whether they played.")

    def params(self) -> dict:
        return {"type": "stage_win", "region": self.region, "season": self.season}

    def stages(self, f: Facts) -> list[Stage]:
        return [s for s in f.stages if self.region in (None, s.region) and self.season in (None, s.season)]

    def outcome(self, f: Facts) -> Outcome:
        return _stage_players(f, self.stages(f), finalists=False)


@dataclass(frozen=True)
class StageFinalClue:
    region: Optional[str] = None
    season: Optional[int] = None
    family = "stage"
    anchor = None

    @property
    def key(self) -> str:
        return _stage_key("stage_final", self.region, self.season)

    @property
    def label(self) -> str:
        if self.season:
            return (f"{REGION_LABEL[self.region]} stage" if self.region else "Stage") + f" finalist in {self.season}"
        return f"{REGION_LABEL[self.region]} stage finalist" if self.region else "Stage grand finalist"

    @property
    def definition(self) -> str:
        scope = _stage_scope(self.region, self.season)[1].replace("'s playoffs", "'s grand final")
        return f"Played in the playoffs for a team that reached {scope}, win or lose: {LINEUP_NOTE}."

    cannot_verify = ("They were on a stage finalist's playoff roster, but we have no map data for those playoffs, "
                     "so we can't tell whether they played.")

    def params(self) -> dict:
        return {"type": "stage_final", "region": self.region, "season": self.season}

    def stages(self, f: Facts) -> list[Stage]:
        return [s for s in f.stages if self.region in (None, s.region) and self.season in (None, s.season)]

    def outcome(self, f: Facts) -> Outcome:
        return _stage_players(f, self.stages(f), finalists=True)


@dataclass(frozen=True)
class AwardClue:
    family = "award"
    anchor = None
    key = "award:any"
    label = "Won an OWCS award"
    definition = "Named for an individual award (MVP, Super Star) at an OWCS event, per Liquipedia. Reviewed awards only."
    cannot_verify = "We can't check this."

    def params(self) -> dict:
        return {"type": "award"}

    def outcome(self, f: Facts) -> Outcome:
        won: dict[str, list[Award]] = defaultdict(list)
        for a in f.awards:
            won[a.player_id].append(a)
        answers = {}
        for player, awards in won.items():
            first = sorted(awards, key=lambda a: (a.date or "", a.award))[0]
            more = f", and {len(awards) - 1} more" if len(awards) > 1 else ""
            answers[player] = f"{first.award}, {first.event}{more}"
        return Outcome(answers)


@dataclass(frozen=True)
class LanClue:
    championship_id: Optional[str] = None   # None: any international event held ...
    name: str = ""
    season: Optional[int] = None            # ... or, with a season, any of that season's
    family = "lan"
    anchor = None

    def __post_init__(self):
        if self.championship_id and self.season:
            raise ValueError("a roster clue names one event or one season, not both")

    @property
    def key(self) -> str:
        return f"lan:{self.championship_id or 'any'}" + (f":{self.season}" if self.season else "")

    @property
    def label(self) -> str:
        if self.championship_id:
            return f"Rostered at {self.name}"
        return f"Rostered at a {self.season} LAN" if self.season else "Rostered at an international LAN"

    @property
    def definition(self) -> str:
        if self.championship_id:
            what = self.name
        elif self.season:
            what = f"an OWCS international event held in {self.season}"
        else:
            what = "an OWCS international event (World Finals, Midseason Championship, Champions Clash, EWC 2024)"
        return (f"On a team's roster at {what}, per Liquipedia's line-ups. Rostered, not necessarily played. "
                "Dreamhack Dallas 2024 is not counted: its line-ups are incomplete.")

    cannot_verify = "They were at Dreamhack Dallas 2024, whose line-ups we hold incompletely, so we can't count it."

    def params(self) -> dict:
        return {"type": "lan", "championship_id": self.championship_id, "season": self.season}

    def outcome(self, f: Facts) -> Outcome:
        events = {cid: c for cid, c in f.full.championships.items() if c.region == "international" and c.tier == "main"}
        dallas = {cid for cid, c in events.items() if c.name == DALLAS}
        if self.championship_id is not None and (self.championship_id not in events or self.championship_id in dallas):
            raise ValueError(f"{self.championship_id} is not an international event a roster clue can use")
        if self.championship_id:
            wanted = {self.championship_id}
        else:
            wanted = {cid for cid, c in events.items() if cid not in dallas and self.season in (None, c.season)}
        at: dict[str, list[Appearance]] = defaultdict(list)
        for a in f.full.appearances:
            if a.championship_id in wanted:
                at[a.player_id].append(a)
        answers = {}
        for player, rows in at.items():
            first = sorted(rows, key=lambda a: a.played_at)[0]
            n = len({a.championship_id for a in rows})
            more = f", and {n - 1} more" if n > 1 else ""
            answers[player] = f"On {f.org(first.org_key)}'s roster at {f.competition(first.championship_id).removeprefix('OWCS ')}{more}"
        # Dallas was a 2024 event: only a clue that could have counted it leaves its players unjudged
        counts_dallas = not self.championship_id and self.season in (None, 2024)
        at_dallas = {a.player_id for a in f.full.appearances if a.championship_id in dallas} if counts_dallas else set()
        return Outcome(answers, frozenset(at_dallas - set(answers)))


# ---- experience and stats ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ExperienceClue:
    n: int
    family = "experience"
    anchor = None

    @property
    def key(self) -> str:
        return f"maps:{self.n}"

    @property
    def label(self) -> str:
        return f"{self.n}+ OWCS maps"

    @property
    def definition(self) -> str:
        return f"{self.n} or more maps played in OWCS NA/EMEA main series, 2024-2026 (FACEIT map stats)."

    @property
    def cannot_verify(self) -> str:
        return (f"They are under {self.n} maps on record, but played series we have no map data for, "
                "which could take them past it.")

    def params(self) -> dict:
        return {"type": "experience", "n": self.n}

    def outcome(self, f: Facts) -> Outcome:
        n = Counter(m.player_id for m in f.maps)
        answers = {p: f"{c} OWCS maps" for p, c in n.items() if c >= self.n}
        maybe = {p for p in f.lineups_by_player
                 if p not in answers and n[p] + MAX_MAPS_A_SERIES * f.unrecorded_series(p) >= self.n}
        return Outcome(answers, frozenset(maybe))


STAT_WORDS = {"eliminations": "elims", "damage_dealt": "damage", "deaths": "deaths"}


@dataclass(frozen=True)
class StatClue:
    stat: str                               # eliminations | damage_dealt | deaths
    season: int
    family = "stats"
    anchor = None

    def __post_init__(self):
        if self.stat not in STAT_WORDS:
            raise ValueError(f"unknown stat {self.stat!r}; one of {sorted(STAT_WORDS)}")

    @property
    def lowest(self) -> bool:
        return self.stat == "deaths"         # fewer deaths is better: the top quarter is the lowest rates

    @property
    def key(self) -> str:
        return f"stat:{self.stat}:{self.season}"

    @property
    def label(self) -> str:
        what = "fewest deaths" if self.lowest else STAT_WORDS[self.stat]
        return f"Top 25% {what}/10, {self.season} NA/EMEA"

    @property
    def definition(self) -> str:
        which = "lowest" if self.lowest else "highest"
        return (f"In the {which} 25% for {STATS[self.stat].lower()} per 10 minutes among players of the same role, "
                f"{self.season} season, OWCS NA/EMEA main series. Needs {STAT_MIN_MAPS}+ maps in that role that "
                "season. The rate is total over total time played.")

    @property
    def cannot_verify(self) -> str:
        return (f"They have under {STAT_MIN_MAPS} maps in a role on record for {self.season}, and played series "
                "we have no map data for, so they can't be ranked.")

    def params(self) -> dict:
        return {"type": "stat", "stat": self.stat, "season": self.season}

    def ranked(self, f: Facts, role: str) -> list[tuple[str, float, int]]:
        """(player, rate, maps), best first, for everyone with enough maps in the role that season."""
        try:
            rates = per10_rates(f.scoped, self.stat, self.season, role, STAT_MIN_MAPS)
        except ValueError:
            return []       # nobody played this role with Time Played that season; outcome() refuses if no role has any
        return sorted(((p, rate, maps) for p, (rate, maps) in rates.items()),
                      key=lambda x: (x[1] if self.lowest else -x[1], x[0]))

    def outcome(self, f: Facts) -> Outcome:
        answers: dict[str, str] = {}
        eligible: set[str] = set()
        any_ranked = False
        for role in ROLES:
            ranked = self.ranked(f, role)
            eligible |= {p for p, _, _ in ranked}
            if not ranked:
                continue
            any_ranked = True
            take = math.ceil(len(ranked) * STAT_TOP_SHARE)
            cutoff = ranked[take - 1][1]
            for rank, (player, rate, _maps) in enumerate(ranked, start=1):
                if (rate <= cutoff) if self.lowest else (rate >= cutoff):      # a tie at the cutoff is in
                    line = (f"{rate:.1f} {STAT_WORDS[self.stat]}/10 as {ROLE_LABEL[role]} in {self.season}, "
                            f"#{rank} of {len(ranked)}")
                    answers.setdefault(player, line)
        if not any_ranked:
            # 2024 has no Time Played at all: a per-10 clue for it is refused, never answered with nobody
            raise ValueError(f"no player has {STAT_MIN_MAPS}+ maps with Time Played in a role in {self.season}: "
                             "a per-10 clue cannot be stated for it")
        in_season = lambda a: a.season == self.season  # noqa: E731
        maybe = {p for p in f.lineups_by_player
                 if p not in eligible and any(in_season(a) for a in f.lineups_by_player[p])
                 and f.unrecorded_series(p, in_season) > 0}
        return Outcome(answers, frozenset(maybe - set(answers)))


Clue = Union[RoleClue, SeasonClue, AllSeasonsClue, RegionClue, BothRegionsClue, TeammateClue, OrgClue, OrgCountClue,
             StageWinClue, StageFinalClue, AwardClue, LanClue, ExperienceClue, StatClue]


# ---- a cell -----------------------------------------------------------------------------------------------------

def _role_in_scope(f: Facts, role: RoleClue, scope: Union[SeasonClue, RegionClue]) -> Outcome:
    """A role beside a season or a region: 10+ maps in that role in that season or region, as in the beta."""
    n = Counter(m.player_id for m in f.maps if m.role == role.role and scope.on(m))
    what = scope.season if isinstance(scope, SeasonClue) else REGION_LABEL[scope.region]
    answers = {p: f"{c} {ROLE_LABEL[role.role]} maps in {what}" for p, c in n.items() if c >= MIN_ROLE_MAPS}
    # seen in that season or region (for a season, at an international event too) with no role on record there
    main = {cid for cid, c in f.full.championships.items() if c.tier == "main"}
    seen = {a.player_id for a in f.full.appearances if a.championship_id in main and scope.on(a)}
    with_role = {m.player_id for m in f.maps if m.role and scope.on(m)}
    return Outcome(answers, frozenset(seen - with_role))


@dataclass(frozen=True)
class CellOutcome:
    answers: dict[str, str]
    unverifiable: dict[str, str]            # player id -> "row" | "col": whose data is missing


def cell(f: Facts, row: Clue, col: Clue, outcomes: Optional[dict[str, Outcome]] = None) -> CellOutcome:
    """The players who fit both clues, and the ones the cell cannot judge.

    A player is unverifiable for the cell when neither clue rules them out and at least one cannot judge them. A
    player one clue plainly fails is wrong, however little is known about the other.
    """
    pair = {type(row), type(col)}
    if RoleClue in pair and pair & {SeasonClue, RegionClue}:
        role, scope = (row, col) if isinstance(row, RoleClue) else (col, row)
        together = _role_in_scope(f, role, scope)
        side = "row" if isinstance(row, RoleClue) else "col"
        return CellOutcome(dict(together.answers), {p: side for p in together.unverifiable})

    def of(clue: Clue) -> Outcome:
        if outcomes is not None:
            if clue.key not in outcomes:
                outcomes[clue.key] = clue.outcome(f)
            return outcomes[clue.key]
        return clue.outcome(f)

    a, b = of(row), of(col)
    answers = {p: f"{a.answers[p]}. {b.answers[p]}" for p in a.answers.keys() & b.answers.keys()}
    possible_a = a.answers.keys() | a.unverifiable
    possible_b = b.answers.keys() | b.unverifiable
    unverifiable = {}
    for p in (possible_a & possible_b) - answers.keys():
        unverifiable[p] = "row" if p in a.unverifiable else "col"
    return CellOutcome(answers, unverifiable)


def from_params(f: Facts, params: dict) -> Clue:
    """Rebuild a clue from the typed params stored with a puzzle."""
    kind = params["type"]
    if kind == "role":
        return RoleClue(params["role"])
    if kind == "season":
        return SeasonClue(params["season"])
    if kind == "all_seasons":
        return AllSeasonsClue()
    if kind == "region":
        return RegionClue(params["region"])
    if kind == "both_regions":
        return BothRegionsClue()
    if kind == "teammate":
        return TeammateClue(params["player_id"], f.name(params["player_id"]))
    if kind == "org":
        return OrgClue(params["org_key"], f.org(params["org_key"]))
    if kind == "org_count":
        return OrgCountClue(params["n"])
    if kind == "stage_win":
        return StageWinClue(params.get("region"), params.get("season"))
    if kind == "stage_final":
        return StageFinalClue(params.get("region"), params.get("season"))
    if kind == "award":
        return AwardClue()
    if kind == "lan":
        cid = params.get("championship_id")
        return LanClue(cid, f.competition(cid).removeprefix("OWCS ") if cid else "", params.get("season"))
    if kind == "experience":
        return ExperienceClue(params["n"])
    if kind == "stat":
        return StatClue(params["stat"], params["season"])
    raise ValueError(f"unknown clue type {kind!r}")
