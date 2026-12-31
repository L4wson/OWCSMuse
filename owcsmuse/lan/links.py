"""Which Muse identity a LAN team or player is: proposed with evidence, decided by a person.

A team is linked to the Liquipedia team name it plays under, a player to a Liquipedia player page. Both reach the
identity already decided for that name or page, so the pages never open a second opinion on who somebody is.

The evidence for a player is the match, as in liquipedia.identity: the LAN match and the Liquipedia match are one
series (same event, same two teams, starting within three hours), and the player is on a side whose Liquipedia line-up
has their name. `strong` is one page whose handle, title or decided name folds to their alias in every match they played
that has a Liquipedia record here; a match without one says nothing either way. `review` is weaker: no name matched, but
every other player of their side did and one page is left over; a name that points at a page nobody has decided yet; or,
where no match of theirs has a record here, a decided page of the same name and nothing else. Nothing is loaded that is not in scope/lan_links.json.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

import psycopg

from ..liquipedia.identity import BORN_PREFIX, PlayerDecisions
from ..resolve import fold
from ..scope import decided_now, write_decisions
from .store import rooted

LINKS_PATH = Path("scope") / "lan_links.json"
REPORT_PATH = Path("scope") / "lan_links_report.md"
SAME_SERIES = timedelta(hours=3)      # the two sources' start times differ by up to an hour
STRONG, REVIEW, UNMATCHED = "strong", "review", "unmatched"


@dataclass
class Proposal:
    kind: str                         # team | player
    lan_id: int
    name: str
    target: Optional[str] = None      # the Liquipedia team name (folded) or player page
    identity: Optional[str] = None    # what Muse calls that target today; None: nobody has decided it
    strength: str = UNMATCHED
    evidence: str = ""
    context: str = ""                 # real name, team, maps: what a reviewer checks it against
    decided: bool = False


class LinkDecisions:
    """scope/lan_links.json."""

    def __init__(self, path: str | Path = LINKS_PATH) -> None:
        self.path = rooted(path)
        doc = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.note = doc.get("note", "")
        self.teams: dict[int, dict[str, Any]] = {int(k): v for k, v in (doc.get("teams") or {}).items()}
        self.players: dict[int, dict[str, Any]] = {int(k): v for k, v in (doc.get("players") or {}).items()}

    def set_team(self, team_id: int, name: str, liquipedia_name: str, note: str) -> None:
        self.teams[team_id] = {"name": name, "liquipedia_name": fold(liquipedia_name), "note": note, "decided_at": decided_now()}

    def set_player(self, player_id: int, alias: str, page: str, note: str) -> None:
        self.players[player_id] = {"alias": alias, "page": page.replace(" ", "_"), "note": note, "decided_at": decided_now()}

    def save(self) -> Path:
        return write_decisions(self.path, {"note": self.note,
                                           "teams": {str(k): self.teams[k] for k in sorted(self.teams)},
                                           "players": {str(k): self.players[k] for k in sorted(self.players)}})


def _rows(conn: psycopg.Connection, sql: str, params: Any = None) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def pair_matches(conn: psycopg.Connection, teams: dict[int, str]) -> dict[int, tuple[str, bool]]:
    """{lan match id: (Liquipedia objectname, flip)} for every match that is certainly one series on both.

    `teams` is {lan team id: folded Liquipedia name}. The score is no part of the test: a series the two score
    differently is what the cross-check is for. A match with two candidates in reach, or a series two matches claim,
    is left unpaired. A team is met under any name decided to be the same org: Liquipedia calls one All Gamers at one
    event and All Gamers Global at the next.
    """
    orgs: dict[str, set[str]] = defaultdict(set)
    for r in _rows(conn, "SELECT anchor, entity_id FROM entity_anchors WHERE anchor_kind = 'team_name' AND region IN ('', 'international')"):
        orgs[r["entity_id"]].add(r["anchor"])
    called = {name: {name}.union(*(same for same in orgs.values() if name in same)) for name in set(teams.values())}
    found: dict[int, tuple[str, bool]] = {}
    for m in _rows(conn, """SELECT m.match_id, m.team1_id, m.team2_id, m.starts_at,
                                   coalesce(m.championship_id, e.championship_id) AS championship_id
                              FROM lan_matches m JOIN lan_events e USING (event_id)"""):
        a, b = teams.get(m["team1_id"]), teams.get(m["team2_id"])
        if not a or not b:
            continue
        near = _rows(conn, """SELECT objectname, fold_name(team1_name) AS name1 FROM liquipedia_matches
                               WHERE championship_id = %(c)s AND finished AND NOT placeholder
                                 AND played_at BETWEEN %(at)s - %(d)s AND %(at)s + %(d)s
                                 AND ((fold_name(team1_name) = ANY(%(a)s) AND fold_name(team2_name) = ANY(%(b)s))
                                   OR (fold_name(team1_name) = ANY(%(b)s) AND fold_name(team2_name) = ANY(%(a)s)))""",
                     {"c": m["championship_id"], "at": m["starts_at"], "d": SAME_SERIES, "a": list(called[a]), "b": list(called[b])})
        if len(near) == 1:
            found[m["match_id"]] = (near[0]["objectname"], near[0]["name1"] not in called[a])
    claims: dict[str, int] = defaultdict(int)
    for name, _ in found.values():
        claims[name] += 1
    return {k: v for k, v in found.items() if claims[v[0]] == 1}


# --------------------------------------------------------------- proposals

def _bare(name: str) -> str:
    """A Liquipedia team name without its bracketed gloss: "Team CC (Chinese orgless team)" -> "team cc"."""
    return fold(re.sub(r"\(.*?\)", " ", name))


def propose_teams(conn: psycopg.Connection, decisions: LinkDecisions) -> list[Proposal]:
    played = defaultdict(set)
    for r in _rows(conn, """SELECT DISTINCT championship_id, team1_name AS a, team2_name AS b FROM liquipedia_matches
                             WHERE championship_id IN (SELECT championship_id FROM lan_events UNION
                                                       SELECT championship_id FROM lan_matches WHERE championship_id IS NOT NULL)"""):
        for n in (r["a"], r["b"]):
            played[_bare(n)].add(fold(n))
    anchors = {(r["anchor"]): r["entity_id"] for r in _rows(
        conn, "SELECT anchor, entity_id FROM entity_anchors WHERE anchor_kind = 'team_name' AND region IN ('', 'international') ORDER BY valid_from")}
    out = []
    for t in _rows(conn, """SELECT t.team_id, t.name, count(*) AS n, string_agg(DISTINCT e.name, ', ') AS events
                              FROM lan_teams t JOIN lan_matches m ON t.team_id IN (m.team1_id, m.team2_id)
                              JOIN lan_events e USING (event_id) GROUP BY t.team_id ORDER BY t.name"""):
        p = Proposal("team", t["team_id"], t["name"], context=f"{t['n']} matches, {t['events']}")
        d = decisions.teams.get(t["team_id"])
        same = played.get(_bare(t["name"]), set())
        if d:
            p.target, p.strength, p.evidence, p.decided = d["liquipedia_name"], STRONG, d["note"], True
        elif len(same) == 1:
            p.target, p.strength, p.evidence = next(iter(same)), STRONG, "the same name plays this event on Liquipedia"
        elif fold(t["name"]) in anchors:
            p.target, p.strength = fold(t["name"]), STRONG
            p.evidence = "the same name as a decided Liquipedia team; Liquipedia's record of this event is not loaded here"
        else:
            p.evidence = "no Liquipedia team of this name"
        p.identity = anchors.get(p.target) if p.target else None
        out.append(p)
    return out


def propose_players(conn: psycopg.Connection, decisions: LinkDecisions, teams: list[Proposal],
                    identities: Optional[PlayerDecisions] = None) -> list[Proposal]:
    """`identities` is scope/player_identity_decisions.json: the decided pages, whether or not this warehouse holds the
    player (a decided page whose FACEIT player it does not hold has no anchor here, and is still decided)."""
    pairs = pair_matches(conn, {t.lan_id: t.target for t in teams if t.target and t.strength == STRONG})
    pages_decided = (identities or PlayerDecisions()).data
    known = {page: (v["entity_id"] or BORN_PREFIX + page, v.get("display") or v.get("handle") or page)
             for page, v in pages_decided.items()}
    lineups: dict[tuple[int, int], dict[str, str]] = {}       # (lan match, its side) -> {page: handle}
    for match_id, (objectname, flip) in pairs.items():
        for r in _rows(conn, "SELECT side, page, handle FROM liquipedia_match_players WHERE lp_objectname = %s", (objectname,)):
            lineups.setdefault((match_id, 3 - r["side"] if flip else r["side"]), {})[r["page"]] = r["handle"]
    seen: dict[int, dict[str, Any]] = {}
    for r in _rows(conn, """SELECT DISTINCT p.player_id, p.alias, p.real_name, pm.match_id, pm.side, t.name AS team,
                                   count(*) OVER (PARTITION BY p.player_id) AS maps
                              FROM lan_player_maps pm JOIN lan_players p USING (player_id) JOIN lan_matches m USING (match_id)
                              JOIN lan_teams t ON t.team_id = CASE pm.side WHEN 1 THEN m.team1_id ELSE m.team2_id END"""):
        s = seen.setdefault(r["player_id"], {**r, "sides": set(), "teams": set()})
        s["sides"].add((r["match_id"], r["side"]))
        s["teams"].add(r["team"])

    def names(page: str, handle: str = "") -> set[str]:
        return {fold(handle), fold(page.split("_(")[0]), fold((known.get(page) or (None, ""))[1])}

    # the sides whose line-up Liquipedia gives; the rest are matches with no record here
    known_sides = {pid: [side for side in s["sides"] if side in lineups] for pid, s in seen.items()}
    named = {pid: set.intersection(*({page for page, handle in lineups[side].items() if fold(seen[pid]["alias"]) in names(page, handle)}
                                     for side in sides)) if sides else set()
             for pid, sides in known_sides.items()}
    # a page is one person's: one that a line-up or a decision gives somebody is offered to nobody else
    taken_by: dict[str, set[int]] = defaultdict(set)
    for pid, found in named.items():
        d = decisions.players.get(pid)
        for page in {d["page"]} if d else found:
            taken_by[page].add(pid)
    out = []
    for pid, s in seen.items():
        p = Proposal("player", pid, s["alias"], context=", ".join(filter(None, (
            s["real_name"], "/".join(sorted(s["teams"])), f"{s['maps']} maps"))))
        d = decisions.players.get(pid)
        sides = known_sides[pid]
        n, more = len(sides), len(s["sides"]) - len(sides)
        matches = f"{n} match{'es' if n > 1 else ''}" + (f" ({more} more with no Liquipedia record here)" if more else "")
        free = {page for page in named[pid] if taken_by[page] == {pid}}
        if d:
            p.target, p.strength, p.evidence, p.decided = d["page"], STRONG, d["note"], True
        elif len(free) == 1:
            p.target, p.strength = next(iter(free)), STRONG
            p.evidence = f"the same name on the same side of {matches}"
        elif named[pid]:
            p.evidence = f"the name fits {', '.join(sorted(named[pid]))}, which is not theirs alone"
        elif sides:
            left = set.intersection(*({page for page in lineups[side] if not taken_by[page] - {pid}} for side in sides))
            if len(left) == 1:
                p.target, p.strength = next(iter(left)), REVIEW
                handle = next(lineups[side][p.target] for side in sides)
                p.evidence = (f"no name matches; {p.target} ({handle}) is the only player left on that side "
                              f"in {matches} once the others are matched")
            else:
                p.evidence = f"no name on that side matches; left over: {', '.join(sorted(left)) or 'nobody'}"
        else:
            p.evidence = "no match of theirs has a Liquipedia record here"
            same = {page for page in known if fold(s["alias"]) in names(page)}
            if len(same) == 1 and not taken_by[next(iter(same))] - {pid}:
                p.target, p.strength = next(iter(same)), REVIEW
                p.evidence = "only the name agrees, with a page already decided: " + p.evidence
            elif same:
                p.evidence += f"; the name is also that of {', '.join(sorted(same))}" + (
                    ", linked to somebody else" if len(same) == 1 else "")
        if p.target:
            who = known.get(p.target)
            p.identity = f"{who[1]} ({who[0]})" if who else None
            if not who:
                p.strength = REVIEW if not p.decided else p.strength
                p.evidence += "; that page has no decided identity yet (`identity decide`), so linking it shows nothing until it has"
        out.append(p)
    rank = {STRONG: 1, REVIEW: 0, UNMATCHED: 0}
    return sorted(out, key=lambda p: (rank[p.strength], p.context.split(", ")[-2] if ", " in p.context else "", fold(p.name)))


def accept_strong(decisions: LinkDecisions, proposals: list[Proposal]) -> int:
    """Decide every open strong proposal, on a reviewer's word."""
    n = 0
    for p in proposals:
        if p.strength == STRONG and not p.decided and p.target:
            (decisions.set_team if p.kind == "team" else decisions.set_player)(
                p.lan_id, p.name, p.target, f"accepted strong proposal: {p.evidence}")
            p.decided = True
            n += 1
    return n


