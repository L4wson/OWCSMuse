"""The golden answer suite: real questions, asked end to end through ask(), against a real (small) warehouse.

Each case's expected answer was derived from the raw FACEIT payloads by
tests/golden/independent.py and confirmed by a person; none was copied from what
the code printed. A failure here therefore means an answer changed, and the
message shows expected against actual so the change can be judged: a bug, or a
correct improvement (in which case update cases.json and say why).

Only cases with "status": "confirmed" are asserted. "proposed" cases are reviewed
with `python tools/golden_report.py` and do not gate CI.

    OWCS_TEST_DATABASE_URL=... pytest -m golden tests/test_golden_answers.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "golden"))
import harness  # noqa: E402

from owcsmuse.nlq.pipeline import ask  # noqa: E402

DB_URL = os.environ.get("OWCS_TEST_DATABASE_URL")
pytestmark = [pytest.mark.golden, pytest.mark.skipif(not DB_URL, reason="OWCS_TEST_DATABASE_URL not set")]

CASES = json.loads((Path(__file__).parent / "golden" / "cases.json").read_text(encoding="utf-8"))["cases"]
CONFIRMED = [c for c in CASES if c["status"] == "confirmed"]


@pytest.fixture(scope="module")
def golden_db():
    from golden_support import build_golden_db, golden_schema

    conn, raw_conn = build_golden_db(DB_URL, golden_schema())
    yield conn
    conn.close()
    raw_conn.close()


def test_the_warehouse_holds_exactly_the_golden_matches(golden_db):
    """If this fails, the fixture set moved and every expected value needs re-deriving."""
    manifest = json.loads((Path(__file__).parent / "golden" / "matches.json").read_text(encoding="utf-8"))
    with golden_db.cursor() as cur:
        cur.execute("SELECT match_id FROM matches")
        loaded = {r["match_id"] for r in cur.fetchall()}
    assert loaded == {m["match_id"] for m in manifest["matches"]}


@pytest.mark.parametrize("case", CONFIRMED, ids=[c["id"] for c in CONFIRMED])
def test_golden_answer(golden_db, case):
    def ask_fn(question):
        return ask(golden_db, question, with_evidence=True, evidence_page_size=harness.EVIDENCE_PAGE)

    outcome = harness.evaluate(case, ask_fn)
    known = case.get("known_bug")
    if known:
        # The expectation is right and the code is wrong today. The case stays visible instead of being deleted or
        # loosened, and CI stays green; the day the bug is fixed this fails, and the known_bug must be removed.
        if outcome.ok:
            pytest.fail(f"{case['id']} now agrees with its expectation: delete its known_bug ({known!r}).")
        pytest.xfail(f"known bug: {known}")
    assert outcome.ok, "\n" + harness.render(outcome)



def test_attribution_does_not_depend_on_evidence_being_asked_for(golden_db):
    """The values were presented whether or not the rows behind them were: an answer asked without evidence once
    carried no attribution at all. Every attribution case must credit the same pages with evidence off."""
    cases = [c for c in CONFIRMED if c["expect"].get("attribution_pages")]
    assert cases, "no golden case asserts attribution"
    for case in cases:
        a = ask(golden_db, case["question"], with_evidence=False)
        have = (a.attribution or {}).get("pages") or []
        assert set(case["expect"]["attribution_pages"]) <= set(have), (case["id"], have)


def test_every_suggestion_answers(golden_db):
    """A suggestion is a promise that the question works: each must answer, not refuse or ask back.

    "Twisted Minds vs SpaceStation Gaming" (the two most active teams, paired blindly) answered no_data on production
    (2026-10-09): every meeting between them was results-only or Liquipedia-only, with no map to compare.
    """
    from owcsmuse.web import suggestions

    picked = suggestions(golden_db).suggestions
    assert picked
    bad = [(s["question"], a.status, a.code) for s in picked
           for a in [ask(golden_db, s["question"], with_evidence=False)] if a.status != "ok"]
    assert bad == []


# ---- a filter the question names cuts the claim, not only the rows under it (audit findings 2, 3 and 6). The expected
# ---- numbers are counted here from the fact rows, never read off the compiler.

def _ok(conn, question):
    a = ask(conn, question, with_evidence=True, evidence_page_size=harness.EVIDENCE_PAGE)
    assert a.status == "ok", (question, a.reason)
    return a


def _one_row(conn, sql, *params):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    conn.commit()
    return row


@pytest.mark.parametrize("suffix, where, says", [
    ("", "true", ""),
    (" on control", "game_mode = 'Control'", "Control"),
    (" on ilios", "map_name = 'Ilios'", "Ilios"),
    (" in emea", "region = 'emea'", "in EMEA"),
    (" in stage 1", "championship_id IN (SELECT championship_id FROM championships WHERE name ILIKE '%%stage 1%%')", ""),
])
def test_a_season_comparison_counts_only_the_slice_it_was_asked_for(golden_db, suffix, where, says):
    a = _ok(golden_db, f"2024 Twisted Minds vs 2025 Twisted Minds{suffix}")
    org = _one_row(golden_db, "SELECT DISTINCT org_key FROM fact_team_maps WHERE display_name = 'Twisted Minds'")["org_key"]
    assert a.rows
    for row in a.rows:
        want = _one_row(golden_db, f"""SELECT count(*) FILTER (WHERE won) AS w, count(*) FILTER (WHERE NOT won AND NOT drawn) AS l
                                         FROM fact_team_maps WHERE org_key = %s AND season = %s AND {where}""", org, row["season"])
        assert (row["map_wins"], row["map_losses"]) == (want["w"], want["l"]), row["season"]
    assert sum(r["maps"] for r in a.rows) == a.evidence["total_rows"]
    if a.sentence:
        assert says in a.sentence["text"]


def test_a_players_season_comparison_is_cut_by_its_filters_too(golden_db):
    who = _one_row(golden_db, """SELECT player_id, min(season) AS a, max(season) AS b FROM fact_player_maps
                                  WHERE game_mode = 'Control' GROUP BY player_id HAVING count(DISTINCT season) > 1
                                  ORDER BY count(*) DESC, player_id LIMIT 1""")
    pid = who["player_id"]
    a = _ok(golden_db, f"{who['a']} player:{pid} vs {who['b']} player:{pid} on control")
    for row in a.rows:
        n = _one_row(golden_db, "SELECT count(*) AS n FROM fact_player_maps WHERE player_id = %s AND season = %s "
                                "AND game_mode = 'Control'", pid, row["season"])["n"]
        assert row["maps"] == n
    assert sum(r["maps"] for r in a.rows) == a.evidence["total_rows"]


def test_a_versus_record_respects_the_region_it_names(golden_db):
    here = _ok(golden_db, "Toronto Defiant vs NTMR in na")
    assert here.rows[0]["maps"] == here.evidence["total_rows"] > 0
    # every map between them is NA: "13-7 in EMEA" was their NA record under another name
    away = ask(golden_db, "Toronto Defiant vs NTMR in emea")
    assert away.status == "cannot_answer" and away.code == "no_data"
    assert "EMEA" in away.reason, "they did meet: only the region is empty, and the reason says so"


@pytest.mark.parametrize("question, where", [
    ("KSAA eliminations as tank", "role = 'Tank'"),
    ("KSAA eliminations as tank on control", "role = 'Tank' AND game_mode = 'Control'"),
])
def test_a_players_average_in_a_role_keeps_its_fraction(golden_db, question, where):
    row = _ok(golden_db, question).rows[0]
    want = _one_row(golden_db, f"""SELECT sum(eliminations) AS total, count(eliminations) AS n FROM fact_player_maps
                                    WHERE player_id = %s AND {where}""", row["player_id"])
    assert float(row["avg_per_map"]) == pytest.approx(want["total"] / want["n"], abs=0.005)


def test_a_sliced_role_leaderboard_ranks_by_the_unrounded_average(golden_db):
    a = _ok(golden_db, "tank with the highest average eliminations in emea")
    averages = [float(r["avg_per_map"]) for r in a.rows]
    assert averages == [pytest.approx(r["total"] / r["maps_with_stat"], abs=0.005) for r in a.rows]
    assert averages == sorted(averages, reverse=True)
    assert any(x != int(x) for x in averages), "whole numbers only would prove nothing"


@pytest.mark.parametrize("question, where", [
    ("most games played in 2025", "season = 2025"),
    ("tank with the most games played in 2025", "season = 2025 AND role = 'Tank'"),
])
def test_a_leaderboard_by_matches_counts_each_series_once(golden_db, question, where):
    """It ordered by a column no SELECT had, so Postgres refused it and the API answered 500."""
    a = _ok(golden_db, question)
    assert a.query["metric"] == "matches"
    for row in a.rows:
        n = _one_row(golden_db, f"SELECT count(DISTINCT match_id) AS n FROM fact_player_maps WHERE player_id = %s AND {where}",
                     row["player_id"])["n"]
        assert row["matches"] == n
    ranked = [r["matches"] for r in a.rows]
    assert ranked == sorted(ranked, reverse=True)
    assert "series played" in a.sentence["text"]


# ---- the rows under an answer are the rows it was counted from (audit finding 5)

@pytest.mark.parametrize("question, sides", [
    ("Sugarfree map record against Zeruhh", ("sugarfree", "zeruhh")),
    ("Sugarfree map record against Zeruhh in 2024", ("sugarfree", "zeruhh")),
])
def test_a_players_record_shows_the_maps_without_stats_it_counts(golden_db, question, sides):
    a = _ok(golden_db, question)
    row, shown = a.rows[0], a.evidence["rows"]
    assert (row["maps"], row["map_wins"], row["map_losses"]) == (
        len(shown), sum(r["result"] == "won" for r in shown), sum(r["result"] == "lost" for r in shown))
    assert len({(r["match_id"], r["round_number"]) for r in shown}) == len(shown)
    for r in shown:
        assert (r["score"] > r["opponent_score"]) == (r["result"] == "won"), r
        assert ("liquipedia.net" in r["match_url"]) == r["match_id"].startswith("lp:"), r
    assert any(r["eliminations"] is None for r in shown), "no map without stats would prove nothing"


def test_an_org_and_a_player_see_the_same_maps_from_each_side(golden_db):
    pair = _one_row(golden_db, """SELECT player_id, opponent_org_key AS org, count(*) AS maps FROM fact_player_map_results
                                   WHERE opponent_org_key NOT LIKE 'team:%%' AND player_id NOT LIKE 'lp:%%'
                                   GROUP BY 1, 2 HAVING bool_or(lineup_source = 'series') ORDER BY 3 DESC, 1, 2 LIMIT 1""")
    for question in (f"player:{pair['player_id']} map record against org:{pair['org']}",
                     f"org:{pair['org']} map record against player:{pair['player_id']}"):
        a = _ok(golden_db, question)
        assert a.rows[0]["maps"] == a.evidence["total_rows"] == pair["maps"], question


@pytest.mark.parametrize("question, where", [
    ("most eliminations for a partner team player", "{group}"),
    ("most healing by a partner team support", "{group} AND f.role = 'Support'"),
    ("tank with the most eliminations", "f.role = 'Tank'"),
    ("most eliminations for a Twisted Minds player", "f.display_name = 'Twisted Minds'"),
])
def test_a_ranked_players_rows_are_cut_like_the_ranking(golden_db, question, where):
    a = _ok(golden_db, question)
    group = ("EXISTS (SELECT 1 FROM team_group_members g WHERE g.group_key = 'partner' AND g.season = f.season "
             "AND g.org_key = f.org_key)")
    pid = a.evidence["expanded_for"]["id"]
    want = _one_row(golden_db, "SELECT count(*) AS n FROM fact_player_maps f WHERE f.player_id = %s AND " + where.format(group=group), pid)["n"]
    assert a.evidence["total_rows"] == want
    assert sum(r["stat_value"] for r in a.evidence["rows"]) == a.rows[0]["total"]


@pytest.mark.parametrize("question", ["partner team with the most series wins", "partner team with the most map wins"])
def test_a_ranked_partner_teams_rows_are_cut_like_the_ranking(golden_db, question):
    a = _ok(golden_db, question)
    row, wins = a.rows[0], sum(r["result"] == "won" for r in a.evidence["rows"])
    assert a.evidence["total_rows"] == (row["matches"] if a.evidence["grain"] == "series" else row["maps"])
    assert wins == (row["wins"] if a.evidence["grain"] == "series" else row["map_wins"])


def test_a_teams_stat_is_evidenced_by_the_maps_that_have_it(golden_db):
    """It listed every series the team played, results-only ones too, under a number none of those went into."""
    a = _ok(golden_db, "Twisted Minds eliminations")
    want = _one_row(golden_db, """SELECT count(DISTINCT (match_id, round_number)) AS n, sum(eliminations) AS total
                                   FROM fact_player_maps WHERE display_name = 'Twisted Minds'""")
    assert a.rows[0]["total"] == want["total"]
    assert (a.evidence["grain"], a.evidence["total_rows"]) == ("map", want["n"])


def test_a_player_asked_how_many_matches_is_told_how_many(golden_db):
    a = _ok(golden_db, "KSAA matches played")
    n = _one_row(golden_db, "SELECT count(DISTINCT match_id) AS n FROM fact_player_maps WHERE player_id = %s",
                 a.rows[0]["player_id"])["n"]
    assert a.sentence["text"].startswith(f"KSAA has played {n} series")


# ---- a question that cannot be answered as asked is refused, never answered as a different one

@pytest.mark.parametrize("question", [
    "Quartz eliminations for Twisted Minds", "how many eliminations did Quartz have for Twisted Minds",
    "Quartz map win rate on Twisted Minds", "Quartz record with Twisted Minds",
])
def test_a_player_and_a_team_in_one_question_is_not_answered_for_one_of_them(golden_db, question):
    a = ask(golden_db, question)
    assert (a.status, a.code) == ("cannot_answer", "unsupported_question"), a.sentence
    assert "quartz" in a.reason and "twisted minds" in a.reason


@pytest.mark.parametrize("question", ["Twisted Minds K/D", "which team has the best K/D"])
def test_a_teams_k_d_is_refused_not_answered_with_its_record(golden_db, question):
    a = ask(golden_db, question)
    assert (a.status, a.code) == ("cannot_answer", "unsupported_metric")


@pytest.mark.parametrize("question", ["who has the best K/D", "best K/D for a Twisted Minds player", "Quartz K/D",
                                      "most eliminations for Twisted Minds", "average damage per map for Quartz"])
def test_the_questions_beside_those_still_answer(golden_db, question):
    _ok(golden_db, question)
