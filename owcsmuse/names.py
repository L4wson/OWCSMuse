"""One spelling per map and per mode: FACEIT's.

Liquipedia's records spell some maps and modes differently from FACEIT and from themselves: "control" beside
"Control", "Watchpoint: Gibraltar" beside "Watchpoint Gibraltar", "Paraíso" beside "Paraiso". Every answer filters by
the exact stored value, and the validator picked one spelling out of a set - in an order Python's per-process hash seed
decides - so for the life of a process "on Control maps" read either 1,218 maps or 2 ("Twisted Minds has no series on
Control maps"), and two runs of the same question disagreed.

A name's canonical spelling is the one FACEIT's own rounds use most for its fold; failing that, the most common one.
Liquipedia's maps and modes are written in that spelling (enrich, the liquipedia_rounds rebuild), migration 048
rewrote what was stored, and the consistency check `name_variants` fails if two stored spellings ever fold together.

A spelling that folds to something else is not caught that way. Liquipedia's Korea and China records write "Gibraltar"
for Watchpoint Gibraltar, and type a game's mode by hand ("Conrol", "Hybrd", Eichenwalde as Escort). The first is in
`_ALSO`; the second is settled by the map, since a map is only ever played in one mode.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Optional

import psycopg

from .resolve import fold


# a short name Liquipedia uses for a map -> the fold of the map's own name
_ALSO = {"gibraltar": "watchpoint gibraltar"}


def _map_key(name: str) -> str:
    k = fold(name)
    return _ALSO.get(k, k)


@dataclass
class Canon:
    maps: dict[str, str] = field(default_factory=dict)    # fold -> spelling
    modes: dict[str, str] = field(default_factory=dict)
    mode_of_map: dict[str, str] = field(default_factory=dict)    # map fold -> the mode it is played in

    def map(self, name: Optional[str]) -> Optional[str]:
        return self.maps.get(_map_key(name), name) if name else name

    def game_mode(self, map_name: Optional[str], mode: Optional[str]) -> Optional[str]:
        """A Liquipedia game's mode: its map's, whatever the record typed; the record's own for a map not known."""
        return self.mode_of_map.get(_map_key(map_name or "")) or self.mode(mode)

    def mode(self, name: Optional[str]) -> Optional[str]:
        return self.modes.get(fold(name), name) if name else name


def _pick(rows: list[tuple[str, bool, int]]) -> dict[str, str]:
    """{fold: spelling}: the most-used FACEIT spelling of each fold, else the most-used one, ties by name."""
    faceit: dict[str, Counter] = defaultdict(Counter)
    every: dict[str, Counter] = defaultdict(Counter)
    for name, is_faceit, n in rows:
        if not name:
            continue
        k = fold(name)
        every[k][name] += n
        if is_faceit:
            faceit[k][name] += n
    out = {}
    for k, counts in every.items():
        pool = faceit.get(k) or counts
        out[k] = sorted(pool.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    return out


def _modes_of_maps(rows: list[tuple[str, str, bool, int]], modes: dict[str, str]) -> dict[str, str]:
    """{map fold: mode}: the mode FACEIT's rounds give the map, failing that the one most records do."""
    by_map: dict[str, list[tuple[str, bool, int]]] = defaultdict(list)
    for map_name, mode, is_faceit, n in rows:
        if map_name and mode:
            by_map[_map_key(map_name)].append((mode, is_faceit, n))
    out = {}
    for k, seen in by_map.items():
        counts: Counter = Counter()
        for mode, _, n in [s for s in seen if s[1]] or seen:
            counts[modes.get(fold(mode), mode)] += n
        out[k] = min(counts, key=lambda m: (-counts[m], m))
    return out


def load(conn: psycopg.Connection, games: Iterable[tuple[Optional[str], Optional[str]]] = ()) -> Canon:
    """The canonical spellings, from every stored round (match_rounds, and liquipedia_rounds for the maps only
    Liquipedia-only series have) and from `games`, the (map, mode) of records about to be stored."""
    with conn.cursor() as cur:
        cur.execute("""SELECT map_name, game_mode, source = 'faceit' AS faceit, count(*) AS n FROM match_rounds
                        GROUP BY map_name, game_mode, source""")
        rows = cur.fetchall()
        cur.execute("SELECT to_regclass('liquipedia_rounds') IS NOT NULL AS present")
        if cur.fetchone()["present"]:
            cur.execute("SELECT map_name, game_mode, false AS faceit, count(*) AS n FROM liquipedia_rounds GROUP BY 1, 2")
            rows += cur.fetchall()
    rounds = [(r["map_name"], r["game_mode"], r["faceit"], r["n"]) for r in rows]
    rounds += [(m, mode, False, n) for (m, mode), n in Counter(games).items()]
    modes = _pick([(mode, faceit, n) for _, mode, faceit, n in rounds])
    return Canon(maps=_pick([(m, faceit, n) for m, _, faceit, n in rounds]), modes=modes,
                 mode_of_map=_modes_of_maps(rounds, modes))