def render_report(teams: list[Proposal], players: list[Proposal]) -> str:
    every = teams + players
    open_ = [p for p in every if not p.decided]
    lines = ["# LAN links to review", "",
             f"{len(teams)} teams and {len(players)} players on the loaded LAN pages: {len(every) - len(open_)} decided, "
             f"{sum(p.strength == STRONG for p in open_)} proposed strong, {sum(p.strength != STRONG for p in open_)} need a person. "
             "Nothing is applied until it is decided in scope/lan_links.json (`lan links accept` for the strong ones, "
             "`lan links decide` for one) and loaded (`lan links load`).", ""]

    def table(title: str, ps: list[Proposal], first: str) -> None:
        if not ps:
            return
        lines.extend([f"## {title} ({len(ps)})", "", f"| {first} | page id | on the LAN page | Liquipedia | Muse identity | evidence |",
                      "|---|---|---|---|---|---|"])
        lines.extend(f"| {p.name} | {p.lan_id} | {p.context} | {p.target or '?'} | {p.identity or 'not decided'} | {p.evidence} |"
                     for p in ps)
        lines.append("")

    table("Need a person: teams", [p for p in teams if not p.decided and p.strength != STRONG], "team")
    table("Need a person: players", [p for p in players if not p.decided and p.strength != STRONG], "player")
    table("Strong: teams", [p for p in teams if not p.decided and p.strength == STRONG], "team")
    table("Strong: players", [p for p in players if not p.decided and p.strength == STRONG], "player")
    table("Decided", [p for p in every if p.decided], "name")
    return "\n".join(lines).rstrip() + "\n"


