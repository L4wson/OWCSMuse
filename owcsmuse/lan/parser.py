"""Matches, maps, bans and player stats out of a LAN page.

The site is a Next.js app: the HTML a browser first gets shows almost none of a match, but it carries the data the page
is drawn from in `self.__next_f.push([1, "..."])` scripts. Joined, those are rows of `<hex id>:<json>`, in which a
string like "$1f:props:match" points into another row. `payload` decodes them; the parsers read the decoded objects.

What the pages get wrong or leave out is kept visible rather than repaired in silence:
  * a start time outside its own event's dates (two Midseason 2025 matches say 2026) is moved to the event's year, and
    `starts_at_stated` keeps what the page said;
  * a map number used twice (one Midseason match numbers its maps 1, 2, 3, 3, 4) is numbered in play order, and
    `map_index` keeps the page's number;
  * `firstTo` is 5 on every World Finals match, first-to-2 group matches included, so it is not read at all.
Anything else that does not fit - a stat row for a team not in the match, two rows for one player on a map - is an error:
a page that no longer looks like this must stop the load, not thin it out.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterator, Optional

ROLES = ("TANK", "DAMAGE", "SUPPORT")
_PUSH = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')
_REF = re.compile(r"\$[0-9a-f]+(?::|\Z)")
_ROW = re.compile(rb"([0-9a-f]+):")
_ELEMENT = {"type": 1, "key": 2, "props": 3}        # a React element is ["$", type, key, props]
_MAX_DEPTH = 80


class LanParseError(ValueError):
    """The page does not hold what a match or tournament page holds."""


@dataclass(frozen=True)
class Team:
    team_id: int
    name: str


@dataclass(frozen=True)
class Person:
    player_id: int
    alias: str
    real_name: Optional[str]
    nationality: Optional[str]


@dataclass(frozen=True)
class PlayerLine:
    person: Person
    side: int                    # 1 or 2: the match's team1 or team2
    role: Optional[str]
    eliminations: Optional[int]
    assists: Optional[int]
    deaths: Optional[int]
    damage_dealt: Optional[int]
    healing_done: Optional[int]
    damage_mitigated: Optional[int]


@dataclass(frozen=True)
class Ban:
    side: int                    # the team that banned
    hero: str


@dataclass
class MapResult:
    round_number: int            # play order, from 1
    map_index: int               # the page's own number
    map_name: str
    game_mode: str
    score1: Optional[float]
    score2: Optional[float]
    bans: list[Ban] = field(default_factory=list)
    players: list[PlayerLine] = field(default_factory=list)

    @property
    def winner(self) -> int:
        """1 or 2; 0 for a draw, or when the page gives no score."""
        if self.score1 is None or self.score2 is None or self.score1 == self.score2:
            return 0
        return 1 if self.score1 > self.score2 else 2


@dataclass
class Match:
    match_id: int
    slug: str
    event_slug: str
    phase: str
    team1: Team
    team2: Team
    score1: int
    score2: int
    starts_at: datetime
    starts_at_stated: datetime
    maps: list[MapResult]


@dataclass(frozen=True)
class MatchRef:
    """One line of an event page. A placeholder (teams not filled in) has `played` False."""

    match_id: int
    slug: str
    played: bool


@dataclass
class Event:
    event_id: int
    slug: str
    name: str
    starts_on: datetime
    ends_on: datetime
    matches: list[MatchRef]


# --------------------------------------------------------------- the embedded payload

def payload(html: str) -> dict[str, Any]:
    """{row id: decoded value} of a page's embedded data."""
    data = "".join(json.loads(f'"{chunk}"') for chunk in _PUSH.findall(html)).encode()
    out: dict[str, Any] = {}
    i = 0
    while i < len(data):
        m = _ROW.match(data, i)
        end = data.find(b"\n", i)
        end = len(data) if end < 0 else end
        if not m:
            i = end + 1
            continue
        row, start = m.group(1).decode(), m.end()
        if data[start:start + 1] == b"T":                       # text: T<hex byte length>,<text>, with no newline after
            comma = data.index(b",", start)
            stop = comma + 1 + int(data[start + 1:comma], 16)
            out[row] = data[comma + 1:stop].decode()
            i = stop
            continue
        try:
            out[row] = json.loads(data[start:end])
        except ValueError:                                      # a module or hint row: nothing in it is data
            pass
        i = end + 1
    if not out:
        raise LanParseError("the page carries no embedded data")
    return out


