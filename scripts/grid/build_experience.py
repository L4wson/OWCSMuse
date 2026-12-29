"""Who played in the Overwatch League and Overwatch Contenders, by year: Grid's prior-experience factor.

    python scripts/grid/build_experience.py                    # writes scope/grid_experience.json from held responses
    OWCS_LIQUIPEDIA_ENABLED=1 python scripts/grid/build_experience.py --fetch       # fetches them first

Read from the rosters on Liquipedia's team placements. A season is a calendar year on a roster as a player, not a coach.
Qualifiers and showmatches do not count. A League season needs a team that is on that year's League page: Contenders teams
were let into some 2023 League events. Players are named by Liquipedia page; `build_rarity.py` ties a page to a player
through the reviewed links in the warehouse, never by a similar name.

The fetch uses Muse's own Liquipedia client, so its rules hold: opt-in, the key only in the header, one strike on a 429, no retry.
Both competitions are over, so this is a one-time job. The responses are kept in `raw/grid_experience/` (never committed)
and an answered request is never sent again. Nothing is written to the database: it is read, read-only, for what the
nightly ingest has spent of the shared hourly allowance and for a 429 still in effect. Fetched 2026-12-29: 7 requests.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(REPO))

RAW_DIR = REPO / "raw" / "grid_experience"
OUT_PATH = REPO / "scope" / "grid_experience.json"
SERIES = {"Overwatch League": "league", "Overwatch Contenders": "contenders"}
PLAYER_KEY = re.compile(r"^p\d+$")         # p1, p2, ...: a player's page. c1 is a coach, p1dn a display name
PAGE = 500
MAX_REQUESTS = 15           # more than this means the query is wrong: stop and look
FIELDS = "pagename,series,tournament,startdate,date,liquipediatier,liquipediatiertype,placement,opponentname,opponenttype,opponentplayers"


class FileStore:
    """The client's store, on disk: one file a response. The budget and the last 429 also count the warehouse's."""

    def __init__(self, folder: Path, used_elsewhere: Any, last_429_elsewhere: Optional[tuple]) -> None:
        self.folder, self._used, self._last = folder, used_elsewhere, last_429_elsewhere

    def _all(self) -> list[dict[str, Any]]:
        files = sorted(self.folder.glob("*.json")) if self.folder.exists() else []
        return [json.loads(f.read_text(encoding="utf-8")) for f in files]

    def cached(self, endpoint: str, params: dict[str, Any]) -> Optional[dict[str, Any]]:
        for r in self._all():
            if r["endpoint"] == endpoint and r["params"] == params and r["status"] == 200 and r["payload"] and "error" not in r["payload"]:
                return {**r, "fetched_at": datetime.fromisoformat(r["fetched_at"])}
        return None

    def save(self, endpoint, params, status, payload, body_text, headers, fetched_at) -> int:
        self.folder.mkdir(parents=True, exist_ok=True)
        number = len(list(self.folder.glob("*.json"))) + 1
        (self.folder / f"{number:03d}.json").write_text(json.dumps(
            {"id": number, "endpoint": endpoint, "params": params, "status": status, "payload": payload, "body_text": body_text,
             "headers": headers, "fetched_at": fetched_at.isoformat()}, ensure_ascii=False), encoding="utf-8")
        return number

    def used_in_window(self, now: datetime, window: timedelta):
        mine = [t for r in self._all() if (t := datetime.fromisoformat(r["fetched_at"])) > now - window]
        used, oldest = self._used
        return used + len(mine), min([t for t in (oldest, *mine) if t], default=None)

    def last_rate_limit(self):
        from owcsmuse.liquipedia.store import retry_after_seconds
        mine = [(datetime.fromisoformat(r["fetched_at"]), retry_after_seconds(r["headers"])) for r in self._all() if r["status"] == 429]
        return max([x for x in (self._last, *mine) if x], key=lambda x: x[0], default=None)


def request(series: str, offset: int) -> dict[str, Any]:
    return {"conditions": f"[[series::{series}]] AND [[opponenttype::team]]", "query": FIELDS,
            "order": "date ASC, pagename ASC, objectname ASC", "limit": PAGE, "offset": offset}


def experience(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, list[int]]]:
    """page -> {"league": [years], "contenders": [years]}, from team placement rows."""
    rows = [r for r in rows if r.get("series") in SERIES]
    year_of = {r["pagename"]: int(r["pagename"].split("/")[1]) for r in rows}
    league_teams = {(year_of[r["pagename"]], r["opponentname"]) for r in rows
                    if r["series"] == "Overwatch League" and r["pagename"].count("/") == 1}
    found: dict[str, dict[str, set[int]]] = defaultdict(lambda: {"league": set(), "contenders": set()})
    for r in rows:
        if r.get("liquipediatiertype") in ("Qualifier", "Showmatch") or str(r.get("liquipediatier")) == "-1":
            continue
        year = year_of[r["pagename"]]
        if r["series"] == "Overwatch League" and (year, r["opponentname"]) not in league_teams:
            continue
        for key, page in (r.get("opponentplayers") or {}).items():       # an empty roster comes as []
            if PLAYER_KEY.match(key) and page:
                found[page.replace(" ", "_")][SERIES[r["series"]]].add(year)
    return {page: {k: sorted(v) for k, v in years.items()} for page, years in sorted(found.items())}


def fetch() -> None:
    from db import connect_readonly

    from owcsmuse.config import load_settings
    from owcsmuse.liquipedia.client import LiquipediaClient
    from owcsmuse.liquipedia.store import retry_after_seconds
    conn = connect_readonly()
    try:
        row = conn.execute("SELECT count(*) AS n, min(fetched_at) AS oldest FROM raw_payloads WHERE source = 'liquipedia' "
                           "AND fetched_at > now() - interval '1 hour'").fetchone()
        last = conn.execute("SELECT fetched_at, headers FROM raw_payloads WHERE source = 'liquipedia' AND http_status = 429 "
                            "ORDER BY fetched_at DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    store = FileStore(RAW_DIR, (row["n"], row["oldest"]), last and (last["fetched_at"], retry_after_seconds(last["headers"])))
    s = load_settings()
    client = LiquipediaClient(s.liquipedia_api_key.get_secret_value() if s.liquipedia_api_key else None, store,
                              base_url=s.liquipedia_base_url, wiki=s.liquipedia_wiki, hourly_budget=s.liquipedia_hourly_budget,
                              min_interval=s.liquipedia_min_interval)
    print(f"budget: {client.budget_state()}, blocked until: {client.blocked_until()}")
    for series in SERIES:
        offset = 0
        while True:
            if client.sent >= MAX_REQUESTS:
                raise SystemExit(f"stopped after {client.sent} requests: more than this query should need")
            got = client.get("placement", request(series, offset))
            print(f"{series}, from {offset}: {len(got.rows)} rows{' (already held)' if got.from_cache else ''}")
            if len(got.rows) < PAGE:
                break
            offset += PAGE
    print(f"requests sent: {client.sent}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Write scope/grid_experience.json from Liquipedia's League and Contenders rosters.")
    p.add_argument("--fetch", action="store_true", help="first fetch what is not held (needs OWCS_LIQUIPEDIA_ENABLED=1)")
    args = p.parse_args(argv)
    if args.fetch:
        fetch()
    held = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(RAW_DIR.glob("*.json"))]
    rows = [row for r in held if r["status"] == 200 for row in (r["payload"] or {}).get("result") or []]
    if not rows:
        raise SystemExit(f"no responses in {RAW_DIR.relative_to(REPO)}: run with --fetch first")
    pages = experience(rows)
    head = {"note": "Years each player was on an Overwatch League or Overwatch Contenders roster, by Liquipedia page, from "
                    "Liquipedia's team placements. Written by scripts/grid/build_experience.py; never edit it by hand.",
            "license": "CC-BY-SA 3.0", "license_url": "https://creativecommons.org/licenses/by-sa/3.0/",
            "source": "https://liquipedia.net/overwatch/", "fetched_at": max(r["fetched_at"] for r in held)[:10]}
    lines = ",\n".join(f"  {json.dumps(page, ensure_ascii=False)}: {json.dumps(years)}" for page, years in pages.items())
    OUT_PATH.write_text(json.dumps(head, indent=1, ensure_ascii=False)[:-2] + ',\n "pages": {\n' + lines + "\n }\n}\n", encoding="utf-8")
    print(f"wrote {OUT_PATH.relative_to(REPO)}: {len(pages)} players, {sum(bool(y['league']) for y in pages.values())} with a League season")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
