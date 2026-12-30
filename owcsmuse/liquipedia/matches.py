"""Liquipedia match records -> `LPMatch`, from the stored /match responses. No network.

What the Stage 1 fetch showed about a record (300 rows, 20 OWCS stage pages):

  * `pagename` is the page the match sits on; that is what a value is attributed to (`page_url`).
  * `date` is UTC and equals `extradata.timestamp` (an epoch) exactly, on every row checked.
  * The FACEIT match id, when the page records it, is in `links.faceit` as a full room URL (298 of 300 rows). Rows
    without one have `links: []`.
  * `match2opponents[i]` has `name`, `score`, `status` ("S" = a played score); `match2games[]` has one entry per map.
  * Identity: `objectname` (<pageid>_<match2id>) is the row key; (`match2bracketid`, `match2id`) is unique too. No
    duplicates appeared in the fetch. `dedupe` still guards against the two ways they could: the same bracket/match
    twice, and one FACEIT id claimed by two records.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from .attribution import page_url

FACEIT_ID = re.compile(r"1-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PLACEHOLDER_NAMES = frozenset({"", "tbd", "tba", "bye", "n/a"})


@dataclass(frozen=True)
class LPGame:
    map: Optional[str]
    mode: Optional[str]
    winner: int                 # 1, 2, or 0
    scores: tuple[Any, ...]
    # (side, hero) per ban, as extradata spells it (team1ban1 is the hero team 1 banned); banstart is the side that
    # banned first. Empty before 2025, when there were no bans.
    bans: tuple[tuple[int, str], ...] = ()
    banstart: Optional[int] = None


_BAN_KEY = re.compile(r"^team([12])ban\d+$")


def bans_of(game: dict[str, Any]) -> tuple[tuple[int, str], ...]:
    """A game's bans from its extradata: every non-empty teamNbanK, as (N, hero), in key order."""
    ex = game.get("extradata") or {}
    out = []
    for k in sorted(ex):
        m = _BAN_KEY.match(k)
        if m and isinstance(ex[k], str) and ex[k].strip():
            out.append((int(m.group(1)), ex[k].strip()))
    return tuple(out)


@dataclass(frozen=True)
class LPPlayer:
    """One name on a Liquipedia line-up. `page` is the player's page title and the anchor an identity hangs on."""
    page: str
    handle: str
    real_name: Optional[str] = None
    nationality: Optional[str] = None


def parse_player(name: Optional[str], displayname: Optional[str], flag: Optional[str] = None) -> Optional[LPPlayer]:
    """`name` is page-style ("HYEON_(Kim_Seong-hyeon)", "Quartz"); `displayname` is the handle shown.

    The handle is the display name, else the page title before any "_(...)"; the real name is the parenthetical,
    underscores read as spaces. Both are kept so both are searchable. A parenthetical ending in "player" is
    Liquipedia's disambiguator between two players of one handle ("Haven_(American_player)"), not a name: read as one,
    "American player" resolved to five players.
    """
    page = (name or "").strip()
    if not page:
        return None
    base, real = page, None
    if "_(" in page and page.endswith(")"):
        base, real = page[:page.index("_(")], page[page.index("_(") + 2:-1].replace("_", " ").strip() or None
        if real and real.lower().split()[-1] == "player":
            real = None
    handle = (displayname or "").strip() or base.replace("_", " ").strip()
    return LPPlayer(page=page, handle=handle, real_name=real, nationality=(flag or "").strip() or None)


@dataclass(frozen=True)
class LPMatch:
    objectname: str
    raw_id: int
    match2id: str
    bracket_id: str
    pagename: str
    page_url: str
    parent: Optional[str]
    region: Optional[str]
    played_at: datetime
    best_of: Optional[int]
    finished: bool
    winner: int
    walkover: str
    team1: str
    team2: str
    score1: Optional[int]
    score2: Optional[int]
    status1: str
    status2: str
    section: Optional[str]
    faceit_match_id: Optional[str]
    games: tuple[LPGame, ...] = ()
    placeholder: bool = False
    notes: tuple[str, ...] = field(default=())
    # Stage 3: who Liquipedia says played, per side, and the team's page/template (the team-side anchors).
    players1: tuple[LPPlayer, ...] = ()
    players2: tuple[LPPlayer, ...] = ()
    team1_template: Optional[str] = None
    team2_template: Optional[str] = None
    team1_page: Optional[str] = None
    team2_page: Optional[str] = None

    @property
    def n_games(self) -> int:
        return len(self.games)


