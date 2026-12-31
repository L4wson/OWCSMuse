"""Collect the approved events' pages and write them to the lan_* tables (migrations 060, 062).

`collect` reads each event page and every match page on it that has teams filled in; `load` writes them in one
transaction, replacing what the event held before. A page that does not parse stops the load, and nothing is written.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Collection, Optional

import psycopg

from .. import heroes, names
from ..liquipedia.events import championship_id
from . import parser
from .client import LanClient

EVENTS_PATH = Path("scope") / "lan_events.json"
ROOT = Path(__file__).resolve().parent.parent.parent


def rooted(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() or p.exists() else ROOT / p


EVENT_TYPES = ("lan", "online")


def load_events_file(path: str | Path = EVENTS_PATH) -> dict[str, str]:
    """{tournament slug: the `lp:` championship it is}."""
    doc = json.loads(rooted(path).read_text(encoding="utf-8"))
    return {slug: championship_id(e["liquipedia_root"]) for slug, e in doc["events"].items()}


def _phase_championship(slug: str, phase: str, spec: dict[str, Any]) -> str:
    if ("championship_id" in spec) == ("liquipedia_root" in spec):
        raise ValueError(f"{slug}, phase {phase!r}: give a championship_id or a liquipedia_root, not both or neither")
    return spec["championship_id"] if "championship_id" in spec else championship_id(spec["liquipedia_root"])


def load_event_settings(path: str | Path = EVENTS_PATH) -> dict[str, dict[str, Any]]:
    """{tournament slug: {"event_type": 'lan' | 'online', "phases": {phase: championship} or None}}.

    An event is a LAN unless it says otherwise. `phases` is for a page that holds more than one championship (an online
    stage's regular season and playoffs): every match's phase must then be named, so a page that adds a phase stops
    the load instead of filing its matches under the wrong championship.
    """
    doc = json.loads(rooted(path).read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}
    for slug, e in doc["events"].items():
        kind = e.get("event_type", "lan")
        if kind not in EVENT_TYPES:
            raise ValueError(f"{slug}: event_type {kind!r} is not one of {EVENT_TYPES}")
        phases = e.get("phases")
        out[slug] = {"event_type": kind,
                     "phases": {ph: _phase_championship(slug, ph, spec) for ph, spec in phases.items()} if phases else None}
    return out


def left_out(path: str | Path = EVENTS_PATH) -> set[str]:
    """Match slugs an event page lists that are no part of the event (a showmatch): never fetched, never loaded."""
    doc = json.loads(rooted(path).read_text(encoding="utf-8"))
    return {m for e in doc["events"].values() for m in e.get("left_out") or ()}


def collect(client: LanClient, slug: str, refresh: bool = False,
            skip: Collection[str] = ()) -> tuple[parser.Event, list[parser.Match]]:
    event = parser.parse_event(client.page(f"/tournaments/{slug}", refresh))
    return event, [parser.parse_match(client.page(f"/matches/{m.slug}", refresh), m.slug, event)
                   for m in event.matches if m.played and m.slug not in skip]


def check_settings(event: parser.Event, matches: list[parser.Match], event_type: str,
                   phases: Optional[dict[str, str]]) -> None:
    """Raise ValueError when the event's settings do not fit its pages: run for every event before any is loaded."""
    if event_type not in EVENT_TYPES:
        raise ValueError(f"{event.slug}: event_type {event_type!r} is not one of {EVENT_TYPES}")
    if phases is not None:
        unnamed = sorted({m.phase for m in matches} - set(phases))
        if unnamed:
            raise ValueError(f"{event.slug}: phase(s) {unnamed} are in no entry of the event's phases; name them in "
                             "scope/lan_events.json before loading")


def load(conn: psycopg.Connection, event: parser.Event, matches: list[parser.Match], championship: str,
         hero_list: Optional[heroes.HeroList] = None, *, event_type: str = "lan",
         phases: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """Replace everything stored for this event. Links are untouched: they belong to the ids, not to a page.

    `phases` ({phase: championship}, from load_event_settings) files each match under its phase's championship; a match
    whose phase is the event's own championship keeps NULL, which reads as the event's.
    """
    hero_list = hero_list or heroes.load_file()
    canon = names.load(conn)
    check_settings(event, matches, event_type, phases)
    counts = {"matches": len(matches), "maps": 0, "bans": 0, "player_maps": 0}
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("DELETE FROM lan_events WHERE event_id = %s OR slug = %s", (event.event_id, event.slug))
        cur.execute("""INSERT INTO lan_events (event_id, slug, name, championship_id, event_type, starts_on, ends_on)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (event.event_id, event.slug, event.name, championship, event_type, event.starts_on, event.ends_on))
        for m in matches:
            own = phases.get(m.phase) if phases is not None else None
            for t in (m.team1, m.team2):
                cur.execute("""INSERT INTO lan_teams (team_id, name) VALUES (%s, %s)
                               ON CONFLICT (team_id) DO UPDATE SET name = EXCLUDED.name""", (t.team_id, t.name))
            cur.execute("""INSERT INTO lan_matches (match_id, event_id, slug, phase, team1_id, team2_id, score1, score2,
                                                     starts_at, starts_at_stated, event_type, championship_id)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (m.match_id, event.event_id, m.slug, m.phase, m.team1.team_id, m.team2.team_id, m.score1, m.score2,
                         m.starts_at, m.starts_at_stated, event_type, own if own != championship else None))
            for r in m.maps:
                at = (m.match_id, r.round_number)
                cur.execute("""INSERT INTO lan_maps (match_id, round_number, map_index, map_name, game_mode, score1, score2, winner)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                            (*at, r.map_index, canon.map(r.map_name), canon.mode(r.game_mode), r.score1, r.score2, r.winner))
                for b in r.bans:
                    cur.execute("INSERT INTO lan_bans (match_id, round_number, side, hero) VALUES (%s, %s, %s, %s)",
                                (*at, b.side, hero_list.canonical(b.hero)))
                for x in r.players:
                    p = x.person
                    cur.execute("""INSERT INTO lan_players (player_id, alias, real_name, nationality) VALUES (%s, %s, %s, %s)
                                   ON CONFLICT (player_id) DO UPDATE SET alias = EXCLUDED.alias,
                                       real_name = EXCLUDED.real_name, nationality = EXCLUDED.nationality""",
                                (p.player_id, p.alias, p.real_name, p.nationality))
                    cur.execute("""INSERT INTO lan_player_maps (match_id, round_number, player_id, side, role, eliminations,
                                       assists, deaths, damage_dealt, healing_done, damage_mitigated)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                                (*at, p.player_id, x.side, x.role and x.role.capitalize(), x.eliminations, x.assists, x.deaths,
                                 x.damage_dealt, x.healing_done, x.damage_mitigated))
                counts["maps"] += 1
                counts["bans"] += len(r.bans)
                counts["player_maps"] += len(r.players)
    conn.commit()
    return {"event": event.name, "listed_without_teams": sum(not r.played for r in event.matches), **counts}
