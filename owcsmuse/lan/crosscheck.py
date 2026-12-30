"""The same series on Liquipedia and on the LAN pages, value by value: every one on which they differ.

Reads only. Answers keep Liquipedia's value wherever both have one; this lists where that choice mattered.
"""

from __future__ import annotations

from typing import Any

import psycopg

from .links import _rows, pair_matches

# a push map is won on distance, which Liquipedia records rounded or not at all: its score is not compared, its winner is
_NO_SCORE = "Push"


def crosscheck(conn: psycopg.Connection, teams: dict[int, str]) -> dict[str, Any]:
    """`teams` is {page team id: folded Liquipedia name}: decided links, or proposals under review (pairing a match to
    compare it applies nothing)."""
    pairs = pair_matches(conn, teams)
    counts = dict.fromkeys(("matches", "maps", "bans"), 0)
    mismatches: list[dict[str, Any]] = []
    unpaired: list[str] = []
    times = 0
    for m in _rows(conn, """SELECT m.*, t1.name AS team1, t2.name AS team2, e.name AS event FROM lan_matches m
                              JOIN lan_events e USING (event_id)
                              JOIN lan_teams t1 ON t1.team_id = m.team1_id JOIN lan_teams t2 ON t2.team_id = m.team2_id
                             ORDER BY m.starts_at, m.match_id"""):
        label = f"{m['event']}: {m['team1']} {m['score1']}-{m['score2']} {m['team2']}"
        if m["match_id"] not in pairs:
            unpaired.append(label)
            continue
        name, flip = pairs[m["match_id"]]
        counts["matches"] += 1

        def differ(kind: str, ours: Any, theirs: Any, where: str = "", label: str = label) -> None:
            if ours != theirs:
                mismatches.append({"kind": kind, "match": label, "where": where, "lan": ours, "liquipedia": theirs})

        def turn(pair: tuple, flip: bool = flip) -> tuple:
            return pair[::-1] if flip else pair

        lp = _rows(conn, "SELECT score1, score2, played_at FROM liquipedia_matches WHERE objectname = %s", (name,))[0]
        differ("series score", (m["score1"], m["score2"]), turn((lp["score1"], lp["score2"])))
        times += lp["played_at"] != m["starts_at"]
        ours = {r["round_number"]: r for r in _rows(conn, """SELECT r.*, fold_name(r.map_name) AS folded FROM lan_maps r
                                                              WHERE match_id = %s""", (m["match_id"],))}
        theirs = {r["round_number"]: r for r in _rows(conn, """SELECT r.*, fold_name(r.map_name) AS folded
                                                                 FROM liquipedia_rounds r WHERE lp_objectname = %s""", (name,))}
        differ("number of maps", len(ours), len(theirs))
        bans = {}
        for key, sql, arg in (("lan", "SELECT round_number, side, hero FROM lan_bans WHERE match_id = %s", m["match_id"]),
                              ("lp", "SELECT round_number, side, hero FROM liquipedia_bans WHERE lp_objectname = %s", name)):
            for b in _rows(conn, sql, (arg,)):
                bans.setdefault((key, b["round_number"]), {})[b["side"]] = b["hero"]
        for n in sorted(ours.keys() & theirs.keys()):
            a, b = ours[n], theirs[n]
            where = f"map {n}, {a['map_name']}"
            counts["maps"] += 1
            if a["folded"] != b["folded"]:
                differ("map", a["map_name"], b["map_name"], where)
                continue
            differ("map winner", a["winner"], 3 - b["winner"] if flip and b["winner"] else b["winner"], where)
            if a["game_mode"] != _NO_SCORE and None not in (a["score1"], a["score2"], b["score1"], b["score2"]):
                differ("map score", (int(a["score1"]), int(a["score2"])), turn((b["score1"], b["score2"])), where)
            x, y = bans.get(("lan", n), {}), bans.get(("lp", n), {})
            if x and y:
                counts["bans"] += 1
                differ("bans", (x.get(1), x.get(2)), turn((y.get(1), y.get(2))), where)
    return {"compared": counts, "mismatches": mismatches, "start_times_differing": times, "not_on_both": unpaired}


def render(result: dict[str, Any]) -> str:
    c = result["compared"]
    lines = [f"compared {c['matches']} matches, {c['maps']} maps, {c['bans']} maps' bans: {len(result['mismatches'])} mismatch(es)"]
    for x in result["mismatches"]:
        where = f", {x['where']}" if x["where"] else ""
        lines.append(f"  {x['kind']}: {x['match']}{where}: LAN page {_show(x['lan'])}, Liquipedia {_show(x['liquipedia'])}")
    lines.append(f"start times differ on {result['start_times_differing']} matches (Liquipedia's is used)")
    if result["not_on_both"]:
        lines.append(f"{len(result['not_on_both'])} LAN match(es) with no Liquipedia record loaded:")
        lines += [f"  {x}" for x in result["not_on_both"]]
    return "\n".join(lines)


def _show(v: Any) -> str:
    return " / ".join(str(x) for x in v) if isinstance(v, tuple) else str(v)