def region_of(pagename: str) -> str:
    """The competition region a page belongs to. na/emea are region-locked; anything else is just a label.

    2024 pages spell North America out (`.../2024/North_America/Stage_1`); 2025 onward abbreviate it (`.../2025/NA/...`).
    Missing the long form once made every 2024 NA record 'other' and so cross-region against FACEIT's 'na'."""
    parts = {p.upper().replace(" ", "_") for p in pagename.split("/")}
    # an international event (Stage 4, and Dreamhack Dallas): its own bucket, so a name that is two teams in NA and
    # EMEA can be decided for the events separately, from each event's qualifier
    if parts.intersection(("WORLD_FINALS", "MIDSEASON_CHAMPIONSHIP", "CHAMPIONS_CLASH", "MAJOR")) or "ESPORTS_WORLD_CUP" in parts:
        return "international"
    for names, label in ((("NA", "NORTH_AMERICA"), "na"), (("EMEA",), "emea"), (("KOREA",), "korea"),
                         (("CHINA",), "china"), (("JAPAN",), "japan"), (("PACIFIC",), "pacific"),
                         # last: the Asia main events and wild cards. Korea's own pages sit under Asia too
                         # (`.../2025/Asia/Stage_1/Korea`), and are the league's
                         (("ASIA",), "asia")):
        if parts.intersection(names):
            return label
    return "other"


def _not_played(game: dict[str, Any]) -> bool:
    return (game.get("status") == "notplayed" or game.get("resulttype") == "np") and not game.get("scores") \
        and str(game.get("winner") or "") not in ("1", "2")


def faceit_id_of(links: Any) -> Optional[str]:
    """The FACEIT match id in a record's `links`, from whatever shape it arrives in (dict of name -> URL, or a list)."""
    m = FACEIT_ID.search(json.dumps(links, ensure_ascii=False)) if links else None
    return m.group(0) if m else None


