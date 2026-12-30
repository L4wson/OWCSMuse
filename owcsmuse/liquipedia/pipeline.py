"""Run a reconciliation from what is already stored: no request to Liquipedia is made anywhere in this module.

  raw_payloads (source='liquipedia', the responses the coverage ledger points at)
     -> parse + dedupe -> propose team names -> match in tiers -> store liquipedia_matches / liquipedia_links -> report
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import psycopg
from psycopg.types.json import Jsonb

from ..resolve import fold
from ..scope import decided_now, write_decisions
from . import corrections
from .matches import Duplicates, LPMatch, dedupe, parse_rows
from .model import FaceitSide, Resolve, load_faceit_no_result, load_faceit_side
from .reconcile import DEFAULT_WINDOW, EXACT, Link, Result, Window, reconcile
from .teams import DEFAULT_TEAM_MAP_PATH, TeamMap, TeamProposal, TeamWindows, make_resolver, propose

DEFAULT_LINK_DECISIONS_PATH = "scope/liquipedia_link_decisions.json"
DEFAULT_MAP_PATH = "scope/liquipedia_map.json"


class LinkDecisions:
    """A reviewer's word on ambiguous matches. Same gate, same shape as the org and scope decision files."""

    def __init__(self, path: str | Path = DEFAULT_LINK_DECISIONS_PATH) -> None:
        self.path = Path(path)
        self.data: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            self.data = dict(json.loads(self.path.read_text(encoding="utf-8")).get("decisions") or {})

    def set(self, lp_objectname: str, faceit_match_id: Optional[str], note: Optional[str] = None) -> dict[str, Any]:
        d = {"faceit_match_id": faceit_match_id, "note": note,
             "decided_at": decided_now()}
        self.data[lp_objectname] = {k: v for k, v in d.items() if v is not None or k == "faceit_match_id"}
        return self.data[lp_objectname]

    def save(self) -> Path:
        doc = {"note": ("Reviewed decisions on Liquipedia matches the reconciler could not link on its own. Keys are "
                        "Liquipedia objectnames, or `faceit:<match id>` for the one record that names that FACEIT id "
                        "(an exact id whose records disagree); faceit_match_id names the FACEIT match it is, or is "
                        "null when there is none. Edit by hand or with `python -m owcsmuse liquipedia links decide`."),
               "decisions": dict(sorted(self.data.items()))}
        return write_decisions(self.path, doc)


@dataclass
class Run:
    result: Result
    lps: list[LPMatch]
    faceit: list[FaceitSide]
    proposals: list[TeamProposal]
    duplicates: Duplicates
    raw_ids: list[int]
    comps_of_page: dict[str, set[str]]
    page_names: dict[str, str]                     # pagename -> FACEIT competition name it is mapped to
    time_offsets: list[float] = field(default_factory=list)      # exact pairs: FACEIT time minus Liquipedia time, minutes
    use_proposals: bool = True
    bye_times: dict[str, list[datetime]] = field(default_factory=dict)   # competition -> when its bracket byes were created

    def linked(self, state: str) -> list[tuple[LPMatch, FaceitSide, Link]]:
        """The settled links to FACEIT series in this ingest state: exact, or ambiguous and confirmed by a person;
        never a provisional or disagreeing pair."""
        by_id = {f.match_id: f for f in self.faceit}
        return [(lk.lp, by_id[lk.faceit_id], lk) for lk in self.result.links
                if lk.settled and lk.faceit_id in by_id and by_id[lk.faceit_id].state == state]

    def alignment(self) -> dict[str, Any]:
        v = sorted(self.time_offsets)
        if not v:
            return {}
        w = self.result.window
        return {"pairs": len(v), "median_min": round(statistics.median(v)), "p05_min": round(v[int(len(v) * .05)]),
                "p95_min": round(v[min(len(v) - 1, int(len(v) * .95))]), "min": round(v[0]), "max": round(v[-1]),
                "inside_window": sum(1 for x in v if -w.before_min <= x <= w.after_min)}


def load_map(path: str = DEFAULT_MAP_PATH, events_path: Optional[str] = None) -> tuple[dict[str, set[str]], dict[str, str]]:
    pages = json.loads(Path(path).read_text(encoding="utf-8"))["pages"]
    comps: dict[str, set[str]] = {}
    names: dict[str, str] = {}
    for cid, e in pages.items():
        page = e["page"].replace(" ", "_")
        comps.setdefault(page, set()).add(cid)
        names[page] = e["name"]
    # Stage 4: pages of events with no FACEIT competition, under their `lp:` championship (scope/liquipedia_events.json)
    from .events import event_comps
    ev_comps, ev_names = event_comps(events_path)
    for page, cids in ev_comps.items():
        comps.setdefault(page, set()).update(cids)
        names.setdefault(page, ev_names[page])
    return comps, names


