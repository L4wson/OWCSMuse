"""Latency and memory of POST /ask over a fixed set of questions, against a LOCAL database.

    DATABASE_URL=postgresql://owcs:owcs@localhost:5432/owcsmuse python tools/bench_ask.py --out before.json
    python tools/bench_ask.py --compare before.json after.json

Every question goes through the whole request (parse, resolve, compile, evidence, attribution, link, JSON), one at a time.
It refuses a database that is not on this machine: a run asks the same slow questions hundreds of times. The responses are
kept in the output, and --compare says which of them changed: a speedup that changes an answer is not one.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import resource
import sys
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))          # owcsmuse, when it is not pip-installed

import psycopg  # noqa: E402

LOCAL = {"localhost", "127.0.0.1", "::1"}

QUESTIONS = [
    ("player leaders", "who had the most eliminations"),
    ("player leaders", "who has the best K/D"),
    ("player leaders", "most deaths per 10"),
    ("player leaders", "highest map win rate of any player"),
    ("player leaders by role", "most eliminations by a tank"),
    ("player leaders by role", "best K/D for a support"),
    ("player leaders by role", "most healing by a partner team support"),
    ("filtered leaders", "most eliminations in 2026"),
    ("filtered leaders", "most damage in stage 1 2025 in NA"),
    ("filtered leaders", "most eliminations on Ilios"),
    ("filtered leaders", "most deaths by a dps on control"),
    ("one player's stat", "sugarfree eliminations in 2025"),
    ("one player's stat", "zeruhh K/D"),
    ("one player's record", "sugarfree map record"),
    ("head to head", "sugarfree map record against zeruhh"),
    ("head to head", "Twisted Minds vs SpaceStation Gaming"),
    ("head to head", "Twisted Minds series record against SpaceStation Gaming"),
    ("head to head", "sugarfree vs Twisted Minds"),
    ("season comparison", "2025 Twisted Minds vs 2026 Twisted Minds"),
    ("team record", "Twisted Minds record"),
    ("team record", "Twisted Minds record in stage 2 2025"),
    ("team leaders", "team with the most series wins"),
    ("team leaders", "team with the highest map win rate in EMEA"),
    ("maps", "which map is played the most"),
    ("maps", "Twisted Minds win rate by map"),
    ("hero bans", "most banned hero in 2026"),
    ("team history", "what team is sugarfree on"),
    ("refusal", "which team has the best K/D"),
]


def percentile(values: list[float], p: float) -> float:
    """Nearest rank: always a latency that was really measured."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def run(runs: int, only: str | None) -> dict:
    from fastapi.testclient import TestClient

    from owcsmuse.api import create_app
    from owcsmuse.config import Settings

    url = os.environ.get("DATABASE_URL", "")
    host = psycopg.conninfo.conninfo_to_dict(url).get("host") if url else None
    if host not in LOCAL:
        raise SystemExit("bench_ask.py runs against a local database only: set DATABASE_URL to one on localhost")
    settings = Settings(_env_file=None, database_url=url, db_schema=os.environ.get("OWCS_DB_SCHEMA", "public"),
                        api_rate_burst=1_000_000, api_db_statement_timeout_seconds=120)

    statements = [0]
    execute = psycopg.Cursor.execute

    def counted(self, *args, **kwargs):
        statements[0] += 1
        return execute(self, *args, **kwargs)

    psycopg.Cursor.execute = counted
    out = []
    with TestClient(create_app(settings)) as client:
        def ask(question):
            r = client.post("/ask", json={"question": question})
            r.raise_for_status()
            return r.json()

        ask("Twisted Minds record")                          # the process's one-off work: imports, schema, names
        for kind, question in QUESTIONS:
            if only and only not in question:
                continue
            ask(question)                                    # what the planner and the page cache do once
            statements[0], times = 0, []
            for _ in range(runs):
                t0 = time.perf_counter()
                body = ask(question)
                times.append((time.perf_counter() - t0) * 1000)
            n = statements[0] / runs
            tracemalloc.start()                              # apart from the timed runs: tracing slows them
            ask(question)
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            out.append({"kind": kind, "question": question, "status": body["status"], "p50": percentile(times, 50),
                        "p95": percentile(times, 95), "statements": n, "peak_kb": peak / 1024, "times": times,
                        "answer": body})
            print(f"{percentile(times, 50):8.0f} {percentile(times, 95):8.0f} ms  {n:5.1f} stmts {peak / 1024:7.0f} KB  "
                  f"{body['status']:13} {question}", flush=True)
    return {"runs": runs, "max_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, "questions": out}


def compare(before: dict, after: dict) -> int:
    new = {q["question"]: q for q in after["questions"]}
    changed = []
    print("| type | question | p50 before | p50 after | p95 before | p95 after | statements | peak KB |\n|" + "---|" * 8)
    for a in before["questions"]:
        b = new.get(a["question"])
        if not b:
            continue
        print(f"| {a['kind']} | {a['question']} | {a['p50']:.0f} | {b['p50']:.0f} | {a['p95']:.0f} | {b['p95']:.0f} "
              f"| {a['statements']:.0f} -> {b['statements']:.0f} | {a['peak_kb']:.0f} -> {b['peak_kb']:.0f} |")
        if a["answer"] != b["answer"]:
            changed.append(a["question"])
    for name, d in (("before", before), ("after", after)):
        times = [t for q in d["questions"] for t in q["times"]]
        print(f"{name}: all questions p50 {percentile(times, 50):.0f} ms, p95 {percentile(times, 95):.0f} ms, "
              f"process max RSS {d['max_rss_mb']:.0f} MB")
    print("answers changed: " + (", ".join(changed) or "none"))
    return 1 if changed else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--only", help="only the questions containing this text")
    ap.add_argument("--out")
    ap.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"))
    args = ap.parse_args()
    if args.compare:
        return compare(*(json.loads(Path(p).read_text(encoding="utf-8")) for p in args.compare))
    result = run(args.runs, args.only)
    if args.out:
        Path(args.out).write_text(json.dumps(result), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
