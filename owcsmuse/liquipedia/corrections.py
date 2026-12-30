"""Maps Liquipedia names wrongly, as the owner corrected them (scope/liquipedia_corrections.json).

A correction is applied to the parsed record, before anything reads it: matching, storage and enrichment all see the
right map. It names what Liquipedia said (`was`), and stands only while Liquipedia still says it: once the page is fixed,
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
    """{(objectname, round number): {"was": ..., "map_name": ..., ...}}"""
    p = Path(path)
    doc = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return {(name, int(n)): c for name, rounds in (doc.get("maps") or {}).items() for n, c in rounds.items()}


def apply(matches: list[LPMatch], corrections: dict[tuple[str, int], dict[str, Any]]) -> list[LPMatch]:
    named = {name for name, _ in corrections}

    def fixed(m: LPMatch) -> LPMatch:
        games = []
        for n, g in enumerate(m.games, 1):
            c = corrections.get((m.objectname, n))
            games.append(replace(g, map=c["map_name"]) if c and fold(g.map or "") == fold(c["was"]) else g)
        return replace(m, games=tuple(games))
    return [fixed(m) if m.objectname in named else m for m in matches]