# --------------------------------------------------------------- load

def load(conn: psycopg.Connection, decisions: LinkDecisions, commit: bool = True) -> dict[str, Any]:
    """Rewrite both link tables from the reviewed file, and pair the matches the team links reach."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("DELETE FROM lan_team_links")
        cur.execute("DELETE FROM lan_player_links")
        out: dict[str, Any] = {}
        for table, column, key, rows in (("team", "liquipedia_name", "liquipedia_name", decisions.teams),
                                         ("player", "page", "page", decisions.players)):
            n = 0
            for i, d in rows.items():
                cur.execute(f"""INSERT INTO lan_{table}_links ({table}_id, {column})
                                SELECT {table}_id, %s FROM lan_{table}s WHERE {table}_id = %s""", (d[key], i))
                n += cur.rowcount
            out[f"{table}_links"] = n
            out[f"{table}_links_not_on_a_loaded_page"] = len(rows) - n
        # two LAN records may be one person, but one person is not two players of the same match
        cur.execute("""SELECT l.page, array_agg(DISTINCT l.player_id ORDER BY l.player_id) AS ids
                         FROM lan_player_links l JOIN lan_player_maps pm USING (player_id)
                        GROUP BY l.page, pm.match_id HAVING count(DISTINCT l.player_id) > 1 LIMIT 1""")
        clash = cur.fetchone()
        if clash:
            raise ValueError(f"LAN players {clash['ids']} are both linked to {clash['page']} and played in the same "
                             f"match: one of the two links in {decisions.path} is wrong")
        cur.execute("UPDATE lan_matches SET lp_objectname = NULL, lp_flip = NULL WHERE lp_objectname IS NOT NULL")
        pairs = pair_matches(conn, {i: d["liquipedia_name"] for i, d in decisions.teams.items()})
        for match_id, (objectname, flip) in pairs.items():
            cur.execute("UPDATE lan_matches SET lp_objectname = %s, lp_flip = %s WHERE match_id = %s", (objectname, flip, match_id))
        cur.execute("""SELECT count(*) AS n FROM lan_player_links l WHERE NOT EXISTS (
                         SELECT 1 FROM entity_anchors a WHERE a.anchor_kind = 'player_page' AND a.anchor = l.page)""")
        out["player_links_to_an_undecided_page"] = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM lan_matches")
        out["matches_paired_with_liquipedia"] = f"{len(pairs)} of {cur.fetchone()['n']}"
    if commit:
        conn.commit()
    return out
