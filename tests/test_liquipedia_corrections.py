"""Maps and bans Liquipedia has wrong, corrected by the owner (scope/liquipedia_corrections.json). No database."""

from __future__ import annotations

from dataclasses import replace

from owcsmuse.liquipedia import corrections, matches


def _match(name: str, *maps: str) -> matches.LPMatch:
    blank = {f: None for f in matches.LPMatch.__dataclass_fields__}
    return matches.LPMatch(**{**blank, "objectname": name, "games": tuple(matches.LPGame(m, "Flashpoint", 1, (3, 1)) for m in maps)})


FIX = {("a", 2): {"map": {"was": "Suravasa", "map_name": "New Junk City"}}}
BAN = {("a", 2): {"ban": {"side": 1, "was": "Zarya", "hero": "D.Va"}}}


def test_only_the_named_map_changes_and_only_its_name():
    a, b = _match("a", "Suravasa", "Suravasa"), _match("b", "Suravasa", "Suravasa")
    fixed, other = corrections.apply([a, b], FIX)
    assert [g.map for g in fixed.games] == ["Suravasa", "New Junk City"] and other is b
    assert replace(fixed.games[1], map="Suravasa") == a.games[1]


def test_a_correction_lapses_once_liquipedia_no_longer_says_it():
    assert [g.map for g in corrections.apply([_match("a", "Nepal", "Aatlis")], FIX)[0].games] == ["Nepal", "Aatlis"]


def test_only_the_named_teams_ban_changes_and_only_while_liquipedia_says_so():
    m = _match("a", "Nepal", "Aatlis")
    m = replace(m, games=(replace(m.games[0], bans=((1, "Zarya"), (2, "Mei"))), replace(m.games[1], bans=((1, "Zarya"), (2, "Zarya")))))
    fixed = corrections.apply([m], BAN)[0]
    assert [g.bans for g in fixed.games] == [((1, "Zarya"), (2, "Mei")), ((1, "D.Va"), (2, "Zarya"))]
    other = replace(m, games=(m.games[0], replace(m.games[1], bans=((1, "Echo"), (2, "Zarya")))))
    assert corrections.apply([other], BAN) == [other]


def test_the_owners_corrections():
    fixes = corrections.load_file()
    assert {k: (c["map"]["was"], c["map"]["map_name"]) for k, c in fixes.items() if "map" in c} == {
        ("136263_cRKblXWJd6_R01-M002", 4): ("Suravasa", "New Junk City")}
    assert {k: (c["ban"]["side"], c["ban"]["was"], c["ban"]["hero"]) for k, c in fixes.items() if "ban" in c} == {
        ("134360_cYFFZR4qio_R02-M004", 4): (1, "Zarya", "D.Va")}