def load_team_windows(conn: psycopg.Connection) -> TeamWindows:
    """team id -> [(valid_from, valid_to, org_id)] from team_orgs, so a name decided to a team id keys like the facts."""
    out: dict[str, list] = {}
    with conn.cursor() as cur:
        cur.execute("""SELECT team_id, org_id, CASE WHEN valid_from = '-infinity' THEN NULL ELSE valid_from END AS lo,
                              CASE WHEN valid_to = 'infinity' THEN NULL ELSE valid_to END AS hi FROM team_orgs""")
        for r in cur.fetchall():
            out.setdefault(r["team_id"], []).append((r["lo"], r["hi"], r["org_id"]))
    conn.commit()
    return out


def run_resolver(conn: psycopg.Connection, run: Run, team_map_path: str) -> Resolve:
    """The resolver a stored run is read with: the reviewed team map, then the run's own strong proposals."""
    return make_resolver(TeamMap(team_map_path), {p.key: p for p in run.proposals}, use_proposals=True,
                         team_windows=load_team_windows(conn))


def stored_match_rows(conn: psycopg.Connection, field_name: str = "pagename") -> tuple[list[dict[str, Any]], list[int]]:
    """Every record of the responses the coverage ledger says hold the planned pages (never the probes).

    A page re-fetched because it had unfinished matches is held by its newest response only, but an older response
    that also held other pages is still in the ledger for them: its copy of the re-fetched page's records is stale
    and is not read."""
    with conn.cursor() as cur:
        cur.execute("SELECT value, raw_ids FROM liquipedia_coverage WHERE endpoint = 'match' AND field = %s",
                    (field_name,))
        current = {r["value"]: set(r["raw_ids"] or []) for r in cur.fetchall()}
        ids = sorted({i for v in current.values() for i in v})
        rows: list[dict[str, Any]] = []
        for rid in ids:
            cur.execute("SELECT payload FROM raw_payloads WHERE id = %s AND source = 'liquipedia'", (rid,))
            for r in (cur.fetchone()["payload"] or {}).get("result") or []:
                page = str(r.get(field_name) or "").replace(" ", "_")
                if page in current and rid not in current[page]:
                    continue
                rows.append({"_raw_id": rid, **r})      # each record remembers the response it came from
    conn.commit()
    return rows, ids


def run_reconciliation(conn: psycopg.Connection, *, team_map_path: str = DEFAULT_TEAM_MAP_PATH,
                       decisions_path: str = DEFAULT_LINK_DECISIONS_PATH, map_path: str = DEFAULT_MAP_PATH,
                       window: Window = DEFAULT_WINDOW, use_proposals: bool = True, wiki: str = "overwatch",
                       events_path: Optional[str] = None, corrections_path: str = corrections.CORRECTIONS_PATH) -> Run:
    rows, raw_ids = stored_match_rows(conn)
    if not rows:
        raise RuntimeError("no stored Liquipedia match responses: the Stage 1 fetch has not been run "
                           "(`liquipedia run --execute`), and this command never sends a request itself")
    lps, dups = dedupe(m for r in rows for m in parse_rows([r], r["_raw_id"], wiki))
    lps = corrections.apply(lps, corrections.load_file(corrections_path))
    comps_of_page, page_names = load_map(map_path, events_path)
    cids = sorted({c for cs in comps_of_page.values() for c in cs})
    faceit = load_faceit_side(conn, cids)
    by_id = {f.match_id: f for f in faceit}

    decided = TeamMap(team_map_path)
    pairs = [(lp, by_id[lp.faceit_match_id]) for lp in lps if lp.faceit_match_id in by_id and not lp.placeholder]
    fnames: dict[str, set[str]] = {}
    org_regions: dict[str, set[str]] = {}
    for f in faceit:
        for n, o in ((f.name1, f.org1), (f.name2, f.org2)):
            if o:
                fnames.setdefault(fold(n), set()).add(o)
                if f.region:
                    org_regions.setdefault(o, set()).add(f.region)
    proposals = propose(pairs, [n for lp in lps for n in (lp.team1, lp.team2)], decided, fnames, org_regions)
    resolver = make_resolver(decided, {p.key: p for p in proposals}, use_proposals, load_team_windows(conn))
    no_result = load_faceit_no_result(conn, cids)
    result = reconcile(lps, faceit, resolver, comps_of_page, window, LinkDecisions(decisions_path).data, no_result)
    run = Run(result, lps, faceit, proposals, dups, raw_ids, comps_of_page, page_names, use_proposals=use_proposals)
    with conn.cursor() as cur:
        cur.execute("""SELECT championship_id, coalesce(started_at, finished_at, scheduled_at) AS t FROM matches
                        WHERE ingest_state = 'skipped' AND ingest_error LIKE 'bye:%%' AND championship_id = ANY(%s)""", (cids,))
        for r in cur.fetchall():
            if r["t"]:
                run.bye_times.setdefault(r["championship_id"], []).append(r["t"])
    conn.commit()
    run.time_offsets = [(by_id[lk.faceit_id].time - lk.lp.played_at).total_seconds() / 60
                        for lk in result.links if lk.tier == EXACT and lk.faceit_id and by_id[lk.faceit_id].time]
    return run


