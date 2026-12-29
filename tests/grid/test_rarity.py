"""Player rarity: the notability score, the tiers, a board's rarity, the percentages, and the finished-game route.

The warehouse is hand-built and small; every expected number is worked out in the comment beside it, never read back
from the code under test. No database, no network.
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "grid"))

import build_experience as be  # noqa: E402
import build_rarity as br  # noqa: E402
from data import Appearance, Championship, MapRow, Placement, Warehouse  # noqa: E402

from owcsmuse.grid.rarity import (  # noqa: E402
    TIERS, board_rarity, check_cutoffs, cutoffs_from_shares, percent_beaten, rarity_points, tier_for,
)

CONFIG = json.loads(br.CONFIG_PATH.read_text(encoding="utf-8"))
CUTOFFS = {"Common": 85, "Uncommon": 70, "Rare": 50, "Epic": 30}
START = datetime(2025, 3, 1, tzinfo=timezone.utc)


# ---- the score ------------------------------------------------------------------------------------------------------

def config(**changes) -> dict:
    """Round numbers, so a score can be worked out by hand."""
    return {
        "rated_regions": ["na", "emea"],
        "weights": {"team": 30, "results": 20, "playing_time": 20, "career": 20, "experience": 10},
        "team_values": {"notable": 1.0, "main": 0.5, "open": 0.0},
        "full_marks": {"team_series": 10, "result_points": 16, "series": 100, "maps": 400, "stages": 16, "seasons": 4,
                       "experience_points": 16},
        "result_points": {"lan_title": 8, "lan_top4": 4, "lan": 2, "stage_title": 3, "stage_final": 2, "playoffs": 1},
        "experience_points": {"league": 2, "contenders": 1},
        "tier_percentiles": {"Common": 20, "Uncommon": 25, "Rare": 25, "Epic": 20, "Legendary": 10},
        "tier_spot_weight": 0.5, "tier_overrides": {},
        "partner_teams": [{"org_key": "partner", "name": "Partner"}], "big_orgs": [{"org_key": "big", "name": "Big"}],
        "academy_teams": [{"org_key": "academy", "name": "Academy"}], **changes,
    }


def test_every_part_adds_its_weight():
    record = br.Record(Counter(notable=10), series=25, maps=100, stages=4, seasons=2, results=Counter(lan_top4=1),
                       experience=Counter(league=1, contenders=2))
    parts = br.score_parts(record, config())
    assert parts["team"] == 30                              # 10 of 10 series for a notable team
    assert parts["results"] == pytest.approx(10)            # sqrt(4 / 16) = 1/2 of 20
    assert parts["playing_time"] == pytest.approx(10)       # sqrt(25/100) and sqrt(100/400) are both 1/2: half of 20
    assert parts["career"] == pytest.approx(10)             # sqrt(4/16) = 1/2 and 2/4 = 1/2: half of 20
    assert parts["experience"] == pytest.approx(5)          # 2 + 1 + 1 = 4 points, sqrt(4 / 16) = 1/2 of 10
    assert br.notability(record, config()) == 65.0


def test_the_score_runs_from_0_to_100_and_never_past():
    assert br.notability(br.Record(), config()) == 0
    huge = br.Record(Counter(notable=999), series=999, maps=9999, stages=99, seasons=9, results=Counter(lan_title=99),
                     experience=Counter(league=9))
    assert br.notability(huge, config()) == 100


def test_a_few_series_for_a_notable_team_earn_a_share_of_its_credit():
    def team(**series) -> float:
        return br.score_parts(br.Record(Counter(series)), config())["team"]
    assert team(notable=1) == pytest.approx(3)              # 1/10 of 30
    assert team(main=10) == pytest.approx(15)               # a main-series team is worth half
    assert team(notable=2, main=8) == pytest.approx(15)     # the ten series count as main-series ones; 2/10 is only 6
    assert team(notable=8, main=2) == pytest.approx(24)
    assert team(open=50) == 0


def test_a_config_that_would_score_quietly_wrong_is_refused():
    br.check_config(config())
    br.check_config(CONFIG)                                 # the shipped one
    for broken in (
        config(weights={"team": 30, "results": 20, "playing_time": 20, "career": 20, "experience": 20}),
        config(weights={"team": 30, "results": 30, "playing_time": 20, "career": 20}),
        config(result_points={"lan_title": 5}),
        config(team_values={"partner": 1}),
        config(full_marks={"series": 0}),
        config(tier_percentiles={"Common": 20, "Uncommon": 25, "Rare": 25, "Epic": 20, "Legendary": 20}),
        config(tier_percentiles={"Common": 20, "Uncommon": 25, "Rare": 25, "Epic": 30}),
        config(experience_points={"league": 2}), config(tier_spot_weight=1.5), config(tier_spot_weight=-0.1),
        config(tier_overrides={"p1": {"name": "P1", "tier": "Mythic"}}),
    ):
        with pytest.raises(ValueError):
            br.check_config(broken)


# ---- what a score is worked out from ----------------------------------------------------------------------------------

NAMES = {"reg": "OWCS 2025 NA Stage 1 Regular Season", "po": "OWCS 2025 NA Stage 1 Playoffs",
         "grp24": "OWCS 2024 NA Stage 1 Group A", "lan": "OWCS 2025 Midseason Championship", "lan2": "OWCS 2026 Champions Clash"}


def warehouse(rows: list[tuple], map_rows: list[MapRow] = (), placements: list[Placement] = ()) -> Warehouse:
    """rows: (player, series, competition, org)."""
    champs = {cid: Championship(cid, name, int(name.split()[1]), "international" if cid.startswith("lan") else "na", "main", True)
              for cid, name in NAMES.items()}
    apps = [Appearance(p, s, START, champs[cid].season, champs[cid].region, cid, org, "faceit") for p, s, cid, org in rows]
    return Warehouse(apps, list(map_rows), [], list(placements), champs, {}, {})


def series(sid: str, cid: str, key1: str, key2: str, winner: int = 1, maps: int = 3, stats: bool = False,
           match2id: str | None = None, day: int = 0) -> dict:
    return {"series_id": sid, "championship_id": cid, "played_at": START + timedelta(days=day), "has_player_stats": stats,
            "winner_side": winner, "maps": maps, "key1": key1, "key2": key2, "match2id": match2id}


def stage(agree: bool = True) -> dict:
    return {"agree": agree, "playoff_championships": ["po"], "winner": {"org_key": "partner"}, "runner_up": {"org_key": "rival"}}


def test_a_player_known_only_from_international_events_is_not_rated():
    wh = warehouse([("korean", "s1", "lan", "partner"), ("both", "s1", "lan", "partner"), ("both", "s2", "reg", "rival"),
                    ("local", "s2", "reg", "rival")])
    assert set(br.player_records(wh, [], [], config())) == {"both", "local"}


def test_maps_are_the_recorded_ones_and_the_whole_series_where_there_are_none():
    rows = [MapRow("p", "s1", n, START, 2025, "na", "reg", "partner", "Tank", 1, 1, 0.0, 0.0, 0.0, 1.0) for n in (1, 2)]
    wh = warehouse([("p", "s1", "reg", "partner"), ("p", "s2", "reg", "partner")], rows)
    record = br.player_records(wh, [series("s1", "reg", "partner", "x", stats=True, maps=5),
                                    series("s2", "reg", "partner", "x", stats=False, maps=4)], [], config())["p"]
    assert (record.series, record.maps) == (2, 6)           # 2 recorded, then all 4 of the series without stats


def test_a_regular_season_and_its_playoffs_are_one_stage():
    wh = warehouse([("p", "s1", "reg", "partner"), ("p", "s2", "po", "partner"), ("p", "s3", "lan", "partner"),
                    ("p", "s4", "grp24", "partner")])
    record = br.player_records(wh, [], [], config())["p"]
    assert (record.stages, record.seasons) == (3, 2)        # 2025 Stage 1, the LAN, 2024 Stage 1


def test_teams_are_notable_main_series_or_open():
    wh = warehouse([("p", "s1", "reg", "partner"), ("p", "s2", "reg", "big"), ("p", "s3", "reg", "league"),
                    ("p", "s4", "grp24", "groups-only"), ("p", "s5", "reg", "academy")])
    assert br.player_records(wh, [], [], config())["p"].team_series == {"notable": 2, "main": 1, "open": 2}


def test_an_event_counts_once_for_its_best_result():
    wh = warehouse([("won", "s1", "po", "partner"), ("won", "s2", "po", "partner"), ("lost", "s1", "po", "rival"),
                    ("there", "s3", "po", "other"), ("reg", "s4", "reg", "other")])
    found = br.player_records(wh, [], [stage()], config())
    assert {p: dict(r.results) for p, r in found.items()} == {
        "won": {"stage_title": 1}, "lost": {"stage_final": 1}, "there": {"playoffs": 1}, "reg": {}}
    # a stage whose records disagree gives no title, only the appearance
    assert br.player_records(wh, [], [stage(agree=False)], config())["won"].results == {"playoffs": 1}


def test_international_places_come_from_prize_pools_or_a_proven_final():
    wh = warehouse([], placements=[Placement("partner", "lan", 2025, 3, 4)])
    played = [series("a", "lan2", "x", "y", match2id="E_R04-M001", day=1), series("b", "lan2", "x", "z", 2, match2id="E_R05-M001", day=2)]
    assert br.international_places(wh, played) == {("lan", "partner"): 3, ("lan2", "z"): 1, ("lan2", "x"): 2}
    # the last series played is not the bracket's last round, or has no number: nobody is given a title
    assert br.international_places(wh, [played[0] | {"played_at": START + timedelta(days=9)}, played[1]]) == {("lan", "partner"): 3}
    assert br.international_places(wh, [series("c", "lan2", "x", "y")]) == {("lan", "partner"): 3}


def test_the_table_is_best_known_first_with_the_tier_and_points_of_the_score():
    # ten players scoring 3, 6, ... 30 (1 to 10 series for a notable team) fit one cell each; two more fit none
    records = {f"p{n}": br.Record(Counter(notable=n)) for n in range(1, 11)}
    records |= {"star": br.Record(Counter(notable=10), 100, 400, 16, 4, Counter(lan_title=2), Counter(league=8)), "nobody": br.Record()}
    cutoffs, rows = br.rarity_table(records, {"nobody": "Anon"}, {f"p{n}": 1 for n in range(1, 11)}, config())
    # running totals are 10, 20, ... 100%: 20, 70 and 90 are met exactly; 45 is as near 40 as 50, and the first is taken
    assert cutoffs == {"Common": 27.0, "Uncommon": 21.0, "Rare": 12.0, "Epic": 6.0}
    assert [(r["id"], r["name"], r["score"], r["tier"], r["points"]) for r in (rows[0], rows[-1])] == [
        ("star", "star", 100.0, "Common", 0), ("nobody", "Anon", 0.0, "Legendary", 100)]
    assert Counter(r["tier"] for r in rows) == {"Common": 3, "Uncommon": 2, "Rare": 3, "Epic": 2, "Legendary": 2}


def test_players_who_fit_no_cell_never_move_the_cutoffs():
    spots = {f"p{n}": 1 for n in range(1, 11)}
    records = {p: br.Record(Counter(notable=int(p[1:]))) for p in spots}
    crowd = {f"open{n}": br.Record() for n in range(500)}
    assert br.rarity_table(records, {}, spots, config())[0] == br.rarity_table(records | crowd, {}, spots, config())[0]


def test_a_player_holds_a_spot_for_every_cell_they_fit():
    puzzles = [{"cells": [{"answers": {"a": {}, "b": {}}}, {"answers": {"b": {}}}]}, {"cells": [{"answers": {"c": {}}}]}]
    assert br.answer_spots(puzzles) == {"a": 1, "b": 2, "c": 1}


def test_answer_players_count_half_each_by_head_and_by_cell():
    spots = {"a": 6, "b": 1, "c": 1}
    assert br.tier_weights(spots, 1) == {"a": 0.75, "b": 0.125, "c": 0.125}                       # cells only
    assert br.tier_weights(spots, 0) == pytest.approx({"a": 1 / 3, "b": 1 / 3, "c": 1 / 3})       # players only
    assert br.tier_weights(spots, 0.5) == pytest.approx({"a": 13 / 24, "b": 11 / 48, "c": 11 / 48})


def test_an_override_changes_the_tier_and_nothing_else():
    spots = {f"p{n}": 1 for n in range(1, 11)}
    records = {p: br.Record(Counter(notable=int(p[1:]))) for p in spots}
    by_hand = config(tier_overrides={"p1": {"name": "p1", "tier": "Epic"}})
    (cutoffs, plain), (same, changed) = br.rarity_table(records, {}, spots, config()), br.rarity_table(records, {}, spots, by_hand)
    assert cutoffs == same
    assert [(a["id"], b["tier"], b["scored_tier"]) for a, b in zip(plain, changed, strict=True) if a != b] == [("p1", "Epic", "Legendary")]
    assert {k: v for k, v in changed[-1].items() if k not in ("tier", "scored_tier")} == {k: v for k, v in plain[-1].items() if k != "tier"}


@pytest.mark.parametrize("overrides", [{"gone": {"name": "p1", "tier": "Epic"}}, {"p1": {"name": "someone else", "tier": "Epic"}}])
def test_an_override_for_the_wrong_player_is_refused(overrides):
    spots = {f"p{n}": 1 for n in range(1, 11)}
    records = {p: br.Record(Counter(notable=int(p[1:]))) for p in spots}
    with pytest.raises(ValueError):
        br.rarity_table(records, {}, spots, config(tier_overrides=overrides))


# ---- experience before OWCS -----------------------------------------------------------------------------------------------

def placing(page: str, team: str, players: dict | list, series: str = "Overwatch Contenders", kind: str = "", tier: str = "2") -> dict:
    return {"pagename": page, "series": series, "opponentname": team, "opponentplayers": players, "liquipediatiertype": kind,
            "liquipediatier": tier}


def test_a_year_on_a_roster_counts_for_players_only():
    league = {"series": "Overwatch League", "tier": "1"}
    rows = [
        placing("Overwatch_League/2023", "Shock", {"p1": "Some One", "p1dn": "SomeOne", "c1": "Coach"}, **league),
        placing("Overwatch_League/2023/Pro-Am", "Shock", {"p1": "Sub"}, **league),
        placing("Overwatch_League/2023/Pro-Am", "Guests", {"p1": "Guest"}, **league),            # not a League team
        placing("Overwatch_League/2022/All-Star", "Shock", {"p1": "Sub"}, "Overwatch League", "Showmatch", "-1"),
        placing("Overwatch_Contenders/2021/Season_1/Europe", "A", {"p1": "Sub"}),
        placing("Overwatch_Contenders/2021/Season_2/Europe", "A", {"p1": "Sub"}),
        placing("Overwatch_Contenders/2020/Season_1/Europe/Open_Qualifier", "B", {"p1": "Sub"}, kind="Qualifier"),
        placing("Overwatch_Contenders/2020/Season_1/Europe", "C", []),
    ]
    assert be.experience(rows) == {"Some_One": {"league": [2023], "contenders": []}, "Sub": {"league": [2023], "contenders": [2021]}}


def test_a_year_in_both_competitions_counts_once_as_the_better_one():
    pages = {"Page": {"league": [2022, 2023], "contenders": [2021, 2022]}, "Other": {"league": [], "contenders": [2020, 2021]}}
    value = {"league": 2, "contenders": 1}
    assert br.experience_years("id", {"id": ["Page"]}, pages, value) == {"league": 2, "contenders": 1}
    assert br.experience_years("id", {"id": ["Page", "Other"]}, pages, value) == {"league": 2, "contenders": 2}
    assert br.experience_years("lp:player:Page", {}, pages, value) == {"league": 2, "contenders": 1}
    assert br.experience_years("unlinked", {}, pages, value) == {}


# ---- tiers, points, percentages -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("score, tier", [
    (100, "Common"), (85, "Common"), (84.9, "Uncommon"), (70, "Uncommon"), (69.9, "Rare"), (50, "Rare"), (49.9, "Epic"),
    (30, "Epic"), (29.9, "Legendary"), (0, "Legendary")])
def test_a_score_on_a_cutoff_belongs_to_that_tier(score, tier):
    assert tier_for(score, CUTOFFS) == tier


@pytest.mark.parametrize("cutoffs", [
    {"Common": 85, "Uncommon": 70, "Rare": 50}, {**CUTOFFS, "Mythic": 5}, {**CUTOFFS, "Rare": 70}, {**CUTOFFS, "Epic": 0},
    {**CUTOFFS, "Common": 101}])
def test_cutoffs_must_name_each_tier_and_fall(cutoffs):
    with pytest.raises(ValueError):
        check_cutoffs(cutoffs)


SHARES = {"Common": 20, "Uncommon": 25, "Rare": 25, "Epic": 20, "Legendary": 10}


def each(scores, weight=1):
    return [(s, weight) for s in scores]


def test_shares_divide_equal_weights_like_players():
    cutoffs = cutoffs_from_shares(each(range(1, 101)), SHARES)
    assert cutoffs == {"Common": 81, "Uncommon": 56, "Rare": 31, "Epic": 11}
    assert Counter(tier_for(s, cutoffs) for s in range(1, 101)) == SHARES


def test_a_player_who_fits_many_cells_fills_more_of_a_tier():
    # 100 spots: one player holds all of Common's 20, and forty hold two each of the other 80
    weighted = [(99, 20), *each(range(1, 41), 2)]
    cutoffs = cutoffs_from_shares(weighted, SHARES)
    held = Counter()
    for score, weight in weighted:
        held[tier_for(score, cutoffs)] += weight
    assert cutoffs["Common"] == 99
    assert held == {"Common": 20, "Uncommon": 24, "Rare": 26, "Epic": 20, "Legendary": 10}     # 45 is between 44 and 46


def test_players_tied_on_a_score_are_never_split_and_the_nearest_end_wins():
    # running totals: 10, 40, 50, 60, ... Common's 20 is nearer 10 than 40, so the three tied on 80 fall to Uncommon
    cutoffs = cutoffs_from_shares(each([90, 80, 80, 80, 60, 50, 40, 30, 20, 10]), SHARES)
    assert cutoffs["Common"] == 90 and tier_for(80, cutoffs) == "Uncommon"


@pytest.mark.parametrize("weighted, shares", [
    (each(range(1, 101)), {**SHARES, "Legendary": 11}), (each(range(1, 101)), {t: 25 for t in TIERS[:-1]}),
    (each(range(1, 101)), {**SHARES, "Epic": 0, "Legendary": 30}), ([], SHARES), (each([50] * 100), SHARES),
    (each(range(1, 101), 0), SHARES), ([(50, -1), (40, 5)], SHARES)])
def test_shares_that_cannot_divide_the_weights_are_refused(weighted, shares):
    with pytest.raises(ValueError):
        cutoffs_from_shares(weighted, shares)


def test_points_are_what_is_left_of_100():
    assert [rarity_points(s) for s in (100, 98.9, 50.5, 7.1, 0)] == [0, 1, 49, 93, 100]


def test_a_board_is_the_sum_of_its_answers_and_an_unrated_one_adds_nothing():
    assert board_rarity([]) == 0
    assert board_rarity([1, 49, None, 93]) == 143


@pytest.mark.parametrize("below, others, percent", [
    (0, 0, None), (0, 5, 0), (5, 5, 100), (82, 100, 82), (2, 3, 66), (999, 1000, 99)])
def test_a_percentage_rounds_down_and_needs_someone_to_compare_with(below, others, percent):
    assert percent_beaten(below, others) == percent


def test_a_percentage_of_impossible_counts_is_an_error():
    for below, others in ((-1, 5), (6, 5)):
        with pytest.raises(ValueError):
            percent_beaten(below, others)


# ---- the shipped files ----------------------------------------------------------------------------------------------------

def test_the_shipped_scores_match_the_shipped_config():
    """An edited config, or new puzzles, that nobody rebuilt from would leave the site on the old tiers without a word."""
    doc = json.loads(br.OUT_PATH.read_text(encoding="utf-8"))
    spots = br.answer_spots(json.loads(br.PUZZLES_PATH.read_text(encoding="utf-8"))["puzzles"])
    weights = br.tier_weights(spots, CONFIG["tier_spot_weight"])
    cutoffs = cutoffs_from_shares([(p["score"], weights.get(p["id"], 0)) for p in doc["players"]], CONFIG["tier_percentiles"])
    assert doc["tier_cutoffs"] == cutoffs, "run python scripts/grid/build_rarity.py"
    held = Counter()
    for p in doc["players"]:
        held[tier_for(p["score"], cutoffs)] += weights.get(p["id"], 0)
    for tier, share in CONFIG["tier_percentiles"].items():
        assert abs(100 * held[tier] - share) < 2, f"{tier} is far from its share"
    overrides = CONFIG["tier_overrides"]
    assert {p["id"]: (p["name"], p["tier"]) for p in doc["players"] if "scored_tier" in p} == {
        i: (o["name"], o["tier"]) for i, o in overrides.items()}
    for p in doc["players"]:
        assert p.get("scored_tier", p["tier"]) == tier_for(p["score"], cutoffs) and p["points"] == rarity_points(p["score"])
        assert all(0 <= p["parts"][part] <= CONFIG["weights"][part] for part in br.PARTS)
        assert math.isclose(sum(p["parts"].values()), p["score"], abs_tol=0.3)       # five parts, each rounded
        points = sum(CONFIG["result_points"][kind] * n for kind, n in p["results"].items())
        earned = CONFIG["weights"]["results"] * math.sqrt(min(1, points / CONFIG["full_marks"]["result_points"]))
        assert math.isclose(p["parts"]["results"], earned, abs_tol=0.06)
        years = sum(CONFIG["experience_points"][kind] * n for kind, n in p["experience"].items())
        earned = CONFIG["weights"]["experience"] * math.sqrt(min(1, years / CONFIG["full_marks"]["experience_points"]))
        assert math.isclose(p["parts"]["experience"], earned, abs_tol=0.06)
    assert {p["tier"] for p in doc["players"]} == set(TIERS)


def test_every_answer_in_the_published_puzzles_has_a_tier():
    rated = {p["id"] for p in json.loads(br.OUT_PATH.read_text(encoding="utf-8"))["players"]}
    puzzles = json.loads((REPO / "scope" / "grid_puzzles.json").read_text(encoding="utf-8"))["puzzles"]
    assert {pid for z in puzzles for c in z["cells"] for pid in c["answers"]} <= rated


# ---- the routes -------------------------------------------------------------------------------------------------------------

fastapi = pytest.importorskip("fastapi", reason="the api extra is not installed")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from owcsmuse.grid.results import Results  # noqa: E402
from owcsmuse.grid.router import build_router  # noqa: E402
from owcsmuse.grid.store import GridStore  # noqa: E402


class FakeResults:
    def __init__(self, comparison=None):
        self.seen, self.comparison = [], comparison

    def compare(self, result):
        self.seen.append(result)
        return self.comparison


def make_client(tmp_path, results=None, rarity=True):
    clue = {"key": "k", "label": "L", "cannot_verify": "No data."}
    cells = [{"row": i // 3, "col": i % 3, "answers": {f"p{i}": {"name": f"P{i}", "why": "w"}, "star": {"name": "Star", "why": "w"}}}
             for i in range(9)]
    puzzle = {"format": 2, "date": "2026-11-18", "rules": {"guesses": 9}, "rows": [clue] * 3, "cols": [clue] * 3, "cells": cells}
    (tmp_path / "puzzles.json").write_text(json.dumps({"puzzles": [
        {**puzzle, "number": 1}, {**puzzle, "number": 2, "date": "2026-11-19"}]}))
    (tmp_path / "players.json").write_text(json.dumps({"players": [{"id": i, "name": i} for i in (*(f"p{n}" for n in range(9)), "star")]}))
    if rarity:      # p2 has no rating
        (tmp_path / "rarity.json").write_text(json.dumps({"players": [
            {"id": "p0", "tier": "Legendary", "points": 90}, {"id": "p1", "tier": "Epic", "points": 60},
            {"id": "star", "tier": "Common", "points": 2}]}))
    app = FastAPI()
    store = GridStore(tmp_path / "puzzles.json", tmp_path / "players.json", tmp_path / "rarity.json")
    app.include_router(build_router(store, clock=lambda: datetime(2026, 11, 18, 12, tzinfo=timezone.utc), results=results))
    return TestClient(app)


def finish(client, filled: dict[int, str], used: int, number: int = 1, game_id: str | None = None):
    return client.post(f"/api/grid/{number}/result", json={"game_id": game_id or str(uuid4()), "guesses_used": used,
                                                           "filled": [{"cell": c, "player_id": p} for c, p in filled.items()]})


def test_a_correct_guess_carries_the_tier_and_a_wrong_one_does_not(tmp_path):
    client = make_client(tmp_path)

    def guess(cell, player):
        return client.post("/api/grid/1/guess", json={"cell": cell, "player_id": player}).json()
    assert guess(0, "p0")["rarity"] == {"tier": "Legendary", "points": 90}
    assert guess(2, "p2")["result"] == "correct" and guess(2, "p2")["rarity"] is None       # not rated
    assert "rarity" not in guess(0, "p1")                                                      # wrong: says nothing more


def test_the_game_plays_on_without_a_rarity_file(tmp_path):
    client = make_client(tmp_path, rarity=False)
    assert client.post("/api/grid/1/guess", json={"cell": 0, "player_id": "p0"}).json()["rarity"] is None
    assert finish(client, {0: "p0"}, 1).json()["board_rarity"] == 0


def test_a_finished_board_is_scored_by_the_service_and_compared(tmp_path):
    comparison = {"finished": 3, "recorded": True, "rarer_than": 50, "scored_higher_than": 0}
    results = FakeResults(comparison)
    body = finish(make_client(tmp_path, results), {0: "p0", 1: "p1", 2: "p2"}, 5).json()
    assert body == {"puzzle": 1, "score": 3, "board_rarity": 150, "comparison": comparison, "answers": [
        {"cell": 0, "rarity": {"tier": "Legendary", "points": 90}}, {"cell": 1, "rarity": {"tier": "Epic", "points": 60}},
        {"cell": 2, "rarity": None}]}
    stored, = results.seen
    assert (stored.puzzle, stored.score, stored.board_rarity, stored.guesses_used) == (1, 3, 150, 5)
    assert set(vars(stored)) == {"puzzle", "game_id", "score", "board_rarity", "guesses_used"}       # nothing about the player


@pytest.mark.parametrize("filled, used", [
    ({0: "p1"}, 1),                     # not an answer to that cell
    ({0: "nobody"}, 1),
    ({0: "star", 1: "star"}, 2),        # one player in two cells
    ({0: "p0", 1: "p1"}, 1),            # more cells than guesses
    ({0: "p0"}, 10),                    # more guesses than the puzzle gives
    ({9: "p0"}, 1),
])
def test_a_board_the_game_could_not_produce_is_refused_and_never_stored(tmp_path, filled, used):
    results = FakeResults()
    assert finish(make_client(tmp_path, results), filled, used).status_code == 422
    assert results.seen == []


def test_a_cell_given_twice_a_bad_game_id_and_an_unpublished_puzzle_are_refused(tmp_path):
    results = FakeResults()
    client = make_client(tmp_path, results)
    twice = [{"cell": 0, "player_id": "p0"}, {"cell": 0, "player_id": "star"}]
    assert client.post("/api/grid/1/result", json={"game_id": str(uuid4()), "guesses_used": 2, "filled": twice}).status_code == 422
    assert finish(client, {0: "p0"}, 1, game_id="me@example.com").status_code == 422
    assert finish(client, {0: "p0"}, 1, number=2).status_code == 404         # tomorrow's
    assert results.seen == []


def test_a_database_that_fails_costs_the_comparison_only(tmp_path):
    @contextmanager
    def broken():
        raise RuntimeError("no database")
        yield
    response = finish(make_client(tmp_path, Results(broken)), {0: "p0"}, 1)
    assert response.status_code == 200
    assert response.json()["board_rarity"] == 90 and response.json()["comparison"] is None


def test_the_shipped_store_reads_the_shipped_rarity(monkeypatch):
    monkeypatch.chdir(REPO)
    puzzles = json.loads(Path("scope/grid_puzzles.json").read_text(encoding="utf-8"))["puzzles"]
    player = next(iter(puzzles[0]["cells"][0]["answers"]))
    board = GridStore().finish(puzzles[0]["number"], {0: player}, 1, datetime.combine(date(2026, 12, 1), datetime.min.time()))
    assert board["answers"][0]["rarity"]["tier"] in TIERS and board["score"] == 1
