"""OWCS Korea, China and the Asia events (Stage 5): the records parse, a player is one player wherever they play, and a
region question reads the rows the owner's rule says (owcsmuse/regions.py).

The records are real (tests/fixtures/liquipedia_korea_china.json), and the events, team map and identity decisions are
the repository's own reviewed files.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agg_support import build_scratch_db
from liquipedia_support import write_map_file
from owcsmuse.aggregates import refresh
from owcsmuse.db import RawPayloadStore
from owcsmuse.liquipedia import events, identity, pipeline
from owcsmuse.liquipedia.matches import parse_rows, region_of
from owcsmuse.liquipedia.teams import TeamMap
from owcsmuse.names import _modes_of_maps, Canon
from owcsmuse.nlq.parser import parse_question
from owcsmuse.nlq.pipeline import _decide, ask
from owcsmuse.nlq.schema import StructuredQuery
from owcsmuse.nlq.validate import SchemaInfo
from owcsmuse.regions import counts_asia
from owcsmuse.resolve import rank_candidates

ROOT = Path(__file__).resolve().parent.parent
SCOPE = ROOT / "scope"
DB_URL = os.environ.get("OWCS_TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DB_URL, reason="OWCS_TEST_DATABASE_URL not set")
RECORDS = {r["why"]: r["record"] for r in
           json.loads((ROOT / "tests/fixtures/liquipedia_korea_china.json").read_text(encoding="utf-8"))["records"]}
P = "Overwatch_Champions_Series/"
MAG = "65d1a22d"            # the FACEIT player the owner linked Liquipedia's page "Mag" to


def _match(why):
    return parse_rows([RECORDS[why]], 1)[0]


# ------------------------------------------------------------------ parsing

@pytest.mark.parametrize("page, region", [
    ("2024/Asia/Stage_1/Korea/Group_Stage", "korea"), ("2025/Asia/Stage_3/Championship/Korea", "korea"),
    ("2025/China/Stage_1/Regular_Season", "china"), ("2024/Asia/Stage_1/Main_Event", "asia"),
    ("2024/Asia/Stage_2/Wild_Card", "asia"), ("2026/Asia/Stage_3", "asia"), ("2025/Asia/Stage_1/Japan", "japan"),
    ("2025/Asia/Stage_1/Pacific", "pacific"), ("2026/World_Finals", "international"), ("2026/NA/Stage_1", "na")])
def test_a_page_belongs_to_the_league_it_names_before_the_continent_it_sits_under(page, region):
    assert region_of(P + page) == region


def test_a_forfeit_has_a_winner_and_no_score_or_maps():
    m = _match("forfeit: no score, no maps")
    assert (m.winner, m.score1, m.score2, m.games) == (1, None, None, ())


def test_a_drawn_map_is_no_ones_win():
    m = _match("a real 3-3 draw on King's Row")
    draw = next(g for g in m.games if g.map == "King's Row")
    assert draw.winner == 0 and (m.score1, m.score2) == (3, 1) and len(m.games) == 5


def test_a_series_missing_a_map_keeps_its_score():
    m = _match("mode typed team")
    assert (m.score1, m.score2) == (3, 0) and len(m.games) == 2


def test_a_map_keeps_one_name_and_its_own_mode_whatever_the_record_typed():
    modes = {"hybrid": "Hybrid", "escort": "Escort"}
    canon = Canon(maps={"midtown": "Midtown", "watchpoint gibraltar": "Watchpoint Gibraltar"}, modes=modes,
                  mode_of_map=_modes_of_maps([("Midtown", "Hybrid", True, 4), ("Midtown", "Hybrd", False, 9),
                                              ("Watchpoint Gibraltar", "Escort", True, 3)], modes))
    assert canon.game_mode("Midtown", "Hybrd") == "Hybrid"
    assert canon.map("Gibraltar") == "Watchpoint Gibraltar" and canon.game_mode("Gibraltar", "Hybrid") == "Escort"
    assert canon.game_mode("A New Map", "escort") == "Escort"      # not known: the record's own, spelled one way


# ------------------------------------------------------------------ the reviewed files

def test_every_regional_event_is_declared_under_its_own_region():
    ev = {k: e for k, e in events.load_events(SCOPE / "liquipedia_events.json").items() if e["region"] in ("korea", "china", "asia")}
    assert len(ev) == 35 and sum(n for e in ev.values() for n in e["pages"].values()) == 687
    assert all(region_of(root) == e["region"] and list(e["pages"]) == [root] for root, e in ev.items())
    assert not any("Qualifier" in r or "Relegation" in r for r in ev)


def test_no_stage_5_page_was_linked_to_faceit_without_the_owner():
    decided = identity.PlayerDecisions(SCOPE / "player_identity_decisions.json").data
    assert all(d["entity_id"] is None for d in decided.values() if "Stage 5" in (d.get("note") or ""))


# ------------------------------------------------------------------ what a region question means

@pytest.mark.parametrize("question, region, championship, asia", [
    ("Korea stage 2 map winrate for Crazy Raccoon", "korea", "stage 2", False),
    ("Crazy Raccoon record in Korea 2025", "korea", None, True),
    ("team with the best win rate in KR", "korea", None, True),
    ("most played map in Korea", "korea", None, False),
    ("Weibo Gaming record in China", "china", None, False),
    ("Crazy Raccoon record at the Asia stage 1 main event", "asia", "stage 1 main event", False),
    ("Crazy Raccoon map win rate 2025", None, None, False),
    ("Team Falcons record at the road to world finals", None, "road to world finals", False)])
def test_the_region_a_question_names(question, region, championship, asia):
    q = parse_question(question)
    assert isinstance(q, StructuredQuery), q
    assert (q.filters.region, q.filters.championship) == (region, championship)
    assert counts_asia(q) is asia


def test_the_world_finals_are_not_koreas_road_to_them():
    info = SchemaInfo(championships={"a": "OWCS 2025 World Finals", "b": "OWCS 2025 Korea Road to World Finals"},
                      championship_season={"a": 2025, "b": 2025}, championship_region={"a": "international", "b": "korea"})
    assert [c for c, _ in info.match_championships("world finals", 2025)] == ["a"]
    assert [c for c, _ in info.match_championships("road to world finals", 2025)] == ["b"]


def _named(pid, name, kind, matches, current=None):
    return {"entity_type": "player", "entity_id": pid, "name": name, "name_kind": kind, "current_name": current or name,
            "matches": matches}


def test_the_player_who_goes_by_a_name_beats_one_who_once_did():
    kevster = _named("k", "Proper", "historical_game_name", 53, "kevster")
    chosen, _ = _decide(rank_candidates("Proper", [kevster, _named("p", "Proper", "current_nickname", 171)]))
    assert chosen.entity_id == "p"
    # two who both go by it are still a question, and so are two who both once did
    assert _decide(rank_candidates("Danny", [_named("a", "Danny", "current_nickname", 7), _named("b", "Danny", "game_name", 2)])) == (None, True)
    assert _decide(rank_candidates("Proper", [kevster, _named("j", "Proper", "historical_nickname", 9, "J")])) == (None, True)


# ------------------------------------------------------------------ end to end

@pytest.fixture(scope="module")
def warehouse(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("kc")
    conn, raw = build_scratch_db(DB_URL, "owcs_test_korea_china")
    now = datetime(2026, 12, 29, tzinfo=timezone.utc)
    with conn.cursor() as cur:
        # the FACEIT side of two linked players; Mag's own FACEIT series are not in the sample
        decided = identity.PlayerDecisions(SCOPE / "player_identity_decisions.json").data
        cur.execute("INSERT INTO players (player_id, nickname) VALUES (%s, 'Mag') ON CONFLICT DO NOTHING",
                    (decided["Mag"]["entity_id"],))
    raw_id = RawPayloadStore(raw).store(endpoint="match", params={}, http_status=200, body_text=None, fetched_at=now,
                                        payload={"result": list(RECORDS.values())}, source="liquipedia")
    with conn.cursor() as cur:
        for page in {r["pagename"] for r in RECORDS.values()}:
            cur.execute("""INSERT INTO liquipedia_coverage (endpoint, field, value, page_url, rows_seen, raw_ids)
                           VALUES ('match', 'pagename', %s, %s, 1, %s)""", (page, f"https://liquipedia.net/overwatch/{page}", [raw_id]))
    conn.commit()
    tm = TeamMap(SCOPE / "liquipedia_team_map.json")
    events.load_championships(conn, SCOPE / "liquipedia_events.json")
    identity.load_identity(conn, identity.PlayerDecisions(SCOPE / "player_identity_decisions.json"), tm)
    run = pipeline.run_reconciliation(conn, team_map_path=str(tm.path), map_path=str(write_map_file(tmp / "map.json")),
                                      decisions_path=str(tmp / "links.json"), events_path=str(SCOPE / "liquipedia_events.json"))
    pipeline.store_run(conn, run)
    # again, as after a first load in production: a Liquipedia-born team takes its name's spelling from the stored records
    identity.load_identity(conn, identity.PlayerDecisions(SCOPE / "player_identity_decisions.json"), tm)
    refresh(conn)
    conn.commit()
    yield conn
    conn.close()
    raw.close()


def _rows(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        out = cur.fetchall()
    conn.commit()
    return out


def _maps(conn, question):
    a = ask(conn, question, parser="rules")
    assert a.status == "ok", (question, a.code, a.reason)
    return a, a.rows[0]


@needs_db
def test_every_played_series_loads_under_its_region_and_the_forfeit_does_not(warehouse):
    got = {r["region"]: r["n"] for r in _rows(warehouse, """
        SELECT c.scope_region AS region, count(*) AS n FROM series s JOIN championships c USING (championship_id)
         WHERE c.scope_region IN ('korea', 'china', 'asia') GROUP BY 1""")}
    assert got == {"korea": 4, "china": 4, "asia": 3}


@needs_db
def test_faceit_series_and_player_stats_are_what_they_were(warehouse):
    r = _rows(warehouse, """SELECT count(*) AS n, count(*) FILTER (WHERE has_player_stats) AS stats FROM series
                             WHERE faceit_match_id IS NOT NULL""")[0]
    assert r["n"] == r["stats"] == 3 and not _rows(warehouse, """
        SELECT 1 FROM fact_player_maps WHERE region IN ('korea', 'china', 'asia')""")


@needs_db
def test_a_player_who_changed_region_is_one_player_with_one_history(warehouse):
    pid = _rows(warehouse, "SELECT DISTINCT entity_id FROM entity_anchors WHERE anchor_kind = 'player_page' AND anchor = 'Mag'")
    assert len(pid) == 1 and pid[0]["entity_id"].startswith(MAG)
    a, latest = _maps(warehouse, "what team is Mag on")
    assert [r["team"] for r in a.rows] == ["All Gamers Global", "HaeJeokDan"]        # China 2026, Korea 2024
    assert latest["status"] == "current"


@needs_db
def test_proper_is_proper_and_not_the_faceit_player_who_once_used_the_name(warehouse):
    got = _rows(warehouse, "SELECT entity_id FROM entity_anchors WHERE anchor_kind = 'player_page' AND anchor = 'Proper'")
    assert [r["entity_id"] for r in got] == ["lp:player:Proper"]


@needs_db
def test_a_liquipedia_only_players_series_count_as_theirs(warehouse):
    """Counting none, they lost every tie to a FACEIT player who had ever used the name."""
    got = _rows(warehouse, "SELECT DISTINCT matches, seasons FROM entity_names WHERE entity_id = 'lp:player:LIP'")
    assert len(got) == 1 and got[0]["matches"] >= 3 and 2025 in got[0]["seasons"], got


@needs_db
def test_asia_counts_for_a_team_and_not_for_a_named_stage(warehouse):
    # 2025: Korea Stage 1 playoffs 3-1, Asia Stage 1 3-0, Korea Stage 2 3-0
    _, every = _maps(warehouse, "Crazy Raccoon map win rate 2025")
    assert (every["map_wins"], every["map_losses"]) == (9, 1)
    a, korea = _maps(warehouse, "Crazy Raccoon map win rate in Korea 2025")
    assert (korea["map_wins"], korea["map_losses"]) == (9, 1) and any("Asia events" in n for n in a.notes)
    a, stage = _maps(warehouse, "Crazy Raccoon map win rate in Korea stage 1 2025")
    assert (stage["map_wins"], stage["map_losses"]) == (3, 1) and not any("Asia events" in n for n in a.notes)
    _, asia = _maps(warehouse, "Crazy Raccoon map win rate in Asia stage 1 2025")
    assert (asia["map_wins"], asia["map_losses"]) == (3, 0)


@needs_db
def test_a_japanese_team_is_never_ranked_among_koreas(warehouse):
    a = ask(warehouse, "team with the best win rate in Korea 2025", parser="rules")
    teams = {r["team"] for r in a.rows}
    assert "Crazy Raccoon" in teams and not teams & {"VARREL", "MFC", "VortexWolf"}, teams
    a = ask(warehouse, "team with the best win rate in Asia 2025", parser="rules")
    assert {"VARREL", "Crazy Raccoon"} <= {r["team"] for r in a.rows}


@needs_db
def test_the_answer_and_the_rows_behind_it_count_the_same_series(warehouse):
    for q in ("Crazy Raccoon record in Korea 2025", "Crazy Raccoon map win rate in Korea 2025",
              "Crazy Raccoon vs VortexWolf record in Korea", "VortexWolf vs Crazy Raccoon record in Korea"):
        a = ask(warehouse, q, parser="rules", with_evidence=True)
        assert a.status == "ok", (q, a.reason)
        counted = a.rows[0]["maps" if a.evidence["grain"] == "map" else "matches"]
        assert a.evidence["total_rows"] == counted, (q, a.evidence["total_rows"], a.rows[0])


@needs_db
@pytest.mark.parametrize("question, who", [
    ("most eliminations in Korea", "Korea"), ("most healing in China 2026", "China"),
    ("Crazy Raccoon eliminations", "Crazy Raccoon"), ("LIP eliminations", "LIP")])
def test_a_question_that_needs_player_stats_says_there_are_none(warehouse, question, who):
    a = ask(warehouse, question, parser="rules")
    assert (a.status, a.code) == ("cannot_answer", "results_only"), (a.code, a.reason)
    assert f"no player stats for {who}" in a.reason and not a.rows


@needs_db
def test_stored_maps_are_spelled_faceits_way(warehouse):
    got = {(r["map_name"], r["game_mode"]) for r in _rows(warehouse, "SELECT map_name, game_mode FROM liquipedia_rounds")}
    assert ("Watchpoint Gibraltar", "Escort") in got or ("Watchpoint: Gibraltar", "Escort") in got
    assert "Gibraltar" not in {m for m, _ in got}