def _int(v: Any) -> Optional[int]:
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _played_at(row: dict[str, Any]) -> Optional[datetime]:
    """UTC. The epoch in extradata is authoritative (it matched `date` exactly); `date` is the fallback. None when
    Liquipedia gives no date: a bracket slot not yet scheduled carries `date` 0000-01-01 and epoch -62167219200 (year 0,
    which no datetime holds); the 2026 Stage 3 playoff brackets did, and reading it as a date stopped every run."""
    ts = (row.get("extradata") or {}).get("timestamp")
    if isinstance(ts, (int, float)) and ts > 0:
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    date = str(row.get("date") or "")
    if not date or date.startswith("0000-"):
        return None
    return datetime.strptime(date, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def parse_row(row: dict[str, Any], raw_id: int, wiki: str = "overwatch") -> Optional[LPMatch]:
    """One record, or None when it is not a two-team match at all."""
    opp = row.get("match2opponents") or []
    if len(opp) != 2:
        return None
    o1, o2 = opp
    notes: list[str] = []
    placeholder = any((o.get("name") or "").strip().lower() in PLACEHOLDER_NAMES or (o.get("type") not in (None, "team"))
                      for o in opp)
    winner = _int(row.get("winner")) or 0
    # a series decided early still lists its remaining map slots, marked not played (status 'notplayed', resulttype
    # 'np', no scores, no winner): 143 of them across 81 2024 records. Counted as games they inflate n_games (which
    # hides a FACEIT phantom beyond the real count) and would be enriched as 0-0 draws nobody played. A real draw is
    # resulttype 'draw' with its scores, and stays.
    games = tuple(LPGame(g.get("map"), g.get("mode"), _int(g.get("winner")) or 0, tuple(g.get("scores") or ()),
                         bans_of(g), _int((g.get("extradata") or {}).get("banstart")))
                  for g in (row.get("match2games") or [])
                  if (g.get("map") or g.get("scores")) and not _not_played(g))
    faceit = faceit_id_of(row.get("links"))
    if row.get("links") and not faceit and "faceit" in json.dumps(row["links"]).lower():
        notes.append("links mention FACEIT but hold no match id")

    def players_of(o: dict[str, Any]) -> tuple[LPPlayer, ...]:
        named = (parse_player(p.get("name"), p.get("displayname"), p.get("flag"))
                 for p in o.get("match2players") or [] if isinstance(p, dict))
        return tuple(p for p in named if p)

    def template_of(o: dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
        tt = o.get("teamtemplate") if isinstance(o.get("teamtemplate"), dict) else {}
        return ((tt.get("template") or o.get("template") or "").strip() or None,
                (tt.get("page") or "").strip().replace(" ", "_") or None)

    def score_of(o: dict[str, Any]) -> Optional[int]:
        return _int(o.get("score")) if o.get("status") in (None, "", "S") else None      # "S": a played score

    t1, pg1 = template_of(o1)
    t2, pg2 = template_of(o2)
    played_at = _played_at(row)
    if played_at is None:
        # an undated slot is not a match yet: Liquipedia dates it when it is scheduled, and the page is re-requested
        # while any slot on it is unfinished (Store.unfinished reads the raw rows), so it is parsed then. A FINISHED
        # record between two real teams with no date would be a played series we cannot place: that stops the run,
        # by name, rather than vanish.
        if placeholder or not row.get("finished"):
            return None
        raise ValueError(f"Liquipedia record {row['objectname']} ({row['pagename']}) is finished but has no date")
    return LPMatch(
        objectname=row["objectname"], raw_id=raw_id, match2id=row["match2id"], bracket_id=row["match2bracketid"],
        pagename=row["pagename"], page_url=page_url(row["pagename"], wiki), parent=row.get("parent"),
        region=region_of(row["pagename"]), played_at=played_at, best_of=_int(row.get("bestof")),
        finished=bool(row.get("finished")), winner=winner, walkover=row.get("walkover") or "",
        team1=(o1.get("name") or "").strip(), team2=(o2.get("name") or "").strip(),
        score1=score_of(o1), score2=score_of(o2),
        status1=o1.get("status") or "", status2=o2.get("status") or "", section=(row.get("section") or None),
        faceit_match_id=faceit, games=games, placeholder=placeholder, notes=tuple(notes),
        players1=players_of(o1), players2=players_of(o2), team1_template=t1, team2_template=t2,
        team1_page=pg1, team2_page=pg2)


@dataclass
class Duplicates:
    same_match: list[tuple[LPMatch, LPMatch]] = field(default_factory=list)      # one (bracket, match2id) twice: dropped
    same_faceit_id: list[list[LPMatch]] = field(default_factory=list)            # one FACEIT id on several records: kept, flagged


def parse_rows(rows: Iterable[dict[str, Any]], raw_id: int, wiki: str = "overwatch") -> list[LPMatch]:
    return [m for m in (parse_row(r, raw_id, wiki) for r in rows) if m is not None]


def dedupe(matches: Iterable[LPMatch]) -> tuple[list[LPMatch], Duplicates]:
    """Drop a record repeated under the same (bracket, match2id), keeping the one with the most games; flag - but keep -
    records that share a FACEIT id, because those are a data conflict for a person to look at, not a repeat."""
    dups = Duplicates()
    kept: dict[tuple[str, str], LPMatch] = {}
    for m in matches:
        key = (m.bracket_id, m.match2id)
        old = kept.setdefault(key, m)
        if old is not m:
            kept[key], drop = (m, old) if (m.n_games, m.finished) > (old.n_games, old.finished) else (old, m)
            dups.same_match.append((kept[key], drop))
    out = list(kept.values())
    by_id: dict[str, list[LPMatch]] = {}
    for m in out:
        if m.faceit_match_id:
            by_id.setdefault(m.faceit_match_id, []).append(m)
    dups.same_faceit_id = [v for v in by_id.values() if len(v) > 1]
    return out, dups