def store_run(conn: psycopg.Connection, run: Run) -> dict[str, int]:
    """Replace liquipedia_matches / liquipedia_links with this run's. Idempotent; reviewer decisions come from the file."""
    from .. import heroes, names
    from .enrich import _round_scores

    comp_by_page = {p: sorted(c)[0] for p, c in run.comps_of_page.items()}
    # FACEIT's spelling of each map and mode (048), read before the rebuild below
    canon = names.load(conn, [(g.map, g.mode) for m in run.lps for g in m.games])
    hero_list = heroes.from_db(conn)   # each hero's canonical spelling (049)
    with conn.cursor() as cur:
        cur.execute("DELETE FROM liquipedia_links")
        cur.execute("DELETE FROM liquipedia_matches")
        for m in run.lps:
            cur.execute(
                """INSERT INTO liquipedia_matches
                     (objectname, raw_id, match2id, bracket_id, pagename, page_url, region, championship_id, played_at,
                      best_of, finished, winner, walkover, team1_name, team2_name, score1, score2, status1, status2,
                      section, faceit_match_id, n_games, placeholder,
                      team1_template, team2_template, team1_page, team2_page)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (m.objectname, m.raw_id, m.match2id, m.bracket_id, m.pagename, m.page_url, m.region,
                 comp_by_page.get(m.pagename), m.played_at, m.best_of, m.finished, m.winner, m.walkover, m.team1,
                 m.team2, m.score1, m.score2, m.status1, m.status2, m.section, m.faceit_match_id, m.n_games,
                 m.placeholder, m.team1_template, m.team2_template, m.team1_page, m.team2_page))
            # its played games (041): what a Liquipedia-only series' map-grain answers read. Scored as Stage 2 scores
            # them (enrich._round_scores: Push as a win indicator); a slot marked not played was never parsed as a game
            for i, game in enumerate(m.games, start=1):
                s1, s2 = _round_scores(game)
                cur.execute("""INSERT INTO liquipedia_rounds (lp_objectname, round_number, map_name, game_mode, score1,
                                                              score2, winner) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                            (m.objectname, i, canon.map(game.map), canon.game_mode(game.map, game.mode), s1, s2,
                             game.winner if game.winner in (1, 2) else 0))
                # its bans (049), one hero per team, in the hero list's spelling; the same hero twice for one side
                # of one map is one ban
                for side, hero in dict.fromkeys(game.bans):
                    cur.execute("""INSERT INTO liquipedia_bans (lp_objectname, round_number, side, hero, banned_first)
                                   VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                                (m.objectname, i, side, hero_list.canonical(hero),
                                 None if game.banstart not in (1, 2) else game.banstart == side))
            # the line-ups, a parsed copy like the match itself (rebuilt from raw_payloads on every run)
            for side, players in ((1, m.players1), (2, m.players2)):
                for pl in players:      # a page listed twice for a side is one player: its first entry
                    cur.execute(
                        """INSERT INTO liquipedia_match_players (lp_objectname, side, page, handle, real_name, nationality)
                           VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                        (m.objectname, side, pl.page, pl.handle, pl.real_name, pl.nationality))
        for lk in run.result.links:
            cur.execute(
                """INSERT INTO liquipedia_links
                     (lp_objectname, faceit_match_id, tier, basis, provisional, decision, candidates, evidence, disagreements)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (lk.lp.objectname, lk.faceit_id, lk.tier, lk.basis, lk.provisional, lk.decision, Jsonb(lk.candidates),
                 Jsonb(lk.evidence), Jsonb(lk.disagreements)))
    conn.commit()
    return {"liquipedia_matches": len(run.lps), "liquipedia_links": len(run.result.links)}


def summary(run: Run) -> dict[str, Any]:
    tiers = Counter(lk.tier for lk in run.result.links)
    return {"liquipedia_records": len(run.lps), "placeholders_excluded": len(run.result.placeholders),
            "faceit_series_in_these_competitions": len(run.faceit), "tiers": dict(tiers),
            "provisional_links": sum(1 for lk in run.result.links if lk.provisional and lk.faceit_id),
            "faceit_without_liquipedia": len(run.result.faceit_unlinked),
            "linked_pairs_that_disagree": sum(1 for lk in run.result.links if lk.faceit_id and lk.disagreements),
            "region_rejections": len(run.result.region_rejections),
            "duplicate_records_dropped": len(run.duplicates.same_match),
            "faceit_ids_claimed_twice": len(run.duplicates.same_faceit_id), "time_alignment": run.alignment(),
            "raw_payload_ids": run.raw_ids}