def _resolve(value: Any, rows: dict[str, Any], depth: int = 0) -> Any:
    """`value` with every reference into another row replaced by what it points at."""
    if depth > _MAX_DEPTH:
        raise LanParseError("the page's references do not end")
    if isinstance(value, str):
        if value == "$undefined":
            return None
        if not _REF.match(value):
            return value
        row, *path = value[1:].split(":")
        target = rows.get(row)
        for step in path:
            if isinstance(target, str):
                target = _resolve(target, rows, depth + 1)
            try:
                if isinstance(target, list):
                    element = len(target) >= 4 and target[0] == "$" and step in _ELEMENT
                    target = target[_ELEMENT[step] if element else int(step)]
                else:
                    target = target[step]
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise LanParseError(f"a reference points nowhere: {value}") from exc
        return _resolve(target, rows, depth + 1)
    if isinstance(value, list):
        return [_resolve(v, rows, depth + 1) for v in value]
    if isinstance(value, dict):
        return {k: _resolve(v, rows, depth + 1) for k, v in value.items()}
    return value


def _find(value: Any, key: str) -> Iterator[Any]:
    if isinstance(value, dict):
        if key in value:
            yield value[key]
        for v in value.values():
            yield from _find(v, key)
    elif isinstance(value, list):
        for v in value:
            yield from _find(v, key)


def _object(rows: dict[str, Any], key: str, needs: set[str]) -> dict[str, Any]:
    """The fullest object the page holds under `key`: parts of it are repeated around the page for its cards."""
    found = [v for row in rows.values() for v in _find(row, key)]
    found = [v if isinstance(v, dict) else _resolve(v, rows) for v in found if isinstance(v, (dict, str))]
    full = [v for v in found if isinstance(v, dict) and needs <= v.keys()]
    if not full:
        raise LanParseError(f"the page holds no {key} with {', '.join(sorted(needs))}")
    return _resolve(max(full, key=lambda v: len(json.dumps(v))), rows)


# --------------------------------------------------------------- values

def _docs(value: Any) -> list[dict[str, Any]]:
    """A Payload relation: {"docs": [...], "hasNextPage": bool}. More pages than the site sent is data we do not have."""
    if not isinstance(value, dict) or not isinstance(value.get("docs"), list):
        raise LanParseError("a list of the page is missing")
    if value.get("hasNextPage"):
        raise LanParseError("the page holds only part of a list")
    return value["docs"]


def _when(value: Any) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise LanParseError(f"not a time: {value!r}") from exc


def _id(value: Any) -> Any:
    return value.get("id") if isinstance(value, dict) else value


def _team(value: Any) -> Team:
    if not isinstance(value, dict) or not (value.get("name") or "").strip():
        raise LanParseError("a side of the match has no team")
    return Team(int(value["id"]), value["name"].strip())


def _start(stated: datetime, first: datetime, last: datetime) -> datetime:
    """The start time, in the event's year when the page put it outside the event's dates."""
    lo, hi = first - timedelta(days=1), last + timedelta(days=2)
    if lo <= stated <= hi:
        return stated
    for year in {first.year, last.year}:
        moved = stated.replace(year=year)
        if lo <= moved <= hi:
            return moved
    raise LanParseError(f"the match starts {stated:%Y-%m-%d}, outside its event ({first:%Y-%m-%d} to {last:%Y-%m-%d})")


# --------------------------------------------------------------- pages

def parse_event(html: str) -> Event:
    rows = payload(html)
    t = _object(rows, "tournament", {"slug", "name", "startDate", "endDate"})
    refs: dict[int, MatchRef] = {}
    phases = [p for row in rows.values() for p in _find(row, "phases")]
    for phase in _phases(phases, rows):
        found = phase.get("matches") or []
        for m in (_docs(found) if isinstance(found, dict) else found):
            if not isinstance(m, dict) or not m.get("slug"):
                raise LanParseError(f"a match of {t['slug']} has no page")
            refs[int(m["id"])] = MatchRef(int(m["id"]), m["slug"], bool(m.get("team1") and m.get("team2")))
    if not refs:
        raise LanParseError(f"the tournament page {t['slug']} lists no matches")
    return Event(event_id=int(t["id"]), slug=t["slug"], name=t["name"].strip(), starts_on=_when(t["startDate"]),
                 ends_on=_when(t["endDate"]), matches=[refs[i] for i in sorted(refs)])


