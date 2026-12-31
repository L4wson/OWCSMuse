"""LAN stats end to end: saved LAN pages into the golden warehouse, whose Liquipedia records hold the same series.

The links used here are the collector's own proposals, accepted into a temporary file: they test the mechanism and decide
nothing. Decisions are in scope/lan_links.json and nowhere else.
"""

from __future__ import annotations

import os
from collections import Counter

import pytest

from owcsmuse import consistency
from owcsmuse.aggregates import refresh, stat_coverage_summary
from owcsmuse.liquipedia.identity import PlayerDecisions
from owcsmuse.nlq.pipeline import ask
from owcsmuse.lan import crosscheck, links, store
from lan_support import (CLASH26, FINAL, LIQUID_FALCONS, MIDSEASON, NA_FINAL, NA_WEEK3, STAGE3_NA, WEIBO_TM, WEIBO_VP,
                          WEIBO_VP26, WF, event, html, match)

DB_URL = os.environ.get("OWCS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="OWCS_TEST_DATABASE_URL not set")


def rows(conn, sql, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return [tuple(r.values()) for r in cur.fetchall()]


@pytest.fixture(scope="module")
def lan(tmp_path_factory):
    from golden_support import build_golden_db
    conn, raw_conn = build_golden_db(DB_URL, "owcs_lan")
    champs = store.load_events_file()
    before = dict(rows(conn, "SELECT stats_source, count(*) FROM fact_player_maps GROUP BY 1"))
    store.load(conn, event(), [match(FINAL), match(LIQUID_FALCONS)], champs[WF])
    store.load(conn, event(MIDSEASON), [match(WEIBO_VP, MIDSEASON)], champs[MIDSEASON])
    refresh(conn)
    unlinked = dict(rows(conn, "SELECT stats_source, count(*) FROM fact_player_maps GROUP BY 1"))
    decisions = links.LinkDecisions(tmp_path_factory.mktemp("lan") / "links.json")
    teams = links.propose_teams(conn, decisions)
    players = links.propose_players(conn, decisions, teams)
    links.accept_strong(decisions, teams + players)
    loaded = links.load(conn, decisions)
    refresh(conn)
    yield {"conn": conn, "before": before, "unlinked": unlinked, "teams": teams, "players": players, "decisions": decisions,
           "loaded": loaded}
    conn.close()
    raw_conn.close()


@pytest.fixture(autouse=True)
def _clean(lan):
    yield
    lan["conn"].rollback()


@pytest.fixture
def clash(lan):
    """The 2026 Champions Clash pages too: an event with no Liquipedia record in this warehouse."""
    conn = lan["conn"]
    store.load(conn, event(CLASH26), [match(WEIBO_TM, CLASH26), match(WEIBO_VP26, CLASH26)], store.load_events_file()[CLASH26])
    yield conn
    conn.rollback()
    conn.execute("DELETE FROM lan_events WHERE slug = %s", (CLASH26,))
    conn.execute("DELETE FROM lan_teams t WHERE NOT EXISTS (SELECT 1 FROM lan_matches WHERE t.team_id IN (team1_id, team2_id))")
    conn.execute("DELETE FROM lan_players p WHERE NOT EXISTS (SELECT 1 FROM lan_player_maps WHERE player_id = p.player_id)")
    conn.commit()


def test_every_row_says_where_it_is_from(lan):
    conn = lan["conn"]
    assert rows(conn, "SELECT DISTINCT event_type, source FROM lan_matches") == [("lan", "lan")]
    assert rows(conn, "SELECT DISTINCT event_type, source FROM lan_events") == [("lan", "lan")]
    assert rows(conn, "SELECT count(*) FROM lan_player_maps") == [(90,)]


def test_pages_without_a_reviewed_link_change_no_answer(lan):
    assert lan["unlinked"] == lan["before"] and set(lan["before"]) == {"faceit"}


def test_proposals_name_the_identity_already_decided_and_leave_an_undecided_page_to_a_person(lan):
    by_name = {p.name: p for p in lan["players"]}
    assert (by_name["Quartz"].target, by_name["Quartz"].strength) == ("Quartz", links.STRONG)
    assert "9adef42b-599b-41ff-9893-1942ac6a4402" in by_name["Quartz"].identity
    # decided, though this small warehouse does not hold their FACEIT player
    assert by_name["Checkmate"].strength == links.STRONG and "c6839ee0" in by_name["Checkmate"].identity
    assert by_name["Proper"].strength == links.STRONG and "lp:player:Proper" in by_name["Proper"].identity
    undecided = PlayerDecisions()
    del undecided.data["Proper"]
    held = {p.name: p for p in links.propose_players(lan["conn"], links.LinkDecisions("/nonexistent"), lan["teams"], undecided)}
    assert (held["Proper"].strength, held["Proper"].identity) == (links.REVIEW, None)
    assert {t.name: t.target for t in lan["teams"]}["Twisted Minds"] == "twisted minds"


def test_a_team_is_met_under_any_name_of_its_org(lan):
    """Liquipedia calls one org All Gamers at one event and All Gamers Global at the next; the pages have one team."""
    conn = lan["conn"]
    teams = {i: d["liquipedia_name"] for i, d in lan["decisions"].teams.items()}
    before = links.pair_matches(conn, teams)
    with conn.transaction(force_rollback=True):
        conn.execute("""INSERT INTO entity_anchors (anchor_kind, anchor, entity_type, entity_id, region, source, basis)
                        SELECT anchor_kind, 'twisted minds global', entity_type, entity_id, region, source, basis FROM entity_anchors
                         WHERE anchor_kind = 'team_name' AND anchor = 'twisted minds' LIMIT 1""")
        renamed = {i: "twisted minds global" if n == "twisted minds" else n for i, n in teams.items()}
        assert renamed != teams and links.pair_matches(conn, renamed) == before
    assert links.pair_matches(conn, {i: "nobody" if n == "twisted minds" else n for i, n in teams.items()}) != before


def test_two_records_of_one_person_are_one_player_but_not_in_the_same_match(clash, lan):
    decisions = links.LinkDecisions("/nonexistent")
    ids = {p.name: p.lan_id for p in links.propose_players(clash, decisions, lan["teams"])}
    decisions.set_player(ids["MAKA"], "MAKA", "Checkmate", "a second record")
    decisions.set_player(ids["Checkmate"], "Checkmate", "Checkmate", "the first")
    with clash.transaction(force_rollback=True):
        assert links.load(clash, decisions, commit=False)["player_links"] == 2
    decisions.set_player(ids["Quartz"], "Quartz", "Checkmate", "wrong")          # Quartz and MAKA met on 22 May
    with pytest.raises(ValueError, match="played in the same match"):
        links.load(clash, decisions)


def test_a_showmatch_on_an_event_page_is_left_out():
    asked = []

    class Pages:
        def page(self, path, refresh=False):
            asked.append(path.rsplit("/", 1)[-1])
            return html(path.strip("/").replace("/", "__")) if "tournaments" in path or path.endswith(WEIBO_TM) else ""
    listed = {m.slug for m in event(CLASH26).matches}
    _, matches = store.collect(Pages(), CLASH26, skip=listed - {WEIBO_TM})
    assert [m.slug for m in matches] == [WEIBO_TM] and asked == [CLASH26, WEIBO_TM]
    assert store.left_out() == {"world-finals-owcs-2026-playoffs-dtd-vs-uts"}


def test_a_page_of_no_decided_name_is_left_unmatched(lan):
    conn = lan["conn"]
    with conn.transaction(force_rollback=True):
        conn.execute("UPDATE lan_teams SET name = 'AG.AL International' WHERE name = 'Twisted Minds'")
        t = next(t for t in links.propose_teams(conn, links.LinkDecisions("/nonexistent")) if t.name.startswith("AG"))
        assert (t.strength, t.target) == (links.UNMATCHED, None)


def test_a_match_with_no_liquipedia_record_takes_no_proof_away_and_a_name_alone_is_no_proof(clash, lan):
    nobody = links.LinkDecisions("/nonexistent")
    teams = links.propose_teams(clash, nobody)
    players = links.propose_players(clash, nobody, teams)
    by_name = {p.name: p for p in players}
    before = {p.lan_id: p.target for p in lan["players"] if p.strength == links.STRONG}
    assert {p.lan_id: p.target for p in players if p.strength == links.STRONG} == before
    assert "2 more" not in by_name["Checkmate"].evidence and "1 more with no Liquipedia record here" in by_name["Quartz"].evidence
    # MAKA is on no page but the 2026 ones: the decided page of that name is offered to a person, not accepted
    assert (by_name["MAKA"].target, by_name["MAKA"].strength) == ("MAKA", links.REVIEW)
    assert "only the name agrees" in by_name["MAKA"].evidence


def test_a_page_already_somebodys_is_not_offered_to_a_namesake(clash, lan):
    with clash.transaction(force_rollback=True):
        clash.execute("UPDATE lan_players SET alias = 'Checkmate' WHERE alias = 'MAKA'")
        nobody = links.LinkDecisions("/nonexistent")
        two = [p for p in links.propose_players(clash, nobody, links.propose_teams(clash, nobody)) if p.name == "Checkmate"]
        assert sorted((p.strength, p.target) for p in two if p.target) == [(links.STRONG, "Checkmate")]
        [other] = [p for p in two if not p.target]
        assert other.strength == links.UNMATCHED and "linked to somebody else" in other.evidence


def test_a_stat_missing_from_one_map_leaves_the_rest_of_that_line_standing(lan):
    conn = lan["conn"]
    with conn.transaction(force_rollback=True):
        conn.execute("""UPDATE lan_player_maps SET damage_mitigated = NULL WHERE round_number = 1
                         AND player_id = (SELECT player_id FROM lan_players WHERE alias = 'TVNT')""")
        conn.execute("REFRESH MATERIALIZED VIEW fact_lan_player_maps")
        [(stats, mitigated)] = rows(conn, """SELECT stats, damage_mitigated FROM fact_player_maps
                                              WHERE stats_source = 'lan' AND round_number = 1 AND stats->>'Eliminations' = '19'
                                                AND stats->>'Damage Dealt' = '7564'""")
        assert mitigated is None and "Damage Mitigated" not in stats and stats["Healing Done"] == "347"


def test_the_stats_on_the_page_are_the_stats_in_the_answer(lan):
    want = Counter()
    for slug in (FINAL, LIQUID_FALCONS):
        for r in match(slug).maps:
            for x in r.players:
                want[x.person.alias] += x.eliminations
    a = ask(lan["conn"], "who had the most eliminations at the 2025 World Finals")
    assert a.status == "ok"
    top = a.rows[0]
    assert (top["nickname"], int(top["total"])) == want.most_common(1)[0]
    assert a.attribution["source"] == "Liquipedia"                          # the results and dates are still its
    maps = {r["map_name"]: r for r in a.evidence["rows"]}
    assert all(r["match_url"].startswith("https://liquipedia.net/") for r in a.evidence["rows"])
    assert [(maps[m]["result"], maps[m]["score"], maps[m]["opponent_score"]) for m in ("Nepal", "New Junk City")] == [
        ("won", 2, 0), ("lost", 0, 3)]


def test_a_stat_lan_pages_do_not_keep_is_refused_by_name(lan):
    a = ask(lan["conn"], "who had the most final blows at the 2025 World Finals")
    assert (a.status, a.code) == ("cannot_answer", "results_only")
    assert "'Final Blows'" in a.reason and "match-page player stats are only" in a.reason
    a = ask(lan["conn"], "who had the most final blows in 2025")
    assert a.status == "ok" and any("OWCS 2025 World Finals" in n and "match-page player stats are only" in n for n in a.notes)
    assert "OWCS 2025 World Finals" not in str(a.results_only)


@pytest.mark.parametrize("who", ["Al Qadsiah", "Quartz"])
def test_someone_with_lan_stats_alone_is_refused_a_stat_they_do_not_hold(lan, who):
    """Not a blank total, and not "no player stats from any source"."""
    a = ask(lan["conn"], f"{who} final blows in 2025")
    assert (a.status, a.code) == ("cannot_answer", "results_only")
    assert "their only player stats are from LANs, which are Eliminations, Assists" in a.reason
    assert ask(lan["conn"], f"{who} eliminations in 2025").status == "ok"


def test_an_event_whose_pages_have_no_player_stats_stays_results_only(lan):
    a = ask(lan["conn"], "who had the most eliminations at the 2025 Midseason Championship")
    assert (a.status, a.code) == ("cannot_answer", "results_only")


def test_a_sentence_counts_the_maps_that_carry_the_stat(lan):
    a = ask(lan["conn"], "who had the most final blows in 2025")
    lead = a.rows[0]
    assert f"across {lead['maps_with_stat']} maps" in a.sentence["text"]


def test_coverage_counts_lan_maps_and_the_two_ways_of_reading_it_agree(lan):
    conn = lan["conn"]
    for stat, args in (("Eliminations", (2025,)), ("Final Blows", (2025,)), ("Damage Dealt", (None,))):
        sql = rows(conn, "SELECT maps_total, maps_with_stat FROM stat_coverage_summary(%s, %s, NULL, NULL, NULL, NULL, NULL, NULL)",
                   (stat, args[0]))[0]
        py = stat_coverage_summary(conn, stat, *args)
        assert (py["maps_total"], py["maps_with_stat"]) == sql


def test_the_crosscheck_lists_what_differs_and_changes_nothing(lan):
    result = crosscheck.crosscheck(lan["conn"], {i: d["liquipedia_name"] for i, d in lan["decisions"].teams.items()})
    assert result["compared"] == {"matches": 2, "maps": 9, "bans": 9}
    # Team Liquid's ban on map 4 against Team Falcons, corrected to D.Va by the owner, is one both sources now have
    assert result["mismatches"] == [] and len(result["not_on_both"]) == 1
    lan["conn"].execute("""UPDATE liquipedia_bans SET hero = 'Zarya' WHERE hero = 'D.Va' AND round_number = 4 AND side = 1
                           AND lp_objectname = '134360_cYFFZR4qio_R02-M004'""")
    result = crosscheck.crosscheck(lan["conn"], {i: d["liquipedia_name"] for i, d in lan["decisions"].teams.items()})
    lan["conn"].rollback()
    [m] = result["mismatches"]
    assert (m["kind"], m["lan"], m["liquipedia"]) == ("bans", ("D.Va", "Kiriko"), ("Zarya", "Kiriko"))
    assert "map 4" in m["where"]
    assert "D.Va / Kiriko, Liquipedia Zarya / Kiriko" in crosscheck.render(result)


def test_the_checks_hold_and_catch_a_player_linked_to_the_wrong_page(lan):
    conn = lan["conn"]
    names = ["fact_view_reconciliation", "lan_player_stats", "name_variants", "aggregate_sums", "series_integrity"]
    for r in consistency.run_checks(conn, names):
        assert r.ok, (r.name, r.discrepancies)
    conn.commit()
    with conn.transaction(force_rollback=True):
        conn.execute("DELETE FROM lan_player_links WHERE page = 'Quartz'")
        conn.execute("UPDATE lan_player_links SET page = 'Quartz' WHERE page = 'Kellex'")
        [bad] = [d for d in consistency.check_lan_player_stats(conn).discrepancies
                 if d["kind"] == "linked_player_not_on_the_line_up"]
        assert (bad["alias"], bad["page"]) == ("kellex", "Quartz")


def test_a_link_nobody_decided_is_reported(lan):
    # the repository's own file does not hold this test's links, which is what the check is for
    from owcsmuse import decisions_loaded
    decided = links.LinkDecisions(links.LINKS_PATH)
    found, _ = decisions_loaded.check(lan["conn"])
    undecided = {str(d["key"]) for d in found if d["file"] == "scope/lan_links.json" and d["kind"] == "loaded_not_decided"}
    linked = {str(["player", i]) for i in lan["decisions"].players} | {str(["team", i]) for i in lan["decisions"].teams}
    known = {str(["player", i]) for i in decided.players} | {str(["team", i]) for i in decided.teams}
    assert undecided == linked - known


def test_loading_again_changes_nothing(lan):
    conn = lan["conn"]
    count = "SELECT (SELECT count(*) FROM lan_matches), (SELECT count(*) FROM lan_player_maps), (SELECT count(*) FROM fact_lan_player_maps)"
    before = rows(conn, count)
    store.load(conn, event(), [match(FINAL), match(LIQUID_FALCONS)], store.load_events_file()[WF])
    assert links.load(conn, lan["decisions"]) == lan["loaded"]
    refresh(conn, ["fact_lan_player_maps"])
    assert rows(conn, count) == before


# ---------------------------------------------------------------- an online stage (062)

RS_NA = "cb0339f1-5174-4639-b60e-a176d50b747d"           # S10 NA OWCS Central - Regular Season (FACEIT)


def test_an_online_stage_files_each_match_under_its_own_phase(lan):
    conn = lan["conn"]
    settings = store.load_event_settings()[STAGE3_NA]
    assert settings == {"event_type": "online",
                        "phases": {"Regular season": RS_NA, "Playoffs": "lp:Overwatch_Champions_Series/2026/NA/Stage_3"}}
    ev, matches = event(STAGE3_NA), [match(NA_WEEK3, STAGE3_NA), match(NA_FINAL, STAGE3_NA)]
    store.load(conn, ev, matches, store.load_events_file()[STAGE3_NA], event_type="online", phases=settings["phases"])
    try:
        assert rows(conn, """SELECT m.slug, m.event_type, m.championship_id, e.event_type AS event_kind FROM lan_matches m
                              JOIN lan_events e USING (event_id) WHERE e.slug = %s ORDER BY m.slug""", (STAGE3_NA,)) == [
            (NA_FINAL, "online", None, "online"), (NA_WEEK3, "online", RS_NA, "online")]
        # a regular-season match is paired with Liquipedia's record under the FACEIT competition, not the playoffs' event
        conn.execute("""INSERT INTO liquipedia_matches (objectname, raw_id, match2id, bracket_id, pagename, page_url,
                                                        region, championship_id, played_at, best_of, finished, team1_name,
                                                        team2_name, score1, score2)
                        SELECT 'test_week3', raw_id, 'test_week3', 'test', 'test', 'https://liquipedia.net/test', 'na',
                               %s, %s, 5, true, 'Team Liquid', 'NTMR', 3, 0
                          FROM liquipedia_matches LIMIT 1""", (RS_NA, matches[0].starts_at))
        conn.execute("""INSERT INTO entity_anchors (anchor_kind, anchor, entity_type, entity_id, region, source, basis)
                        SELECT anchor_kind, 'ntmr', entity_type, 'ntmr-2026', region, source, basis FROM entity_anchors
                         WHERE anchor_kind = 'team_name' AND anchor = 'team liquid' LIMIT 1
                        ON CONFLICT DO NOTHING""")
        ids = {m.team1.name: m.team1.team_id for m in matches} | {m.team2.name: m.team2.team_id for m in matches}
        pairs = links.pair_matches(conn, {ids["Team Liquid"]: "team liquid", ids["NTMR"]: "ntmr"})
        assert pairs.get(matches[0].match_id) == ("test_week3", False)
        conn.execute("UPDATE lan_matches SET championship_id = NULL WHERE slug = %s", (NA_WEEK3,))
        assert matches[0].match_id not in links.pair_matches(conn, {ids["Team Liquid"]: "team liquid", ids["NTMR"]: "ntmr"})
    finally:
        conn.rollback()
        conn.execute("DELETE FROM lan_events WHERE slug = %s", (STAGE3_NA,))
        conn.execute("DELETE FROM lan_teams t WHERE NOT EXISTS (SELECT 1 FROM lan_matches WHERE t.team_id IN (team1_id, team2_id))")
        conn.execute("DELETE FROM lan_players p WHERE NOT EXISTS (SELECT 1 FROM lan_player_maps WHERE player_id = p.player_id)")
        conn.commit()


def test_a_phase_the_events_file_does_not_name_stops_the_load(lan):
    ev, matches = event(STAGE3_NA), [match(NA_WEEK3, STAGE3_NA)]
    with pytest.raises(ValueError, match="Regular season"):
        store.check_settings(ev, matches, "online", {"Playoffs": "lp:x"})
    with pytest.raises(ValueError, match="event_type"):
        store.check_settings(ev, matches, "studio", None)
    store.check_settings(ev, matches, "online", None)          # no phases: every match is the event's
