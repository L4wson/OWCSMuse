"""LAN pages -> matches, maps, bans and player stats. No database, no network."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from owcsmuse.lan import parser
from lan_support import (CLASH26, FINAL, MIDSEASON, NA_FINAL, NA_WEEK3, STAGE3_NA, WEIBO_TM, WEIBO_VP, WEIBO_VP26, WF,
                          event, html, match)


def test_an_event_page_lists_its_matches():
    ev = event()
    assert (ev.event_id, ev.slug, ev.name) == (14, WF, "World Finals - OWCS 2025")
    assert (ev.starts_on.date().isoformat(), ev.ends_on.date().isoformat()) == ("2025-11-26", "2025-11-30")
    assert len(ev.matches) == 22 and all(m.played for m in ev.matches)
    assert FINAL in {m.slug for m in ev.matches}


def test_a_match_with_no_teams_filled_in_is_a_placeholder():
    ev = event(MIDSEASON)
    assert (len(ev.matches), sum(m.played for m in ev.matches)) == (28, 5)


def test_the_grand_final():
    m = match()
    assert (m.team1.name, m.score1, m.score2, m.team2.name) == ("Al Qadsiah", 1, 4, "Twisted Minds")
    assert m.starts_at == m.starts_at_stated == datetime(2025, 11, 30, 14, 30, tzinfo=timezone.utc)
    assert [(r.map_name, r.game_mode, r.winner) for r in m.maps] == [
        ("Nepal", "Control", 2), ("King's Row", "Hybrid", 2), ("New Junk City", "Flashpoint", 1),
        ("Route 66", "Escort", 2), ("Runasapi", "Push", 2)]
    assert (m.maps[4].score1, m.maps[4].score2) == (121.21, 145)          # push is distance, not points
    assert [(b.side, b.hero) for b in m.maps[0].bans] == [(1, "Reinhardt"), (2, "Lúcio")]


def test_every_map_has_five_stat_lines_a_side_in_the_roles_a_team_plays():
    for r in match().maps:
        for side in (1, 2):
            assert sorted(x.role for x in r.players if x.side == side) == ["DAMAGE", "DAMAGE", "SUPPORT", "SUPPORT", "TANK"]


def test_a_stat_line():
    x = next(x for x in match().maps[0].players if x.person.alias == "TVNT")
    assert (x.side, x.role, x.person.player_id, x.person.real_name) == (2, "TANK", 25, "Abdualziz Altmimi")
    assert (x.eliminations, x.assists, x.deaths, x.damage_dealt, x.healing_done, x.damage_mitigated) == (19, 3, 1, 7564, 347, 6552)


def test_a_map_number_used_twice_is_numbered_in_play_order_and_kept_as_stated():
    m = match(WEIBO_VP, MIDSEASON)
    assert [(r.round_number, r.map_index) for r in m.maps] == [(1, 1), (2, 2), (3, 3), (4, 3), (5, 4)]
    assert sum(r.winner == 1 for r in m.maps) == m.score1 == 2 and sum(r.winner == 2 for r in m.maps) == m.score2 == 3
    assert not any(r.players for r in m.maps)                             # this event has results and bans only


def test_a_drawn_map_is_nobodys_win():
    m = match(WEIBO_TM, CLASH26)
    assert (m.score1, m.score2) == (1, 3)
    assert [(r.map_name, r.score1, r.score2, r.winner) for r in m.maps][1] == ("King's Row", 3, 3, 0)
    assert [r.winner for r in m.maps].count(1) == 1 and [r.winner for r in m.maps].count(2) == 3


def test_a_stat_the_page_leaves_out_is_missing_and_never_zero():
    m = match(WEIBO_VP26, CLASH26)
    x = next(x for x in m.maps[1].players if x.person.alias == "MAKA")
    assert (x.eliminations, x.healing_done, x.damage_mitigated) == (13, 18937, None)
    assert sum(x.damage_mitigated is None for r in m.maps for x in r.players) == 1


def test_a_start_in_another_year_is_moved_into_the_event_and_kept_as_stated():
    page = html(f"matches__{WEIBO_VP}").replace("2025-08-01T17:10", "2026-08-01T17:10")
    m = parser.parse_match(page, WEIBO_VP, event(MIDSEASON))
    assert (m.starts_at.year, m.starts_at_stated.year) == (2025, 2026)
    page = html(f"matches__{WEIBO_VP}").replace("2025-08-01T17:10", "2025-12-01T17:10")
    with pytest.raises(parser.LanParseError, match="outside its event"):
        parser.parse_match(page, WEIBO_VP, event(MIDSEASON))


@pytest.mark.parametrize("page, why", [
    ("<html><body>a new design</body></html>", "no embedded data"),
    ('<script>self.__next_f.push([1,"1:{\\"a\\":1}\\n"])</script>', "no match with"),
])
def test_a_page_that_no_longer_looks_like_one_is_an_error_never_an_empty_match(page, why):
    with pytest.raises(parser.LanParseError, match=why):
        parser.parse_match(page, FINAL, event())


def test_a_match_of_another_event_is_refused():
    with pytest.raises(parser.LanParseError, match=f"a match of {WF}"):
        parser.parse_match(html(f"matches__{FINAL}"), FINAL, event(MIDSEASON))


def test_an_online_stage_page_holds_its_regular_season_and_its_playoffs():
    ev = event(STAGE3_NA)
    assert (ev.event_id, ev.name, len(ev.matches)) == (55, "NA Stage 3 - OWCS 2026", 21) and all(m.played for m in ev.matches)
    week3, final = match(NA_WEEK3, STAGE3_NA), match(NA_FINAL, STAGE3_NA)
    assert (week3.phase, week3.team1.name, week3.score1, week3.score2, week3.team2.name) == (
        "Regular season", "Team Liquid", 3, 0, "NTMR")
    assert (final.phase, final.team1.name, final.score1, final.score2, final.team2.name) == (
        "Playoffs", "Dallas Fuel", 4, 0, "Team Liquid")
    assert [r.map_name for r in final.maps] == ["Busan", "Watchpoint: Grimsvötn", "Paraíso", "Runasapi"]
    assert all(len(r.players) == 10 and len(r.bans) == 2 for r in week3.maps + final.maps)

