"""Maps and hero bans Liquipedia has wrong, as the owner corrected them (scope/liquipedia_corrections.json).

A correction is applied to the parsed record, before anything reads it: matching, storage and enrichment all see the
right one. It names what Liquipedia said (`was`), and stands only while Liquipedia still says it: once the page is fixed,
or says something else again, the record is read as it is. The raw response is never touched.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..resolve import fold
from .matches import LPMatch

CORRECTIONS_PATH = "scope/liquipedia_corrections.json"


def load_file(path: str | Path = CORRECTIONS_PATH) -> dict[tuple[str, int], dict[str, Any]]:
    """{(objectname, round number): {"map": {"was", "map_name", ...}, "ban": {"side", "was", "hero", ...}}}, either or both."""
    p = Path(path)
    doc = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for section, kind in (("maps", "map"), ("bans", "ban")):
        for name, rounds in (doc.get(section) or {}).items():
            for n, c in rounds.items():
                out.setdefault((name, int(n)), {})[kind] = c
    return out


def apply(matches: list[LPMatch], corrections: dict[tuple[str, int], dict[str, Any]]) -> list[LPMatch]:
    named = {name for name, _ in corrections}

    def fixed(m: LPMatch) -> LPMatch:
        games = []
        for n, g in enumerate(m.games, 1):
            c = corrections.get((m.objectname, n), {})
            if "map" in c and fold(g.map or "") == fold(c["map"]["was"]):
                g = replace(g, map=c["map"]["map_name"])
            if "ban" in c:
                b = c["ban"]
                g = replace(g, bans=tuple((side, b["hero"] if side == b["side"] and fold(hero) == fold(b["was"]) else hero)
                                          for side, hero in g.bans))
            games.append(g)
        return replace(m, games=tuple(games))
    return [fixed(m) if m.objectname in named else m for m in matches]
