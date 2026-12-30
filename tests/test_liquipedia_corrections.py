"""A map Liquipedia names wrongly, corrected by the owner (scope/liquipedia_corrections.json). No database."""

from __future__ import annotations

from dataclasses import replace

from owcsmuse.liquipedia import corrections, matches


def _match(name: str, *maps: str) -> matches.LPMatch:
    blank = {f: None for f in matches.LPMatch.__dataclass_fields__}
    return matches.LPMatch(**{**blank, "objectname": name, "games": tuple(matches.LPGame(m, "Flashpoint", 1, (3, 1)) for m in maps)})


FIX = {("a", 2): {"was": "Suravasa", "map_name": "New Junk City"}}


def test_only_the_named_map_changes_and_only_its_name():
    a, b = _match("a", "Suravasa", "Suravasa"), _match("b", "Suravasa", "Suravasa")
    fixed, other = corrections.apply([a, b], FIX)
    assert [g.map for g in fixed.games] == ["Suravasa", "New Junk City"] and other is b
    assert replace(fixed.games[1], map="Suravasa") == a.games[1]


def test_a_correction_lapses_once_liquipedia_no_longer_says_it():
    assert [g.map for g in corrections.apply([_match("a", "Nepal", "Aatlis")], FIX)[0].games] == ["Nepal", "Aatlis"]


def test_the_owners_corrections():
    assert {k: (c["was"], c["map_name"]) for k, c in corrections.load_file().items()} == {
        ("136263_cRKblXWJd6_R01-M002", 4): ("Suravasa", "New Junk City")}
