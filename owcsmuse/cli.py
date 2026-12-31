"""Command line entry point: `python -m owcsmuse <command>`."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import psycopg

from . import __version__, staleness
from .aggregates import MATERIALIZED_VIEWS, available_stats, refresh, stat_coverage_summary, stat_leaderboard
from .collector import Collector
from .config import Settings, load_settings
from .consistency import CHECKS, render_text as render_checks, run_checks
from .limitations import LIMITATIONS, render_text as render_limitations
from .db import RawPayloadStore, connect, migrate
from .discovery import (
    DEFAULT_SEARCH_NAMES,
    discover,
    read_manifest,
    reclassify_manifest,
    write_manifest,
    write_report,
)
from .faceit.client import FaceitClient
from .log import configure_logging
from .parsers.championships import OWCS_PATTERN
from .resolve import MIN_SCORE, resolve
from .aliases import DEFAULT_ALIAS_DECISIONS_PATH, AliasDecisions, list_aliases, load_decisions as load_alias_decisions
from .liquipedia import competition_names as comp_names
from .liquipedia import identity as lp_identity
from .orgs import (DEFAULT_ORG_DECISIONS_PATH, DEFAULT_ORG_REPORT_PATH, OrgDecisions,
                   load_decisions as load_org_decisions, propose as propose_orgs,
                   render_report as render_org_report, unmapped_teams)
from .scope import DEFAULT_DECISIONS_PATH, REGIONS, TIERS, Decisions

DEFAULT_REPORT_PATH = "scope/classification_report.md"


def _safe_stdout() -> None:
    """A cp1252 console cannot encode every FACEIT nickname; never crash on output."""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _db(settings: Settings) -> psycopg.Connection:
    return connect(settings.database_url, schema=settings.db_schema)


def _raw_db(settings: Settings) -> psycopg.Connection:
    """The connection raw payloads are stored on: autocommit, so a response is kept whatever the parse then does."""
    return connect(settings.database_url, autocommit=True, schema=settings.db_schema)


def _write(path: str, text: str) -> str:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return str(out)


def _client(settings: Settings, raw_conn=None) -> FaceitClient:
    sink = RawPayloadStore(raw_conn) if raw_conn is not None else None
    return FaceitClient(settings, sink=sink)


def cmd_migrate(args: argparse.Namespace, settings: Settings) -> int:
    with _db(settings) as conn:
        applied = migrate(conn, settings.migrations_dir, settings.db_schema)
        # Reviewed OWCS competition names are data, not schema: keep them in step on every deploy. Only decided
        # names are written; with no decisions file this is a no-op.
        try:
            names = comp_names.load(conn, comp_names.CompetitionDecisions(comp_names.DEFAULT_DECISIONS_PATH))
        except FileNotFoundError:
            names = "skipped: scope/ files not found from this working directory; run `competitions load`"
        # the hero list (049) is reference data the same way: every deploy carries the reviewed file
        from . import heroes
        try:
            hero_list = heroes.load(conn)
        except FileNotFoundError:
            hero_list = "skipped: scope/heroes.json not found from this working directory; run `heroes load`"
    _print({"applied": applied, "competition_names": names, "heroes": hero_list})
    return 0


def cmd_heroes(args: argparse.Namespace, settings: Settings) -> int:
    from . import heroes
    with _db(settings) as conn:
        _print(heroes.load(conn, args.heroes))
    return 0


def cmd_groups(args: argparse.Namespace, settings: Settings) -> int:
    from . import groups
    with _db(settings) as conn:
        _print(groups.load(conn, args.groups))
    return 0


def cmd_discover(args: argparse.Namespace, settings: Settings) -> int:
    pattern = re.compile(args.pattern, re.IGNORECASE) if args.pattern else OWCS_PATTERN
    names = args.name or list(DEFAULT_SEARCH_NAMES)
    raw_conn = None if args.no_db else _raw_db(settings)
    decisions = Decisions(args.decisions)
    try:
        with _client(settings, raw_conn) as client:
            manifest = discover(client, names, args.organizer_id or (), pattern, args.game, decisions)
    finally:
        if raw_conn is not None:
            raw_conn.close()
    path = write_manifest(manifest, args.out)
    report = write_report(manifest, args.report)
    _print(_scope_summary(manifest, path, report))
    return 0


def _scope_summary(manifest: dict[str, Any], manifest_path: Any, report_path: Any) -> dict[str, Any]:
    champs = manifest["championships"]
    return {
        "manifest": str(manifest_path),
        "report": str(report_path),
        "organizers": manifest.get("organizers"),
        "championships": len(champs),
        "included": sum(1 for c in champs if c["include"]),
        "manual_decisions": sum(1 for c in champs if c.get("decision_source") == "manual"),
        "by_region_tier": dict(sorted(Counter(f"{c.get('scope_region')}/{c.get('tier')}" for c in champs).items())),
        "included_names": sorted(c["name"] for c in champs if c["include"]),
    }


def cmd_classify(args: argparse.Namespace, settings: Settings) -> int:
    """Re-run classifier + decisions over an existing manifest (no network) and re-render the report."""
    manifest = read_manifest(args.manifest)
    reclassify_manifest(manifest, Decisions(args.decisions))
    path = write_manifest(manifest, args.manifest)
    report = write_report(manifest, args.report)
    _print(_scope_summary(manifest, path, report))
    return 0


def cmd_decide(args: argparse.Namespace, settings: Settings) -> int:
    """Record a reviewed decision for one championship in the decisions file."""
    decisions = Decisions(args.decisions)
    include = True if args.include else False if args.exclude else None
    champs = read_manifest(args.manifest)["championships"] if args.manifest else []
    name = next((c["name"] for c in champs if c["championship_id"] == args.championship_id), None)
    d = decisions.set(args.championship_id, region=args.region, tier=args.tier, include=include,
                      season=args.season, note=args.note, name=name)
    path = decisions.save()
    _print({"decisions_file": str(path), "championship_id": args.championship_id, "decision": d})
    return 0


def cmd_load_manifest(args: argparse.Namespace, settings: Settings) -> int:
    manifest = read_manifest(args.manifest)
    with _db(settings) as conn:
        out = Collector(conn, None, settings).load_manifest(manifest, accept_proposals=args.accept_proposals)
    _print(out)
    return 0


def cmd_check_listings(args: argparse.Namespace, settings: Settings) -> int:
    """Page the match listing of every included championship (read-only) and report sizes and truncation."""
    if args.manifest:
        champs = [c for c in read_manifest(args.manifest)["championships"] if c.get("include")]
        if args.championship:
            champs = [c for c in champs if c["championship_id"] in args.championship]
    else:
        with _db(settings) as conn:
            champs = Collector(conn, None, settings).included_championships(args.championship or None)
    rows = []
    with _client(settings, None) as client:
        for ch in champs:
            listing = client.list_championship_matches(ch["championship_id"], "all")
            rows.append({"championship_id": ch["championship_id"], "name": ch["name"], "matches": len(listing.items),
                         "pages": listing.pages, "truncated": listing.truncated})
    out = {"championships": len(rows), "truncated": [r for r in rows if r["truncated"]], "listings": rows}
    _print(out)
    return 1 if out["truncated"] else 0


def cmd_refresh(args: argparse.Namespace, settings: Settings) -> int:
    with _db(settings) as conn:
        timings = refresh(conn, args.view or None)
    _print({"refreshed": timings, "total_seconds": round(sum(timings.values()), 3)})
    return 0


def cmd_stats(args: argparse.Namespace, settings: Settings) -> int:
    with _db(settings) as conn:
        if args.stat:
            if args.leaderboard:
                out = stat_leaderboard(conn, args.stat, args.season, args.championship, args.min_maps, args.limit, args.order)
            else:
                out = stat_coverage_summary(conn, args.stat, args.season, args.championship)
        else:
            out = available_stats(conn, args.season, args.include_non_numeric)
    _print(out)
    return 0


def cmd_resolve(args: argparse.Namespace, settings: Settings) -> int:
    with _db(settings) as conn:
        cands = resolve(conn, args.query, args.type, args.limit, args.min_score if args.min_score is not None else MIN_SCORE)
    _print([c.as_dict() for c in cands])
    return 0


def _crawler(settings: Settings, with_client: bool, decisions_path: Optional[str] = None):
    from .crawl import Crawler

    raw_conn = _raw_db(settings)
    conn = _db(settings)
    client = _client(settings, raw_conn) if with_client else None
    decisions = Decisions(decisions_path or DEFAULT_DECISIONS_PATH)
    return conn, raw_conn, client, Crawler(conn, client, settings, RawPayloadStore(raw_conn), decisions)


def cmd_crawl(args: argparse.Namespace, settings: Settings) -> int:
    conn, raw_conn, client, crawler = _crawler(settings, with_client=args.crawl_cmd in ("seed", "run"), decisions_path=args.decisions)
    try:
        if args.crawl_cmd == "seed":
            out: dict[str, Any] = {}
            if args.from_rosters:
                out["from_rosters"] = crawler.seed_from_rosters()
            if args.player:
                out["explicit"] = crawler.seed_players(args.player)
            if args.file:
                with open(args.file, encoding="utf-8") as f:
                    ids = [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]
                out["file"] = crawler.seed_players(ids, "explicit")
            if args.team:
                out["team_search"] = crawler.seed_from_team_search(args.team)
            out["projection"] = crawler.projection()
            _print(out)
        elif args.crawl_cmd == "run":
            proj = crawler.projection()
            _print({"projection_before_run": proj})
            if args.dry_run:
                return 0
            stats = crawler.run(args.max_generations, args.max_players)
            _print({"run": stats.__dict__, "frontier_left": len(crawler.frontier()), "projection_next": crawler.projection()})
        elif args.crawl_cmd == "status":
            _print(crawler.status())
        elif args.crawl_cmd == "competitions":
            comps = crawler.competitions()
            written = _write(args.out, json.dumps(comps, indent=2, default=str, ensure_ascii=False) + "\n")
            _print({"written": written, "competitions": len(comps), "proposed_included": sum(1 for c in comps if c["include"]),
                    "names": [(c["name"], c["matches_seen"], c["include"]) for c in comps]})
    finally:
        if client:
            client.close()
        conn.close()
        raw_conn.close()
    return 0


_PLAN_EXIT = {"complete": 0, "budget": 0, "rate_limited": 3, "failed": 4}


def cmd_liquipedia(args: argparse.Namespace, settings: Settings) -> int:
    """Liquipedia via the LiquipediaDB API. Sends nothing unless OWCS_LIQUIPEDIA_ENABLED=1, and plans before it spends."""
    from .liquipedia import (LiquipediaClient, LiquipediaDisabled, LiquipediaError, LiquipediaRateLimited, PgStore,
                             requests_enabled, run_plan)
    from .liquipedia.stage1 import MATCH_ENDPOINT, PAGE_FIELD, VERIFY_PARAMS, describe_shape, stage1_plan

    raw_conn = _raw_db(settings)
    conn = _db(settings)
    key = settings.liquipedia_api_key.get_secret_value() if settings.liquipedia_api_key else None
    store = PgStore(raw_conn, settings.liquipedia_wiki)
    client = LiquipediaClient(key, store, base_url=settings.liquipedia_base_url, wiki=settings.liquipedia_wiki,
                              hourly_budget=settings.liquipedia_hourly_budget, min_interval=settings.liquipedia_min_interval)
    try:
        if args.lp_cmd == "status":
            blocked = client.blocked_until()
            with raw_conn.cursor() as cur:
                cur.execute("SELECT count(*) AS n FROM liquipedia_coverage")
                covered = cur.fetchone()["n"]
                cur.execute("SELECT count(*) AS n, min(fetched_at) AS first FROM raw_payloads WHERE source = 'liquipedia'")
                held = cur.fetchone()
            _print({"enabled": requests_enabled(),
                    "key_configured": bool(key), "budget": {k: str(v) if hasattr(v, "isoformat") else v
                                                            for k, v in client.budget_state().items()},
                    "blocked_by_429_until": blocked.isoformat(timespec="seconds") if blocked else None,
                    "responses_held": held["n"], "values_covered": covered})
            return 0
        if args.lp_cmd in ("reconcile", "teams", "links", "enrich"):
            return _cmd_liquipedia_reconcile(args, conn)
        if args.lp_cmd == "probe-limit":
            # ONE request: ask for 5000 rows of one small field and see how many come back.
            from .liquipedia.stage1 import LIMIT_PROBE_PARAMS
            got = client.get(MATCH_ENDPOINT, dict(LIMIT_PROBE_PARAMS))
            n = len(got.rows)
            _print({"from_cache": got.from_cache, "requested_limit": LIMIT_PROBE_PARAMS["limit"], "rows_returned": n,
                    "reading": ("the API honoured the whole request: the cap is at least %d" % n)
                    if n < LIMIT_PROBE_PARAMS["limit"] and n not in (100, 200, 250, 500, 1000, 2000)
                    else "returned exactly a round number below the request: that number is the cap", "first_row": got.rows[:1]})
            return 0
        if args.lp_cmd == "probe-pages":
            from .liquipedia.stage1 import probe_pages, project_page_probe
            extra = json.loads(Path(args.extra).read_text(encoding="utf-8")).get("pages", {}) if Path(args.extra).exists() else {}
            pages = args.pages or sorted({v["page"] for v in extra.values()})
            if not pages:
                print("no pages: pass some, or add them to scope/competition_pages.json", file=sys.stderr)
                return 2
            print(json.dumps(project_page_probe(pages, client.budget_state(), settings.liquipedia_page_limit),
                             indent=2, default=str), file=sys.stderr)
            if not args.execute:
                print("dry run: this is ONE request; pass --execute to send it", file=sys.stderr)
                return 0
            _print(probe_pages(client, pages, settings.liquipedia_page_limit))
            return 0
        if args.lp_cmd == "probe-subpages":
            from .liquipedia.events import probe_subpages, project_subpage_probe
            print(json.dumps(project_subpage_probe(args.roots, client.budget_state()), indent=2, default=str),
                  file=sys.stderr)
            if not args.execute:
                print("dry run: this is ONE request; pass --execute to send it", file=sys.stderr)
                return 0
            _print(probe_subpages(client, args.roots))
            return 0
        if args.lp_cmd == "events":
            from .liquipedia.events import load_championships
            _print(load_championships(conn, args.events))
            return 0
        if args.lp_cmd == "placements" and args.placements_cmd == "load":
            from .liquipedia.events import load_placements
            _print(load_placements(conn, args.events, settings.liquipedia_wiki))
            return 0
        if args.lp_cmd == "placements":
            from .liquipedia.events import placement_plan
            plan = placement_plan(store, limit=settings.liquipedia_page_limit, wiki=settings.liquipedia_wiki,
                                  budget=client.budget_state(), refresh=args.refresh, path=args.events)
            print(plan.render(), file=sys.stderr)
            if args.placements_cmd == "plan" or not args.execute:
                if args.placements_cmd == "run":
                    print("dry run: pass --execute to send these requests", file=sys.stderr)
                return 0
            result = run_plan(client, plan, max_requests=args.max_requests)
            _print(result.as_dict())
            return _PLAN_EXIT[result.outcome]
        if args.lp_cmd == "phantoms":
            from .liquipedia import phantoms as lp_phantoms
            from .liquipedia.pipeline import run_reconciliation
            with _db(settings) as conn:
                run = run_reconciliation(conn, team_map_path=args.team_map, use_proposals=True)
                rep = lp_phantoms.find(conn, run, args.team_map)
            Path(args.report).write_text(lp_phantoms.render(rep), encoding="utf-8")
            _print({"report": args.report, "linked_checked": rep.linked_checked, "faceit_maps_checked": rep.faceit_maps_checked,
                    **rep.clustering()})
            return 0
        if args.lp_cmd == "verify":
            # One request, to confirm the key works and to see the shape of a match record. Then stop.
            got = client.get(MATCH_ENDPOINT, dict(VERIFY_PARAMS))
            n_bytes = len(json.dumps(got.payload, ensure_ascii=False).encode("utf-8"))
            _print({"from_cache": got.from_cache, "requests_sent": client.sent,
                    "shape": describe_shape(got.payload, got.status, got.headers, got.raw_id, n_bytes)})
            return 0
        plan = stage1_plan(conn, store, limit=args.limit or settings.liquipedia_page_limit, wiki=settings.liquipedia_wiki,
                           budget=client.budget_state(), field_name=args.field or PAGE_FIELD, refresh=args.refresh)
        if args.lp_cmd == "plan":
            _print(plan.as_dict()) if args.json else print(plan.render())
            return 0
        # run: the plan is always shown first; nothing is sent without --execute
        print(plan.render(), file=sys.stderr)
        if not args.execute:
            print("dry run: pass --execute to send these requests", file=sys.stderr)
            return 0
        result = run_plan(client, plan, max_requests=args.max_requests)
        _print(result.as_dict())
        return _PLAN_EXIT[result.outcome]
    except LiquipediaError as exc:
        print(str(exc), file=sys.stderr)
        return 2 if isinstance(exc, LiquipediaDisabled) else 3 if isinstance(exc, LiquipediaRateLimited) else 4
    finally:
        conn.close()
        raw_conn.close()


def _cmd_liquipedia_reconcile(args: argparse.Namespace, conn) -> int:
    """reconcile / teams / links / enrich: everything that works on what is already stored. Sends nothing, ever."""
    from .liquipedia import enrich as lp_enrich
    from .liquipedia import pipeline, report, teams as lp_teams

    if args.lp_cmd == "enrich":
        run = pipeline.run_reconciliation(conn, team_map_path=args.team_map, decisions_path=args.decisions,
                                          use_proposals=True)
        if args.plan:
            planned = lp_enrich.plan(run)
            by_action = planned.by_action()
            dropped = lp_enrich.recover_dropped_maps(conn, run, args.team_map, write=False)
            _print({"candidates": len(planned.candidates), "by_action": {k: len(v) for k, v in by_action.items()},
                    "dropped_maps": [r.__dict__ for r in dropped], "gap_requiring_new_request": 0})
            return 0
        result = lp_enrich.enrich(conn, run, args.team_map)
        by_action = result.by_action()
        # maps FACEIT's /stats dropped from complete series, where Liquipedia corroborates them (045)
        dropped = lp_enrich.recover_dropped_maps(conn, run, args.team_map)
        _print({"candidates": len(result.candidates), "by_action": {k: len(v) for k, v in by_action.items()},
                "games_added": sum(c.games for c in result.candidates),
                "matches_with_disagreements": [c.match_id for c in result.candidates if c.disagreements],
                "dropped_maps": [r.__dict__ for r in dropped]})
        return 0
    if args.lp_cmd == "links":
        d = pipeline.LinkDecisions(args.decisions)
        rec = d.set(args.objectname, None if args.none else args.faceit_id, args.note)
        _print({"decisions_file": str(d.save()), "objectname": args.objectname, "decision": rec})
        return 0
    tmap = lp_teams.TeamMap(args.team_map)
    if args.lp_cmd == "teams" and args.teams_cmd in ("decide", "accept", "status"):
        if args.teams_cmd == "decide":
            etype, eid = ("org", args.org) if args.org else ("team", args.team)
            from .orgs import OrgDecisions
            with conn.cursor() as cur:
                cur.execute("SELECT team_id FROM teams WHERE team_id NOT LIKE 'lp:team:%'")
                known_teams = {r["team_id"] for r in cur.fetchall()}
                cur.execute("SELECT org_id FROM orgs")
                known_orgs = {r["org_id"] for r in cur.fetchall()}
            decided = OrgDecisions()
            known_orgs |= {d["org_id"] for t in decided.data for d in decided.mappings(t) if d.get("org_id")}
            if args.new_org_name and etype != "org":
                print("refused: --new-org-name goes with --org", file=sys.stderr)
                return 2
            err = lp_teams.decision_target_error(etype, eid, known_teams, known_orgs, new_org=bool(args.new_org_name))
            if err:
                print(f"refused: {err}", file=sys.stderr)
                return 2
            rec = tmap.decide(args.name, etype, eid, args.note, args.region, org_name=args.new_org_name)
            _print({"decisions_file": str(tmap.save()), "name": args.name, "decision": rec})
            return 0
        run = pipeline.run_reconciliation(conn, team_map_path=args.team_map, use_proposals=True)
        if args.teams_cmd == "accept":
            n = 0
            for p in run.proposals:
                if p.strength == "strong" and not p.decided and p.org_key:
                    etype, eid = lp_teams.entity_of_org_key(p.org_key)
                    tmap.decide(p.lp_name, etype, eid, "accepted strong proposal: " + "; ".join(p.evidence), p.region)
                    n += 1
            _print({"decisions_file": str(tmap.save()), "accepted": n,
                    "still_need_review": [p.lp_name for p in run.proposals if p.strength != "strong" and not p.decided]})
            return 0
        _print({"names": len(run.proposals), "decided": sum(p.decided for p in run.proposals),
                "strong_proposals": sum(p.strength == "strong" and not p.decided for p in run.proposals),
                "need_review": [p.lp_name for p in run.proposals if p.strength != "strong" and not p.decided]})
        return 0
    run = pipeline.run_reconciliation(conn, team_map_path=args.team_map, decisions_path=args.decisions,
                                      use_proposals=not args.decided_only)
    n_pairs = sum(1 for lk in run.result.links if lk.tier == "exact")
    Path(args.team_report).write_text(lp_teams.render_report(run.proposals, n_pairs) + "\n", encoding="utf-8")
    out = {"team_report": args.team_report}
    if args.lp_cmd == "reconcile":
        out |= pipeline.store_run(conn, run)
        Path(args.report).write_text(report.render(run) + "\n", encoding="utf-8")
        out |= {"report": args.report, "summary": pipeline.summary(run)}
    _print(out)
    return 0


def cmd_competitions(args: argparse.Namespace, settings: Settings) -> int:
    """OWCS display names for FACEIT competitions. Everything but `load` is offline (two committed scope files)."""
    decisions = comp_names.CompetitionDecisions(args.decisions)
    proposals = decisions.apply(comp_names.propose(args.map, args.scope, args.extra))
    by_id = {p.championship_id: p for p in proposals}
    if args.comp_cmd == "decide":
        p = by_id.get(args.championship_id)
        if not p:
            _print({"error": f"{args.championship_id} is not an in-scope competition"})
            return 2
        name = args.name or p.proposed
        if not name:
            _print({"error": "no proposal for this competition; pass --name"})
            return 2
        decisions.set(p.championship_id, p.faceit_name, name, "manual" if args.name else p.basis, p.page, args.note)
        _print({"decisions_file": str(decisions.save()), "faceit_name": p.faceit_name, "display_name": name})
        return 0
    if args.comp_cmd == "forget":
        removed = decisions.unset(args.championship_id)
        decisions.save()
        _print({"championship_id": args.championship_id, "removed": removed})
        return 0
    if args.comp_cmd == "accept":
        bases = tuple(b.strip() for b in args.bases.split(",") if b.strip())
        n = comp_names.accept(decisions, proposals, bases)
        _print({"decisions_file": str(decisions.save()), "accepted": n,
                "left_for_review": sum(1 for p in proposals if p.status == "pending" and p.proposed)})
        return 0
    if args.comp_cmd == "load":
        with _db(settings) as conn:
            _print(comp_names.load(conn, decisions, proposals))
        return 0
    if args.comp_cmd == "propose":
        _write(args.report, comp_names.render_report(proposals))
    _print({"report": args.report, "competitions": len(proposals),
            "decided": sum(p.status == "decided" for p in proposals),
            "proposed_pending": sum(p.status == "pending" and bool(p.proposed) for p in proposals),
            "no_proposal": sum(p.proposed is None for p in proposals),
            "stale": sum(p.status == "stale" for p in proposals)})
    return 0


def cmd_identity(args: argparse.Namespace, settings: Settings) -> int:
    """Cross-source player identity: propose from linked series, decide, load. `propose` and `load` need the database;
    nothing here sends a request."""
    from .liquipedia import pipeline as lp_pipeline
    from .liquipedia.teams import TeamMap

    decisions = lp_identity.PlayerDecisions(args.decisions)
    team_map = TeamMap(args.team_map)
    if args.identity_cmd == "decide":
        guid = args.player
        if args.nickname:
            # the GUID by a FACEIT name (nickname or in-game name), which must name exactly one player
            with _db(settings) as conn, conn.cursor() as cur:
                cur.execute("""SELECT player_id, nickname, game_player_name FROM players
                                WHERE fold_name(nickname) = fold_name(%s) OR fold_name(game_player_name) = fold_name(%s)
                                   OR player_id IN (SELECT player_id FROM player_nicknames WHERE fold_name(nickname) = fold_name(%s))""",
                            (args.nickname, args.nickname, args.nickname))
                hits = cur.fetchall()
            if len(hits) != 1:
                _print({"error": f"--nickname {args.nickname!r} names {len(hits)} players, not one", "players": hits})
                return 2
            guid = hits[0]["player_id"]
        decisions.set(args.page, None if args.new else guid, args.handle or args.page.split("_(")[0].replace("_", " "),
                      args.note, args.real_name, display=args.display)
        _print({"decisions_file": str(decisions.save()), "page": args.page, "decision": decisions.data[args.page]})
        return 0
    if args.identity_cmd == "forget":
        removed = decisions.unset(args.page)
        decisions.save()
        _print({"page": args.page, "removed": removed})
        return 0
    if args.identity_cmd == "reject":
        d = decisions.reject(args.page, args.player, args.reason)
        _print({"decisions_file": str(decisions.save()), "rejected": d})
        return 0
    with _db(settings) as conn:
        if args.identity_cmd == "load":
            _print(lp_identity.load_identity(conn, decisions, team_map))
            return 0
        run = lp_pipeline.run_reconciliation(conn, team_map_path=args.team_map, decisions_path=args.link_decisions,
                                             use_proposals=True)
        proposals = decisions.apply(lp_identity.propose_players(lp_identity.sightings(conn, run, args.team_map)))
    if args.identity_cmd == "accept":
        n = lp_identity.accept_strong(decisions, proposals)
        _print({"decisions_file": str(decisions.save()), "accepted": n,
                "left_for_review": sum(1 for p in proposals if p.strength == "review" and not p.decided)})
        return 0
    if args.identity_cmd == "propose":
        _write(args.report, lp_identity.render_report(proposals, team_map))
    _print({"report": args.report, "pages": len(proposals),
            "decided": sum(1 for p in proposals if p.decided),
            "strong": sum(1 for p in proposals if p.strength == "strong" and not p.decided),
            "review": sum(1 for p in proposals if p.strength == "review" and not p.decided),
            "unmatched": sum(1 for p in proposals if p.strength == "unmatched" and not p.decided),
            "team_anchors_decided": len(team_map.data)})
    return 0


def cmd_lan(args: argparse.Namespace, settings: Settings) -> int:
    """LAN match pages (docs/lan-stats.md). Only `fetch` sends requests; `load` and the rest read the cache and
    the database."""
    from .lan import crosscheck, links, store
    from .lan.client import LanClient, LanError
    from .lan.parser import LanParseError

    events = store.load_events_file(args.events)
    decisions, skip = links.LinkDecisions(args.links), store.left_out(args.events)
    if args.lan_cmd in ("fetch", "load"):
        try:
            with LanClient(args.cache, site=settings.lan_site_url, offline=args.lan_cmd == "load") as client:
                pages = {slug: store.collect(client, slug, getattr(args, "refresh", False), skip)
                         for slug in args.event or events}
                requests = client.requests
        except (LanError, LanParseError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.lan_cmd == "fetch":
            _print({"requests": requests, "events": {slug: {"matches": len(ms), "maps": sum(len(m.maps) for m in ms)}
                                                     for slug, (_, ms) in pages.items()}})
            return 0
        try:
            kinds = store.load_event_settings(args.events)
            for slug, (event, matches) in pages.items():
                store.check_settings(event, matches, kinds[slug]["event_type"], kinds[slug]["phases"])
            with _db(settings) as conn:
                loaded = [store.load(conn, event, matches, events[slug], event_type=kinds[slug]["event_type"],
                                     phases=kinds[slug]["phases"]) for slug, (event, matches) in pages.items()]
                linked = links.load(conn, decisions)
        except ValueError as exc:                 # an event file or a page phase that does not fit: nothing is written
            print(f"error: {exc}", file=sys.stderr)
            return 2
        _print({"events": loaded, "links": linked, "next": "python -m owcsmuse refresh"})
        return 0
    if args.lan_cmd == "links" and args.links_cmd == "decide":
        if (args.liquipedia_name if args.team is not None else args.page) is None:
            print("error: a team needs --liquipedia-name, a player needs --page", file=sys.stderr)
            return 2
        if args.team is not None:
            decisions.set_team(args.team, args.name, args.liquipedia_name, args.note)
        else:
            decisions.set_player(args.player, args.name, args.page, args.note)
        _print({"decisions_file": str(decisions.save())})
        return 0
    with _db(settings) as conn:
        if args.lan_cmd == "links" and args.links_cmd == "load":
            _print(links.load(conn, decisions))
            return 0
        teams = links.propose_teams(conn, decisions)
        if args.lan_cmd == "crosscheck":
            result = crosscheck.crosscheck(conn, {t.lan_id: t.target for t in teams if t.target and t.strength == links.STRONG})
            print(json.dumps(result, indent=2, default=str) if args.json else crosscheck.render(result))
            return 0
        players = links.propose_players(conn, decisions, teams)
    if args.links_cmd == "accept":
        n = links.accept_strong(decisions, teams + players)
        _print({"decisions_file": str(decisions.save()), "accepted": n,
                "left_for_review": sum(not p.decided for p in teams + players)})
        return 0
    _print({"report": _write(args.report, links.render_report(teams, players)),
            **{f"{kind}s": dict(Counter("decided" if p.decided else p.strength for p in ps))
               for kind, ps in (("team", teams), ("player", players))}})
    return 0


def cmd_orgs(args: argparse.Namespace, settings: Settings) -> int:
    decisions = OrgDecisions(args.decisions)
    with _db(settings) as conn:
        if args.orgs_cmd == "decide":
            (decisions.add_window if args.add else decisions.set)(
                args.team_id, args.org, args.org_name or args.org, args.note,
                valid_from=args.valid_from, valid_to=args.valid_to,
                valid_from_name=args.valid_from_name, valid_to_name=args.valid_to_name)
            path = decisions.save()
            _print({"decisions_file": str(path), "team_id": args.team_id, "decision": decisions.get(args.team_id)})
            return 0
        if args.orgs_cmd == "forget":
            removed = decisions.unset(args.team_id)
            decisions.save()
            _print({"team_id": args.team_id, "removed": removed})
            return 0
        if args.orgs_cmd == "reject":
            names = _team_names(conn, [args.team_id_a, args.team_id_b])
            d = decisions.reject(args.team_id_a, args.team_id_b, args.reason, names)
            path = decisions.save()
            _print({"decisions_file": str(path), "rejected": d})
            return 0
        if args.orgs_cmd == "unreject":
            removed = decisions.unreject(args.team_id_a, args.team_id_b)
            decisions.save()
            _print({"team_ids": [args.team_id_a, args.team_id_b], "removed": removed})
            return 0
        if args.orgs_cmd == "load":
            _print(load_org_decisions(conn, decisions))
            return 0
        proposals = decisions.apply(propose_orgs(conn))
        if args.orgs_cmd == "propose":
            _print({
                "report": _write(args.report, render_org_report(proposals, unmapped_teams(conn))),
                "proposals": len(proposals),
                "strong": sum(1 for p in proposals if p.strength == "strong" and p.decision_source != "rejected"),
                "review_required": sum(1 for p in proposals
                                       if p.strength != "strong" and p.decision_source != "rejected"),
                "already_decided": sum(1 for p in proposals if p.decision_source == "manual"),
                "rejected": sum(1 for p in proposals if p.decision_source == "rejected"),
                "pairs": [{"org": p.org_name, "names": p.names, "overlap": p.roster_overlap,
                           "shared": f"{p.shared_players}/{p.smaller_roster}", "seasons": p.seasons,
                           "strength": p.strength, "decided": p.include, "decision": p.decision_source,
                           "team_ids": p.team_ids}
                          for p in proposals],
            })
            return 0
        if args.orgs_cmd == "status":
            with conn.cursor() as cur:
                cur.execute("SELECT o.org_id, o.name, count(tm.team_id) AS team_ids,"
                            " array_agg(tm.team_id || CASE WHEN tm.valid_from = '-infinity' AND tm.valid_to = 'infinity'"
                            " THEN '' ELSE ' [' || tm.valid_from::date || ', ' || tm.valid_to::date || ')' END) AS ids"
                            " FROM orgs o LEFT JOIN team_orgs tm USING (org_id) GROUP BY o.org_id, o.name ORDER BY o.name")
                orgs = [dict(r) for r in cur.fetchall()]
            conn.commit()
            _print({"orgs": orgs, "unmapped_team_ids": len(unmapped_teams(conn)),
                    "rejected_pairs": len(decisions.rejections)})
            return 0
    return 0


def cmd_alias(args: argparse.Namespace, settings: Settings) -> int:
    decisions = AliasDecisions(args.decisions)
    if args.alias_cmd == "set":
        try:
            d = decisions.set(args.alias, args.type, args.entity_id, args.note)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        path = decisions.save()
        _print({"decisions_file": str(path), "alias": d})
        return 0
    if args.alias_cmd == "forget":
        removed = decisions.unset(args.alias)
        decisions.save()
        _print({"alias": args.alias, "removed": removed})
        return 0
    with _db(settings) as conn:
        _print(load_alias_decisions(conn, decisions) if args.alias_cmd == "load" else {"aliases": list_aliases(conn)})
    return 0


def _team_names(conn, team_ids: list[str]) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT team_id, name FROM teams WHERE team_id = ANY(%s)", (team_ids,))
        by_id = {r["team_id"]: r["name"] for r in cur.fetchall()}
    conn.commit()
    return [by_id.get(t, t) for t in team_ids]


def cmd_serve(args: argparse.Namespace, settings: Settings) -> int:
    """Run the HTTP API. Needs the optional `api` extra."""
    try:
        from .api import serve
    except ImportError as exc:
        print(f"the HTTP API needs the api extra: pip install -e \".[api]\"  ({exc})", file=sys.stderr)
        return 2
    print(f"serving owcsmuse on http://{args.host}:{args.port}  (schema {settings.db_schema})")
    serve(args.host, args.port, args.reload)
    return 0


def cmd_limitations(args: argparse.Namespace, settings: Settings) -> int:
    """What the warehouse does not know. The same objects the ask layer surfaces."""
    if args.json:
        _print([{"id": lim.id, "title": lim.title, "detail": lim.detail} for lim in LIMITATIONS])
    else:
        print(render_limitations())
    return 0


def cmd_check(args: argparse.Namespace, settings: Settings) -> int:
    """Warehouse invariants. Exit 1 on any discrepancy, so CI fails on a wrong-but-plausible answer."""
    with _db(settings) as conn:
        results = run_checks(conn, args.only or None)
        conn.rollback()  # read-only
    if args.json:
        _print({"ok": all(r.ok for r in results), "checks": [r.as_dict() for r in results]})
    else:
        print(render_checks(results))
    return 0 if all(r.ok for r in results) else 1


def cmd_ask(args: argparse.Namespace, settings: Settings) -> int:
    from .nlq.pipeline import ask, render_text

    with _db(settings) as conn:
        answer = ask(conn, args.question, parser=args.parser, debug=args.debug,
                     with_evidence=not args.no_evidence, evidence_for=args.evidence_for,
                     evidence_page=args.page, evidence_page_size=args.page_size)
    if args.json:
        _print(answer.as_dict())
    else:
        print(render_text(answer, evidence_rows=args.evidence_rows))
        if args.debug and answer.sql:
            print("\n-- sql --\n" + answer.sql + "\n-- params --\n" + json.dumps(answer.params, default=str))
    return 0 if answer.status == "ok" else 2


def _since(value: Optional[str]) -> Optional[datetime]:
    """'7d', '12h' or an ISO date -> a UTC datetime; None for all time."""
    if not value:
        return None
    unit = value[-1:].lower()
    if unit in ("d", "h") and value[:-1].isdigit():
        n = int(value[:-1])
        return datetime.now(timezone.utc) - (timedelta(days=n) if unit == "d" else timedelta(hours=n))
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def cmd_queries(args: argparse.Namespace, settings: Settings) -> int:
    """What people asked and how it went: failures by code, unparsed, no rows, most asked, clusters."""
    from . import querylog

    if args.prune:
        with _db(settings) as conn:
            print(json.dumps(querylog.prune(conn), indent=2))
        return 0
    since = _since(args.since)
    with _db(settings) as conn:
        if args.from_saved:
            items = querylog.replay_saved(conn, since)
        else:
            items = querylog.load(conn, since, None if args.source == "all" else args.source)
        conn.rollback()  # read-only
    report = querylog.build_report(items, top=args.top)
    if args.json:
        _print(report)
    else:
        if args.from_saved:
            print("replayed from saved_queries through today's parser: outcomes are what a question gets now, "
                  "not what its asker saw\n")
        print(querylog.render_report(report))
    return 0


# `detail` / `backfill` finished, but FACEIT would not serve some matches. Its own code, so the nightly can load the
# rest of the night's data and fail at the end, where any other failure stops it (.github/workflows/ingest.yml).
MATCHES_FAILED = 4


def _run_phases(args: argparse.Namespace, settings: Settings, do_list: bool, do_detail: bool) -> int:
    raw_conn = _raw_db(settings)
    conn = _db(settings)
    out: dict[str, Any] = {}
    try:
        with _client(settings, raw_conn) as client:
            collector = Collector(conn, client, settings, RawPayloadStore(raw_conn))
            if do_list:
                out["list"] = collector.run_list(args.championship or None).__dict__
            if do_detail:
                out["detail"] = collector.run_detail(args.championship or None, args.limit, args.include_failed,
                                                     args.refresh).__dict__
    finally:
        conn.close()
        raw_conn.close()
    _print(out)
    return MATCHES_FAILED if out.get("detail", {}).get("failed") else 0


def cmd_list(args: argparse.Namespace, settings: Settings) -> int:
    return _run_phases(args, settings, do_list=True, do_detail=False)


def cmd_detail(args: argparse.Namespace, settings: Settings) -> int:
    return _run_phases(args, settings, do_list=False, do_detail=True)


def cmd_backfill(args: argparse.Namespace, settings: Settings) -> int:
    return _run_phases(args, settings, do_list=True, do_detail=True)


def cmd_reprocess(args: argparse.Namespace, settings: Settings) -> int:
    raw_conn = _raw_db(settings)
    conn = _db(settings)
    try:
        collector = Collector(conn, None, settings, RawPayloadStore(raw_conn))
        out = collector.reprocess(args.championship or None, args.limit)
    finally:
        conn.close()
        raw_conn.close()
    _print(out.__dict__)
    return 0


def cmd_status(args: argparse.Namespace, settings: Settings) -> int:
    with _db(settings) as conn:
        out = Collector(conn, None, settings).status()
    _print(out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="owcsmuse", description="OWCS Muse: FACEIT -> Postgres ingestion")
    p.add_argument("--version", action="version", version=f"owcsmuse {__version__}")
    p.add_argument("--log-level", default=None, help="override OWCS_LOG_LEVEL")
    p.add_argument("--log-format", choices=["json", "text"], default=None, help="override OWCS_LOG_FORMAT")
    p.add_argument("--allow-stale", action="store_true",
                   help="run even when the database or origin/main is ahead of this checkout (also OWCS_ALLOW_STALE=1)")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="apply pending SQL migrations").set_defaults(func=cmd_migrate)

    d = sub.add_parser("discover", help="find OWCS organizers/championships and write a manifest for review")
    d.add_argument("--out", default="manifest.json")
    d.add_argument("--name", action="append", help="organizer/championship search term (repeatable)")
    d.add_argument("--organizer-id", action="append", help="organizer id to enumerate explicitly (repeatable)")
    d.add_argument("--pattern", help="regex marking a championship as OWCS (default: %s)" % OWCS_PATTERN.pattern)
    d.add_argument("--game", default="ow2")
    d.add_argument("--no-db", action="store_true", help="do not store raw payloads (no database needed)")
    d.add_argument("--decisions", default=str(DEFAULT_DECISIONS_PATH), help="reviewed decisions file")
    d.add_argument("--report", default=DEFAULT_REPORT_PATH, help="markdown review report path")
    d.set_defaults(func=cmd_discover)

    cl = sub.add_parser("classify", help="re-run classifier + decisions on an existing manifest (no network)")
    cl.add_argument("--manifest", default="manifest.json")
    cl.add_argument("--decisions", default=str(DEFAULT_DECISIONS_PATH))
    cl.add_argument("--report", default=DEFAULT_REPORT_PATH)
    cl.set_defaults(func=cmd_classify)

    de = sub.add_parser("decide", help="record a reviewed scope decision for one championship")
    de.add_argument("championship_id")
    de.add_argument("--region", choices=REGIONS)
    de.add_argument("--tier", choices=TIERS)
    de.add_argument("--season", type=int)
    g = de.add_mutually_exclusive_group()
    g.add_argument("--include", action="store_true")
    g.add_argument("--exclude", action="store_true")
    de.add_argument("--note")
    de.add_argument("--decisions", default=str(DEFAULT_DECISIONS_PATH))
    de.add_argument("--manifest", default="manifest.json", help="used only to record the championship name")
    de.set_defaults(func=cmd_decide)

    lm = sub.add_parser("load-manifest", help="upsert championships from a reviewed manifest")
    lm.add_argument("manifest")
    lm.add_argument("--accept-proposals", action="store_true",
                    help="also mark classifier-proposed (undecided) championships included")
    lm.set_defaults(func=cmd_load_manifest)

    ck = sub.add_parser("check-listings", help="read-only: list sizes and offset-cap truncation for included championships")
    ck.add_argument("--championship", action="append")
    ck.add_argument("--manifest", help="take the included set from this manifest instead of the database")
    ck.set_defaults(func=cmd_check_listings)

    rf = sub.add_parser("refresh", help="refresh the aggregation materialized views")
    rf.add_argument("--view", action="append", choices=MATERIALIZED_VIEWS, help="refresh only these (repeatable)")
    rf.set_defaults(func=cmd_refresh)

    st = sub.add_parser("stats", help="stat availability, coverage window, or a coverage-aware leaderboard")
    st.add_argument("--stat", help="FACEIT stat key, e.g. 'Eliminations' or 'Final Blows'")
    st.add_argument("--season", type=int)
    st.add_argument("--championship")
    st.add_argument("--leaderboard", action="store_true")
    st.add_argument("--min-maps", type=int, default=1)
    st.add_argument("--limit", type=int, default=20)
    st.add_argument("--order", choices=["total", "avg"], default="total")
    st.add_argument("--include-non-numeric", action="store_true", help="also list label keys such as Role")
    st.set_defaults(func=cmd_stats)

    rs = sub.add_parser("resolve", help="resolve a typed player/team name to candidates")
    rs.add_argument("query")
    rs.add_argument("--type", choices=["player", "team"])
    rs.add_argument("--limit", type=int, default=5)
    rs.add_argument("--min-score", type=float, default=None)
    rs.set_defaults(func=cmd_resolve)

    cr = sub.add_parser("crawl", help="history-crawl LIST phase for competitions hidden from the championship endpoints")
    cr.add_argument("--decisions", default=str(DEFAULT_DECISIONS_PATH))
    crs = cr.add_subparsers(dest="crawl_cmd", required=True)
    seed = crs.add_parser("seed", help="add players to the crawl frontier")
    seed.add_argument("--from-rosters", action="store_true", help="every player on an ingested match roster")
    seed.add_argument("--player", action="append", help="FACEIT player id (repeatable)")
    seed.add_argument("--file", help="text file with one player id per line")
    seed.add_argument("--team", action="append", help="exact FACEIT team name to search and seed members of (repeatable)")
    run = crs.add_parser("run", help="crawl the frontier generation by generation")
    run.add_argument("--max-generations", type=int)
    run.add_argument("--max-players", type=int)
    run.add_argument("--dry-run", action="store_true", help="print the request projection and stop")
    crs.add_parser("status", help="convergence curve, frontier, per-competition coverage and gap flags")
    comp = crs.add_parser("competitions", help="write discovered competitions for `classify` review")
    comp.add_argument("--out", default="scope/history_competitions.json")
    cr.set_defaults(func=cmd_crawl)

    lq = sub.add_parser("liquipedia", help="Liquipedia (LiquipediaDB API): status, plan, run, verify - sends nothing "
                                            "unless OWCS_LIQUIPEDIA_ENABLED=1")
    lqs = lq.add_subparsers(dest="lp_cmd", required=True)
    lqs.add_parser("status", help="budget used this hour, last 429, what is held; sends nothing")
    lqs.add_parser("verify", help="ONE request: confirm the key works and show the shape of a match record")
    pp = lqs.add_parser("probe-pages", help="ONE request: do these Liquipedia pages hold matches? (default: the pages in "
                                           "scope/competition_pages.json). Shows the projection first; --execute sends it")
    pp.add_argument("pages", nargs="*")
    pp.add_argument("--extra", default="scope/competition_pages.json")
    pp.add_argument("--execute", action="store_true")
    ps = lqs.add_parser("probe-subpages", help="ONE request: which pages at or under these event root pages hold "
                                               "matches (matches pagename or parent). Shows the projection first; "
                                               "--execute sends it")
    ps.add_argument("roots", nargs="+")
    ps.add_argument("--execute", action="store_true")
    ev = lqs.add_parser("events", help="Stage 4: write scope/liquipedia_events.json's events as lp: championships "
                                       "(sends nothing)")
    evs = ev.add_subparsers(dest="events_cmd", required=True)
    evl = evs.add_parser("load", help="write every event as an lp: championship; the file is the whole truth for them")
    evl.add_argument("--events", default="scope/liquipedia_events.json")
    pl = lqs.add_parser("placements", help="Stage 4: each event's prize-pool placements (GET /placement by root page)")
    pls = pl.add_subparsers(dest="placements_cmd", required=True)
    pll = pls.add_parser("load", help="rebuild liquipedia_placements from the stored responses; sends nothing")
    pll.add_argument("--events", default="scope/liquipedia_events.json")
    for name in ("plan", "run"):
        sp = pls.add_parser(name, help="the projection; sends nothing" if name == "plan" else
                            "show the plan, then (only with --execute) carry it out")
        sp.add_argument("--events", default="scope/liquipedia_events.json")
        sp.add_argument("--refresh", action="store_true", help="re-request values already covered")
        if name == "run":
            sp.add_argument("--execute", action="store_true")
            sp.add_argument("--max-requests", type=int, help="stop this run after sending this many")
    lqs.add_parser("probe-limit", help="ONE request: find the API's real rows-per-request cap")
    ph = lqs.add_parser("phantoms", help="FACEIT map rows for maps never played: linked series where FACEIT exceeds "
                                         "Liquipedia, placeholder-shaped map rows, clustering (sends nothing)")
    ph.add_argument("--report", default="scope/phantom_maps.md")
    ph.add_argument("--team-map", default="scope/liquipedia_team_map.json")
    rc = lqs.add_parser("reconcile", help="tie stored Liquipedia matches to FACEIT matches, in tiers, and write the report "
                                          "(sends nothing)")
    rc.add_argument("--decided-only", action="store_true", help="do not use unreviewed team-name proposals at all")
    rc.add_argument("--report", default="scope/liquipedia_reconciliation.md")
    rc.add_argument("--team-report", default="scope/liquipedia_team_report.md")
    rc.add_argument("--team-map", default="scope/liquipedia_team_map.json")
    rc.add_argument("--decisions", default="scope/liquipedia_link_decisions.json")
    en = lqs.add_parser("enrich", help="insert Liquipedia map results for exact-linked result_only series "
                                       "(sends nothing)")
    en.add_argument("--team-map", default="scope/liquipedia_team_map.json")
    en.add_argument("--decisions", default="scope/liquipedia_link_decisions.json")
    en.add_argument("--plan", action="store_true", help="classify only; write nothing")
    tm = lqs.add_parser("teams", help="Liquipedia team name -> FACEIT org: propose, decide, accept (sends nothing)")
    tm.add_argument("--team-map", default="scope/liquipedia_team_map.json")
    tm.add_argument("--team-report", default="scope/liquipedia_team_report.md")
    tm.add_argument("--decisions", default="scope/liquipedia_link_decisions.json")
    tm.add_argument("--decided-only", action="store_true")
    tms = tm.add_subparsers(dest="teams_cmd", required=True)
    tms.add_parser("propose", help="write the proposal report with evidence")
    tms.add_parser("status", help="how many are decided, proposed strong, or need review")
    tms.add_parser("accept", help="decide every strong proposal in bulk")
    td = tms.add_parser("decide", help="decide one name")
    td.add_argument("name")
    g = td.add_mutually_exclusive_group(required=True)
    g.add_argument("--org", help="the org slug")
    g.add_argument("--team", help="an unmapped FACEIT team id")
    td.add_argument("--region", choices=["na", "emea", "international"],
                    help="only for pages of this region (the same name is two teams)")
    td.add_argument("--new-org-name", help="with --org: create this org (display name) for a team with no FACEIT "
                                           "counterpart; `identity load` writes it")
    td.add_argument("--note")
    lk = lqs.add_parser("links", help="decide an ambiguous match (sends nothing)")
    lks = lk.add_subparsers(dest="links_cmd", required=True)
    ld = lks.add_parser("decide")
    ld.add_argument("objectname")
    g2 = ld.add_mutually_exclusive_group(required=True)
    g2.add_argument("--faceit-id")
    g2.add_argument("--none", action="store_true", help="there is no FACEIT counterpart")
    ld.add_argument("--note")
    ld.add_argument("--decisions", default="scope/liquipedia_link_decisions.json")
    for name, helptext in (("plan", "the Stage 1 cross-check plan and its projected request count; sends nothing"),
                           ("run", "show the plan, then (only with --execute) carry it out")):
        sp = lqs.add_parser(name, help=helptext)
        sp.add_argument("--limit", type=int, help="rows per request (default: OWCS_LIQUIPEDIA_PAGE_LIMIT)")
        sp.add_argument("--field", help="the match field holding the tournament page (default: parent, unconfirmed)")
        sp.add_argument("--refresh", action="store_true", help="re-request values already covered")
        sp.add_argument("--json", action="store_true")
        if name == "run":
            sp.add_argument("--execute", action="store_true", help="actually send the requests")
            sp.add_argument("--max-requests", type=int, help="stop this run after sending this many (cache hits are free)")
    lq.set_defaults(func=cmd_liquipedia)

    gr = sub.add_parser("groups", help="season-scoped team groups (the partner teams): load scope/partner_teams.json")
    grs = gr.add_subparsers(dest="groups_cmd", required=True)
    grl = grs.add_parser("load", help="write the reviewed groups into team_groups; the file is the whole truth")
    grl.add_argument("--groups", default="scope/partner_teams.json")
    gr.set_defaults(func=cmd_groups)

    he = sub.add_parser("heroes", help="the hero list hero-ban answers read: load scope/heroes.json")
    hes = he.add_subparsers(dest="heroes_cmd", required=True)
    hel = hes.add_parser("load", help="write the reviewed hero list into heroes; the file is the whole truth. Run "
                                      "`liquipedia reconcile` after a spelling change so stored bans follow it")
    hel.add_argument("--heroes", default="scope/heroes.json")
    he.set_defaults(func=cmd_heroes)

    ow = sub.add_parser("lan", help="LAN match pages: fetch, load, link, cross-check (docs/lan-stats.md)")
    ow.add_argument("--events", default="scope/lan_events.json", help="the approved tournaments")
    ow.add_argument("--links", default="scope/lan_links.json", help="the reviewed links")
    ow.add_argument("--cache", default="data/lan", help="raw pages, each fetched once")
    ows = ow.add_subparsers(dest="lan_cmd", required=True)
    owf = ows.add_parser("fetch", help="fetch the pages not yet cached: robots.txt first, one request every 3-5 seconds")
    owf.add_argument("--event", action="append", help="restrict to one tournament slug (repeatable)")
    owf.add_argument("--refresh", action="store_true", help="fetch every page again")
    owl = ows.add_parser("load", help="parse the cached pages into the lan_* tables and load the links; sends nothing")
    owl.add_argument("--event", action="append", help="restrict to one tournament slug (repeatable)")
    ock = ows.add_parser("crosscheck", help="every value on which the LAN pages and Liquipedia differ; reads only")
    ock.add_argument("--json", action="store_true")
    owk = ows.add_parser("links", help="LAN teams and players -> Muse identities: propose, review, load")
    oks = owk.add_subparsers(dest="links_cmd", required=True)
    okp = oks.add_parser("propose", help="write the review report with evidence; applies nothing")
    okp.add_argument("--report", default="scope/lan_links_report.md")
    oks.add_parser("accept", help="decide every strong proposal in bulk, once reviewed")
    okd = oks.add_parser("decide", help="decide one team or player")
    who = okd.add_mutually_exclusive_group(required=True)
    who.add_argument("--team", type=int, help="LAN team id"); who.add_argument("--player", type=int, help="LAN player id")
    okd.add_argument("--name", required=True, help="its name on the page")
    okd.add_argument("--liquipedia-name", help="for a team: the Liquipedia name it plays under")
    okd.add_argument("--page", help="for a player: their Liquipedia page")
    okd.add_argument("--note", required=True, help="why")
    oks.add_parser("load", help="rewrite the link tables from the file; the file is the whole truth")
    ow.set_defaults(func=cmd_lan)

    og = sub.add_parser("orgs", help="org-level team identity: propose, review, apply")
    og.add_argument("--decisions", default=str(DEFAULT_ORG_DECISIONS_PATH))
    ogs = og.add_subparsers(dest="orgs_cmd", required=True)
    pr = ogs.add_parser("propose", help="write the proposal report with evidence")
    pr.add_argument("--report", default=str(DEFAULT_ORG_REPORT_PATH))
    de = ogs.add_parser("decide", help="map one team id to an org")
    de.add_argument("team_id"); de.add_argument("--org", required=True); de.add_argument("--org-name"); de.add_argument("--note")
    de.add_argument("--from", dest="valid_from", metavar="ISO", help="the mapping holds from this moment (absent: always)")
    de.add_argument("--to", dest="valid_to", metavar="ISO", help="... until this moment, exclusive (absent: open)")
    de.add_argument("--from-name", dest="valid_from_name", metavar="NAME",
                    help="from the first sighting of this FACEIT name on the team id (resolved from team_names at load)")
    de.add_argument("--to-name", dest="valid_to_name", metavar="NAME", help="until the first sighting of this name")
    de.add_argument("--add", action="store_true", help="add a windowed mapping to a team id that already has one (one era per org)")
    fg = ogs.add_parser("forget", help="unmap a team id"); fg.add_argument("team_id")
    rj = ogs.add_parser("reject", help="record a reviewed rejection: these two team ids are different orgs")
    rj.add_argument("team_id_a"); rj.add_argument("team_id_b"); rj.add_argument("--reason", required=True)
    ur = ogs.add_parser("unreject", help="drop a recorded rejection so the pair is proposed again")
    ur.add_argument("team_id_a"); ur.add_argument("team_id_b")
    ogs.add_parser("load", help="write decided mappings into orgs / team_orgs")
    ogs.add_parser("status", help="orgs and how many team ids each covers")
    og.set_defaults(func=cmd_orgs)

    cp = sub.add_parser("competitions", help="OWCS display names for FACEIT competitions: propose, review, apply")
    cp.add_argument("--decisions", default=comp_names.DEFAULT_DECISIONS_PATH)
    cp.add_argument("--map", default=comp_names.DEFAULT_MAP_PATH)
    cp.add_argument("--scope", default=comp_names.DEFAULT_SCOPE_PATH)
    cp.add_argument("--extra", default=comp_names.DEFAULT_EXTRA_PATH)
    cps = cp.add_subparsers(dest="comp_cmd", required=True)
    cpp = cps.add_parser("propose", help="write the review report; applies nothing")
    cpp.add_argument("--report", default=comp_names.DEFAULT_REPORT_PATH)
    cps.add_parser("status", help="how many are decided, pending, stale")
    cpa = cps.add_parser("accept", help="bulk-accept the unflagged Liquipedia-backed proposals")
    cpa.add_argument("--bases", default="liquipedia",
                     help="which proposals to bulk-accept: liquipedia (the reviewed page map; default), "
                          "liquipedia-owner (a page you supplied), owner (named from your description)")
    cpd = cps.add_parser("decide", help="decide one competition (its proposal, or --name)")
    cpd.add_argument("championship_id"); cpd.add_argument("--name"); cpd.add_argument("--note")
    cpf = cps.add_parser("forget", help="drop a decision"); cpf.add_argument("championship_id")
    cps.add_parser("load", help="write decided names into competition_names (needs the database)")
    cp.set_defaults(func=cmd_competitions)

    idp = sub.add_parser("identity", help="cross-source identity (Liquipedia page -> FACEIT player): propose, review, apply")
    idp.add_argument("--decisions", default=lp_identity.DEFAULT_PLAYER_DECISIONS_PATH)
    idp.add_argument("--team-map", default="scope/liquipedia_team_map.json")
    idp.add_argument("--link-decisions", default="scope/liquipedia_link_decisions.json")
    ids = idp.add_subparsers(dest="identity_cmd", required=True)
    ipp = ids.add_parser("propose", help="write scope/identity_report.md from the linked series; applies nothing")
    ipp.add_argument("--report", default=lp_identity.DEFAULT_REPORT_PATH)
    ids.add_parser("status", help="how many pages are decided, strong, in review, unmatched")
    ids.add_parser("accept", help="decide every strong proposal in bulk (one page, one GUID, same side of a linked series)")
    idd = ids.add_parser("decide", help="decide one page")
    idd.add_argument("page")
    g = idd.add_mutually_exclusive_group(required=True)
    g.add_argument("--player", help="the FACEIT player GUID this page is")
    g.add_argument("--nickname", help="the FACEIT player by a name (nickname, in-game name or a past nickname) that names exactly one player (needs the database)")
    g.add_argument("--new", action="store_true", help="a Liquipedia-born player: no FACEIT id (gets lp:player:<page>)")
    idd.add_argument("--handle"); idd.add_argument("--real-name"); idd.add_argument("--note")
    idd.add_argument("--display", help="the display name answers use for this player (players.display_name on load); search is unaffected")
    idf = ids.add_parser("forget", help="drop a decision"); idf.add_argument("page")
    idr = ids.add_parser("reject", help="record that this page is NOT this GUID")
    idr.add_argument("page"); idr.add_argument("player"); idr.add_argument("--reason", required=True)
    ids.add_parser("load", help="write anchors from the decisions and the team map (needs the database)")
    idp.set_defaults(func=cmd_identity)

    al = sub.add_parser("alias", help="community shorthand ('SSG' -> SpaceStation Gaming): decide, review, apply")
    al.add_argument("--decisions", default=str(DEFAULT_ALIAS_DECISIONS_PATH))
    als = al.add_subparsers(dest="alias_cmd", required=True)
    aset = als.add_parser("set", help="map an alias to an entity")
    aset.add_argument("alias"); aset.add_argument("--type", required=True, choices=["player", "team", "org"])
    aset.add_argument("--entity-id", required=True, help="the player/team id, or the org slug")
    aset.add_argument("--note")
    afg = als.add_parser("forget", help="drop an alias"); afg.add_argument("alias")
    als.add_parser("load", help="write decided aliases into entity_aliases")
    als.add_parser("status", help="aliases and what they currently resolve to")
    al.set_defaults(func=cmd_alias)

    sv = sub.add_parser("serve", help="run the HTTP API (POST /ask, GET /query/{slug}, GET /suggestions)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--reload", action="store_true", help="development autoreload")
    sv.set_defaults(func=cmd_serve)

    li = sub.add_parser("limitations", help="known gaps in the data, the ones the ask layer surfaces")
    li.add_argument("--json", action="store_true")
    li.set_defaults(func=cmd_limitations)

    ch = sub.add_parser("check", help="consistency checks: reconcile every derived view against its source")
    ch.add_argument("--only", action="append", choices=list(CHECKS), help="run only this check (repeatable)")
    ch.add_argument("--json", action="store_true")
    ch.set_defaults(func=cmd_check)

    ak = sub.add_parser("ask", help="answer a natural-language stats question (structured query, never free SQL)")
    ak.add_argument("question")
    ak.add_argument("--parser", choices=["rules", "llm", "auto"], default="rules",
                    help="rules: deterministic parser; llm: Claude structured-output parser; auto: llm with rules fallback")
    ak.add_argument("--json", action="store_true", help="print the full answer object as JSON")
    ak.add_argument("--page", type=int, default=1, help="evidence page")
    ak.add_argument("--page-size", type=int, default=25, help="evidence rows per page")
    ak.add_argument("--evidence-for", help="expand a ranked row: a player id, org key, map or mode")
    ak.add_argument("--evidence-rows", type=int, default=5, help="evidence rows to print")
    ak.add_argument("--no-evidence", action="store_true", help="skip the rows behind the answer")
    ak.add_argument("--debug", action="store_true", help="include the compiled SQL and parameters")
    ak.set_defaults(func=cmd_ask)

    qy = sub.add_parser("queries", help="the query log: failures by reason code, unparsed, no rows, most asked, clusters")
    qy.add_argument("--since", help="window: 7d, 24h, or an ISO date (default: all time)")
    qy.add_argument("--source", choices=["ask", "shared", "all"], default="all",
                    help="POST /ask, shared-link re-runs, or both")
    qy.add_argument("--top", type=int, default=15, help="rows per section")
    qy.add_argument("--from-saved", action="store_true",
                    help="re-ask saved_queries through today's pipeline instead (read-only; for history before query_log)")
    qy.add_argument("--json", action="store_true")
    qy.add_argument("--prune", action="store_true",
                    help="apply the retention rule instead of reporting: answered questions kept 90 days, everything 365")
    qy.set_defaults(func=cmd_queries)

    for name, func, help_ in (
        ("list", cmd_list, "LIST phase: page championship match listings into match stubs"),
        ("detail", cmd_detail, "DETAIL phase: fetch /matches/{id} and /stats for pending matches"),
        ("backfill", cmd_backfill, "LIST then DETAIL"),
    ):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("--championship", action="append", help="restrict to championship id (repeatable)")
        if name != "list":
            sp.add_argument("--limit", type=int, help="max matches to process this run")
            sp.add_argument("--include-failed", action="store_true", help="retry every 'failed' and 'result_only' match, however old (a plain run retries the last week's)")
            sp.add_argument("--refresh", action="store_true", help="also re-fetch matches already complete/skipped")
        sp.set_defaults(func=func)

    rp = sub.add_parser("reprocess", help="re-parse stored raw payloads without calling FACEIT")
    rp.add_argument("--championship", action="append")
    rp.add_argument("--limit", type=int)
    rp.set_defaults(func=cmd_reprocess)

    sub.add_parser("status", help="ingest progress per state and championship").set_defaults(func=cmd_status)
    return p


# Commands that never open the database; everything else is checked against it before it runs.
_NO_DATABASE = frozenset({"classify", "decide", "limitations"})


def _migrations_path(settings: Settings) -> Path:
    path = Path(settings.migrations_dir)
    return path if path.is_absolute() or path.exists() else staleness.PROJECT_ROOT / path


def _check_not_stale(args: argparse.Namespace, settings: Settings) -> None:
    """Stop before a stale checkout reads or writes the database (see staleness.py)."""
    applied = None
    if args.command not in _NO_DATABASE and not getattr(args, "no_db", False):
        try:
            with _db(settings) as conn:
                applied = staleness.applied_migrations(conn)
        except Exception:
            applied = None  # unreachable: the command reports that itself
    migrations = _migrations_path(settings)
    # The deployed image must survive a rollback to an older release: `serve` only warns, and
    # `migrate` refuses only when it would add this checkout's own migrations to a newer schema
    # (an old branch's 025 onto a database at 043) - with nothing to add it is a no-op.
    allow = args.allow_stale or args.command == "serve" or (
        args.command == "migrate" and applied is not None
        and not staleness.pending_migrations(applied, migrations))
    found = staleness.guard(applied=applied, migrations_dir=migrations,
                            behind=staleness.commits_behind(), allow=allow)
    for problem in found:  # only reached when allowed: say it anyway
        print(f"warning: stale checkout: {problem}", file=sys.stderr)


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    _safe_stdout()
    settings = load_settings()
    configure_logging(args.log_level or settings.log_level, args.log_format or settings.log_format)
    try:
        _check_not_stale(args, settings)
    except staleness.StaleCheckout as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    return args.func(args, settings)


if __name__ == "__main__":
    sys.exit(main())