def _phases(found: list[Any], rows: dict[str, Any]) -> list[dict[str, Any]]:
    lists = [v for v in (_resolve(f, rows) for f in found) if isinstance(v, list) and v and isinstance(v[0], dict)]
    lists = [v for v in lists if any("matches" in p for p in v)]
    if not lists:
        raise LanParseError("the tournament page has no phases")
    return max(lists, key=lambda v: len(json.dumps(v)))


def parse_match(html: str, slug: str, event: Event) -> Match:
    """`slug` is the page's own (the match object does not name it); `event` is the tournament page that listed it."""
    m = _object(payload(html), "match", {"id", "team1", "team2", "team1Score", "team2Score", "maps", "playerStats",
                                         "startDate", "tournamentPhase"})
    try:
        team1, team2 = _team(m["team1"]), _team(m["team2"])
        if m["team1Score"] is None or m["team2Score"] is None:
            raise LanParseError("no score")
        phase = m["tournamentPhase"]
        if phase["tournament"]["slug"] != event.slug:
            raise LanParseError(f"it is a match of {phase['tournament']['slug']}, not {event.slug}")
        stated = _when(m["startDate"])
        maps, by_id = _maps(_docs(m["maps"]))
        _players(_docs(m["playerStats"]), by_id, {team1.team_id: 1, team2.team_id: 2})
        return Match(match_id=int(m["id"]), slug=slug, event_slug=event.slug, phase=(phase.get("name") or "").strip(),
                     team1=team1, team2=team2, score1=int(m["team1Score"]), score2=int(m["team2Score"]),
                     starts_at=_start(stated, event.starts_on, event.ends_on), starts_at_stated=stated, maps=maps)
    except LanParseError as exc:
        raise LanParseError(f"{slug}: {exc}") from exc
    except (KeyError, TypeError, ValueError) as exc:         # a field that has gone, or is not what it was
        raise LanParseError(f"{slug}: unexpected page content ({type(exc).__name__}: {exc})") from exc


def _maps(docs: list[dict[str, Any]]) -> tuple[list[MapResult], dict[int, MapResult]]:
    out, by_id = [], {}
    for n, d in enumerate(sorted(docs, key=lambda d: (d["mapIndex"], d["id"])), 1):
        if not isinstance(d.get("map"), dict):
            raise LanParseError(f"map {n} is not named")
        bans = [Ban(side, d[k]["name"].strip()) for side, k in ((1, "team1Ban"), (2, "team2Ban")) if d.get(k)]
        r = MapResult(n, int(d["mapIndex"]), d["map"]["name"].strip(), (d["map"].get("mode") or "").strip().capitalize(),
                      d.get("team1Score"), d.get("team2Score"), bans)
        out.append(r)
        by_id[int(d["id"])] = r
    return out, by_id


def _players(docs: list[dict[str, Any]], maps: dict[int, MapResult], sides: dict[int, int]) -> None:
    for d in docs:
        on, side, p = maps.get(_id(d.get("matchMap"))), sides.get(_id(d.get("team"))), d.get("person")
        if on is None or side is None or not isinstance(p, dict) or not (p.get("alias") or "").strip():
            raise LanParseError("a stat row names no map, team or player of the match")
        if d.get("role") not in (None, *ROLES):
            raise LanParseError(f"{d['role']!r} is not a role")
        if any(x.person.player_id == int(p["id"]) for x in on.players):
            raise LanParseError(f"two stat rows for {p['alias']} on map {on.round_number}")
        alias, real = p["alias"].strip(), (p.get("name") or "").strip()
        on.players.append(PlayerLine(
            Person(int(p["id"]), alias, real if real and real != alias else None, p.get("nationality")), side, d.get("role"),
            d.get("eliminations"), d.get("assists"), d.get("deaths"), d.get("damageDealt"), d.get("healingDone"),
            d.get("damageMitigated")))
