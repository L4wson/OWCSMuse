"""End-to-end collector tests against a real Postgres.

Skipped unless OWCS_TEST_DATABASE_URL is set. Objects are created in a scratch
schema named by OWCS_TEST_SCHEMA (default `owcs_test`), never in `public`.
The test drops and recreates that schema at the start of every test, so the
role must be allowed to create schemas. FACEIT is never contacted: a fake
client serves the captured fixtures.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from owcsmuse.collector import Collector
from owcsmuse.config import Settings
from owcsmuse.db import RawPayloadStore, connect, migrate
from owcsmuse.faceit.client import FaceitClientError, FaceitNotFound, FaceitRetryExhausted, FetchResult, ListResult

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    with open(FIXTURES / name, encoding="utf-8") as f:
        return json.load(f)


DB_URL = os.environ.get("OWCS_TEST_DATABASE_URL")
SCHEMA = os.environ.get("OWCS_TEST_SCHEMA", "owcs_test")
MIGRATIONS = os.path.join(os.path.dirname(__file__), "..", "migrations")
pytestmark = pytest.mark.skipif(not DB_URL, reason="OWCS_TEST_DATABASE_URL not set")

CHAMP = "f57f9c5f-7840-4a49-8c32-24682dece3fc"
FLIP = "1-76fe2bd0-4ddd-4c66-be08-0d495a2bb364"      # list says faction2 2-0, detail says faction1 3-1
PLAIN = "1-7553f194-b7d7-4bc9-bda4-3484592e014f"     # list and detail agree
TWISTED_MINDS = "2b9f2e7a-f91a-4597-b2fa-d413eaed605e"


class FakeClient:
    """Serves fixtures through the same interface as FaceitClient, storing raw payloads like the real one."""

    def __init__(self, sink: RawPayloadStore, stats_404: set[str] | None = None):
        self.sink = sink
        self.stats_404 = stats_404 or set()
        self.calls: list[str] = []
        self.list_items = [load_fixture("list_item_bo5_first_map_result.json"), load_fixture("list_item_bo5_4rounds.json")]
        self.details = {FLIP: load_fixture("match_detail_bo5_flip.json"), PLAIN: load_fixture("match_detail_bo5_4rounds.json")}
        self.stats = {FLIP: load_fixture("match_stats_bo5_flip.json"), PLAIN: load_fixture("match_stats_bo5_4rounds.json")}

    def _fetch(self, endpoint, payload, match_id=None, championship_id=None, status=200):
        self.calls.append(endpoint)
        now = datetime.now(timezone.utc)
        raw_id = self.sink.store(endpoint=endpoint, params={}, http_status=status, payload=payload, body_text=None,
                                 fetched_at=now, match_id=match_id, championship_id=championship_id)
        return FetchResult(endpoint, {}, status, payload, raw_id, now)

    def list_championship_matches(self, championship_id, match_type="all"):
        res = self._fetch(f"/championships/{championship_id}/matches", {"items": self.list_items}, championship_id=championship_id)
        return ListResult(items=list(self.list_items), pages=1, truncated=False, raw_ids=[res.raw_id])

    def get_match(self, match_id):
        return self._fetch(f"/matches/{match_id}", self.details[match_id], match_id=match_id)

    def get_match_stats(self, match_id):
        if match_id in self.stats_404:
            self._fetch(f"/matches/{match_id}/stats", {"errors": [{"message": "not found"}]}, match_id=match_id, status=404)
            raise FaceitNotFound(404, f"/matches/{match_id}/stats")
        return self._fetch(f"/matches/{match_id}/stats", self.stats[match_id], match_id=match_id)


@pytest.fixture
def db():
    assert SCHEMA != "public", "OWCS_TEST_SCHEMA must be a scratch schema, never public"
    admin = connect(DB_URL, autocommit=True, schema=SCHEMA)
    admin.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    admin.close()

    conn = connect(DB_URL, schema=SCHEMA)
    raw_conn = connect(DB_URL, autocommit=True, schema=SCHEMA)
    migrate(conn, MIGRATIONS, SCHEMA)
    yield conn, raw_conn
    conn.close()
    raw_conn.close()


def _settings() -> Settings:
    return Settings(_env_file=None, faceit_api_key="x", database_url=DB_URL)


def _seed_championship(conn):
    with conn.cursor() as cur:
        cur.execute("INSERT INTO organizers (organizer_id, name) VALUES ('org1', 'OWCS')")
        cur.execute(
            "INSERT INTO championships (championship_id, organizer_id, name, include) VALUES (%s, 'org1', 'EMEA S1 Main', true)",
            (CHAMP,),
        )
    conn.commit()


def _one(conn, sql, *params):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    conn.commit()
    return row


def _counts(conn):
    return {
        t: _one(conn, f"SELECT count(*) AS n FROM {t}")["n"]
        for t in ("matches", "match_rounds", "match_players", "match_rosters", "match_map_picks", "players",
                  "player_nicknames", "teams", "team_names")
    }


def test_migrations_apply_once(db):
    conn, _ = db
    assert migrate(conn, MIGRATIONS, SCHEMA) == []
    n_files = len([f for f in os.listdir(MIGRATIONS) if f.endswith(".sql")])
    assert _one(conn, "SELECT count(*) AS n FROM schema_migrations")["n"] == n_files
    # everything landed in the scratch schema, nothing leaked into public
    tables = conn.execute(
        "SELECT table_schema, table_name FROM information_schema.tables WHERE table_name = 'matches'").fetchall()
    conn.commit()
    assert [t["table_schema"] for t in tables if t["table_name"] == "matches"].count(SCHEMA) == 1


def test_list_then_detail_overwrites_first_map_result_and_is_idempotent(db):
    conn, raw_conn = db
    _seed_championship(conn)
    sink = RawPayloadStore(raw_conn)
    client = FakeClient(sink)
    col = Collector(conn, client, _settings(), sink)

    # ---- LIST
    ls = col.run_list()
    assert ls.matches_inserted == 2 and ls.matches_updated == 0
    row = _one(conn, "SELECT * FROM matches WHERE match_id = %s", FLIP)
    assert row["ingest_state"] == "stub" and row["result_source"] == "list"
    assert (row["winner_faction"], row["faction1_score"], row["faction2_score"]) == ("faction2", 0, 2)
    assert row["list_winner_faction"] == "faction2"
    assert _one(conn, "SELECT list_completed_at, list_truncated FROM championships WHERE championship_id=%s", CHAMP)["list_completed_at"]

    # ---- DETAIL
    ds = col.run_detail()
    assert ds.selected == 2 and ds.complete == 2 and ds.failed == 0
    assert ds.result_flips == 1

    row = _one(conn, "SELECT * FROM matches WHERE match_id = %s", FLIP)
    assert row["ingest_state"] == "complete" and row["result_source"] == "detail"
    assert (row["winner_faction"], row["faction1_score"], row["faction2_score"]) == ("faction1", 3, 1)
    assert row["winner_team_id"] == TWISTED_MINDS
    assert row["result_flipped"] is True
    assert (row["list_winner_faction"], row["list_faction1_score"], row["list_faction2_score"]) == ("faction2", 0, 2)
    assert row["maps_picked"] == 5 and row["maps_played"] == 4
    assert row["detail_raw_id"] and row["stats_raw_id"]

    plain = _one(conn, "SELECT result_flipped, maps_played, maps_picked FROM matches WHERE match_id = %s", PLAIN)
    assert plain["result_flipped"] is False and (plain["maps_played"], plain["maps_picked"]) == (4, 5)

    rounds = _one(conn, "SELECT count(*) AS n FROM match_rounds WHERE match_id = %s", FLIP)["n"]
    assert rounds == 4
    modes = [r["game_mode"] for r in conn.execute(
        "SELECT game_mode FROM match_rounds WHERE match_id=%s ORDER BY round_number", (FLIP,)).fetchall()]
    conn.commit()
    assert modes == ["Control", "Hybrid", "Push", "Flashpoint"]
    assert _one(conn, "SELECT count(*) AS n FROM match_players WHERE match_id = %s", FLIP)["n"] == 40
    joined = _one(conn, """
        SELECT count(*) AS n FROM match_players mp
        JOIN match_rounds r ON (r.match_id, r.round_number) = (mp.match_id, mp.round_number)
        WHERE mp.match_id = %s AND mp.team_id IN (r.team1_team_id, r.team2_team_id)""", FLIP)["n"]
    assert joined == 40
    totals = _one(conn, "SELECT maps_played, maps_won FROM match_player_totals WHERE match_id=%s AND player_id=%s",
                  FLIP, "92695183-d00e-4c31-9707-ff9d8500f52a")
    assert (totals["maps_played"], totals["maps_won"]) == (4, 3)

    before = _counts(conn)
    raw_before = _one(conn, "SELECT count(*) AS n, sum(times_seen) AS seen FROM raw_payloads")

    # ---- re-run everything: no duplicates, detail result survives a fresh LIST that still says first-map
    col.run_list()
    row = _one(conn, "SELECT winner_faction, result_source, ingest_state FROM matches WHERE match_id = %s", FLIP)
    assert row["winner_faction"] == "faction1" and row["result_source"] == "detail"
    assert row["ingest_state"] == "complete"  # status unchanged => not re-queued
    assert col.run_detail().selected == 0     # nothing pending: resumable state honoured
    col.run_detail(refresh=True)
    assert _counts(conn) == before
    # every request is still recorded: identical responses as a sighting of the stored one (050), not a copy
    raw_after = _one(conn, "SELECT count(*) AS n, sum(times_seen) AS seen FROM raw_payloads")
    assert raw_after["n"] == raw_before["n"] and raw_after["seen"] > raw_before["seen"]


def test_resume_processes_only_pending_and_respects_limit(db):
    conn, raw_conn = db
    _seed_championship(conn)
    sink = RawPayloadStore(raw_conn)
    client = FakeClient(sink)
    col = Collector(conn, client, _settings(), sink)
    col.run_list()

    first = col.run_detail(limit=1)
    assert first.selected == 1
    states = {r["match_id"]: r["ingest_state"] for r in conn.execute("SELECT match_id, ingest_state FROM matches").fetchall()}
    conn.commit()
    assert sorted(states.values()) == ["complete", "stub"]

    client.calls.clear()
    second = col.run_detail()
    assert second.selected == 1 and second.complete == 1
    assert not any(c.startswith(f"/matches/{next(m for m, s in states.items() if s == 'complete')}") for c in client.calls)


def test_stats_404_marks_failed_and_retry_flag_reprocesses(db):
    conn, raw_conn = db
    _seed_championship(conn)
    sink = RawPayloadStore(raw_conn)
    client = FakeClient(sink, stats_404={PLAIN})
    col = Collector(conn, client, _settings(), sink)
    col.run_list()
    ds = col.run_detail()
    assert ds.complete == 1 and ds.result_only == 1 and ds.failed == 0
    row = _one(conn, "SELECT ingest_state, ingest_error, winner_faction, result_source FROM matches WHERE match_id=%s", PLAIN)
    # series result known, map stats absent on FACEIT: kept for team records, retried with --include-failed
    assert row["ingest_state"] == "result_only" and "404" in row["ingest_error"]
    assert row["result_source"] == "detail" and row["winner_faction"] == "faction1"  # detail still applied
    assert _one(conn, "SELECT count(*) AS n FROM match_rounds WHERE match_id=%s", PLAIN)["n"] == 0

    assert col.run_detail().selected == 0
    client.stats_404.clear()
    ds = col.run_detail(include_failed=True)
    assert ds.selected == 1 and ds.complete == 1
    assert _one(conn, "SELECT count(*) AS n FROM match_rounds WHERE match_id=%s", PLAIN)["n"] == 4


# ---- a match FACEIT could not serve once is asked for again by a plain run, for a week

def _played(conn, match_id, days_ago):
    """Move a match in time: the captured ones are from 2024, long past the retry window."""
    with conn.cursor() as cur:
        cur.execute("""UPDATE matches SET started_at = now() - make_interval(days => %(d)s),
                              finished_at = now() - make_interval(days => %(d)s), created_at = now() - make_interval(days => %(d)s)
                        WHERE match_id = %(m)s""", {"d": days_ago, "m": match_id})
    conn.commit()


def _collected(db, **client_args):
    conn, raw_conn = db
    _seed_championship(conn)
    sink = RawPayloadStore(raw_conn)
    client = FakeClient(sink, **client_args)
    return conn, client, Collector(conn, client, _settings(), sink)


def _state(conn, match_id):
    return _one(conn, """SELECT ingest_state, ingest_error, maps_played,
                                (SELECT count(*) FROM match_rounds r WHERE r.match_id = m.match_id) AS rounds
                           FROM matches m WHERE match_id = %s""", match_id)


@pytest.mark.parametrize("error", [FaceitRetryExhausted(503, "/m"), FaceitClientError(403, "/m")], ids=["503", "403"])
def test_a_match_that_failed_one_night_is_fetched_the_next(db, monkeypatch, error):
    """Audit finding 1: `failed` was left out of every plain run, so one bad response lost the match for good."""
    conn, client, col = _collected(db)
    col.run_list()

    def down(match_id):
        raise error
    with monkeypatch.context() as m:
        m.setattr(client, "get_match", down)
        if isinstance(error, FaceitRetryExhausted):
            with pytest.raises(FaceitRetryExhausted):
                col.run_detail(limit=1)
        else:
            assert col.run_detail(limit=1).failed == 1
    failed = _one(conn, "SELECT match_id FROM matches WHERE ingest_state = 'failed'")["match_id"]
    assert failed in col.pending_match_ids()
    col.run_detail()
    assert _state(conn, failed)["ingest_state"] == "complete"


def test_a_failed_match_leaves_the_retries_after_a_week(db):
    conn, _client, col = _collected(db)
    col.run_list()
    for days, retried in ((6, True), (8, False)):
        with conn.cursor() as cur:
            cur.execute("UPDATE matches SET ingest_state = 'failed' WHERE match_id = %s", (PLAIN,))
        conn.commit()
        _played(conn, PLAIN, days)
        assert (PLAIN in col.pending_match_ids()) is retried, f"{days} days after the match"


def test_stats_that_arrive_a_day_late_are_picked_up(db):
    """Audit finding 1: FACEIT's stats lag the result, and a 404 that first night made the series result_only for good."""
    conn, client, col = _collected(db, stats_404={PLAIN})
    col.run_list()
    col.run_detail()
    assert _state(conn, PLAIN)["ingest_state"] == "result_only"
    _played(conn, PLAIN, 1)
    client.stats_404.clear()
    assert col.run_detail().complete == 1
    assert (_state(conn, PLAIN)["ingest_state"], _state(conn, PLAIN)["rounds"]) == ("complete", 4)


def test_retrying_a_result_only_series_never_costs_it_what_it_holds(db, monkeypatch):
    """The retry asks again about a series that already counts in team records, maybe with Liquipedia's maps: whatever
    comes back, it keeps its state, its maps and its map count."""
    conn, client, col = _collected(db, stats_404={PLAIN})
    col.run_list()
    col.run_detail()
    with conn.cursor() as cur:      # as liquipedia enrich leaves it
        cur.execute("""INSERT INTO match_rounds (match_id, round_number, map_name, game_mode, source)
                       VALUES (%s, 1, 'Ilios', 'Control', 'liquipedia')""", (PLAIN,))
        cur.execute("UPDATE matches SET maps_played = 1 WHERE match_id = %s", (PLAIN,))
    conn.commit()
    _played(conn, PLAIN, 1)
    held = ("result_only", 1, 1)

    def now_held():
        s = _state(conn, PLAIN)
        return s["ingest_state"], s["maps_played"], s["rounds"]

    assert col.run_detail().selected == 1
    assert now_held() == held, "stats still 404"
    client.stats_404.clear()
    client.stats[PLAIN] = {"rounds": []}
    _played(conn, PLAIN, 1)
    col.run_detail()
    assert now_held() == held, "stats 200 with no rounds"

    def forbidden(match_id):
        raise FaceitClientError(403, "/m")
    monkeypatch.setattr(client, "get_match", forbidden)
    _played(conn, PLAIN, 1)
    assert col.run_detail().failed == 1, "the run still says a fetch failed"
    assert now_held() == held, "detail 403"


# ---- stats that come back empty never replace the maps already held

@pytest.mark.parametrize("payload", [{"rounds": []}, {}], ids=["empty rounds", "no rounds key"])
def test_an_empty_stats_response_does_not_wipe_a_complete_match(db, payload):
    """Audit finding 8: a 200 with `rounds: []` deleted the four stored maps and marked the match failed."""
    conn, client, col = _collected(db)
    col.run_list()
    col.run_detail()
    before = _counts(conn)
    assert _state(conn, PLAIN)["rounds"] == 4
    client.stats[PLAIN] = payload
    col.process_match(PLAIN)
    after = _state(conn, PLAIN)
    assert (after["ingest_state"], after["maps_played"], after["rounds"]) == ("complete", 4, 4)
    assert "empty rounds" in after["ingest_error"]
    assert _counts(conn) == before


def test_reprocess_from_raw_payloads_without_client(db):
    conn, raw_conn = db
    _seed_championship(conn)
    sink = RawPayloadStore(raw_conn)
    col = Collector(conn, FakeClient(sink), _settings(), sink)
    col.run_list()
    col.run_detail()
    with conn.cursor() as cur:
        cur.execute("DELETE FROM match_rounds")
        cur.execute("UPDATE matches SET winner_faction = NULL, maps_played = NULL")
    conn.commit()

    offline = Collector(conn, None, _settings(), sink)
    rs = offline.reprocess()
    assert rs.selected == 2 and rs.complete == 2
    row = _one(conn, "SELECT winner_faction, maps_played FROM matches WHERE match_id=%s", FLIP)
    assert (row["winner_faction"], row["maps_played"]) == ("faction1", 4)
    assert _one(conn, "SELECT count(*) AS n FROM match_rounds")["n"] == 8


def test_reprocess_leaves_a_result_only_match_holding_its_result(db):
    """A result_only match has no stored stats payload to re-apply (FACEIT answered 404, and only 200s are kept).
    Reprocessing it would demote it to 'failed' and drop its series from every record, so reprocess skips it."""
    conn, raw_conn = db
    _seed_championship(conn)
    sink = RawPayloadStore(raw_conn)
    col = Collector(conn, FakeClient(sink, stats_404={PLAIN}), _settings(), sink)
    col.run_list()
    col.run_detail()
    assert _one(conn, "SELECT ingest_state FROM matches WHERE match_id=%s", PLAIN)["ingest_state"] == "result_only"

    rs = Collector(conn, None, _settings(), sink).reprocess()

    assert rs.selected == 1 and rs.complete == 1 and rs.failed == 0  # FLIP only
    assert _one(conn, "SELECT ingest_state FROM matches WHERE match_id=%s", PLAIN)["ingest_state"] == "result_only"
    assert _one(conn, "SELECT has_result(ingest_state) AS r FROM matches WHERE match_id=%s", PLAIN)["r"] is True


def test_player_identity_is_guid_with_nickname_history(db):
    conn, raw_conn = db
    _seed_championship(conn)
    sink = RawPayloadStore(raw_conn)
    client = FakeClient(sink)
    # Same GUID, later match, new nickname
    later = load_fixture("match_detail_bo5_4rounds.json")
    later["started_at"] = later["started_at"] + 86400 * 30
    later["teams"]["faction1"]["roster"][0]["nickname"] = "KSAA_renamed"
    client.details[PLAIN] = later
    col = Collector(conn, client, _settings(), sink)
    col.run_list()
    col.run_detail()

    pid = "92695183-d00e-4c31-9707-ff9d8500f52a"
    p = _one(conn, "SELECT nickname, first_seen_at, last_seen_at FROM players WHERE player_id=%s", pid)
    assert p["nickname"] == "KSAA_renamed"
    assert p["first_seen_at"] < p["last_seen_at"]
    hist = conn.execute("SELECT nickname FROM player_nicknames WHERE player_id=%s ORDER BY first_seen_at", (pid,)).fetchall()
    conn.commit()
    assert [h["nickname"] for h in hist] == ["KSAA0", "KSAA_renamed"]
    assert _one(conn, "SELECT count(*) AS n FROM players WHERE player_id=%s", pid)["n"] == 1
    assert _one(conn, "SELECT count(*) AS n FROM match_rosters WHERE player_id=%s", pid)["n"] == 2


def test_status_changed_in_list_requeues_match(db):
    conn, raw_conn = db
    _seed_championship(conn)
    sink = RawPayloadStore(raw_conn)
    client = FakeClient(sink)
    col = Collector(conn, client, _settings(), sink)
    col.run_list()
    col.run_detail()
    client.list_items[1] = dict(client.list_items[1], status="ONGOING")
    col.run_list()
    assert _one(conn, "SELECT ingest_state FROM matches WHERE match_id=%s", PLAIN)["ingest_state"] == "stub"
    assert _one(conn, "SELECT ingest_state FROM matches WHERE match_id=%s", FLIP)["ingest_state"] == "complete"


def test_a_bracket_bye_is_skipped_at_list_and_at_detail_and_never_reaches_the_facts(db):
    """FACEIT models an empty bracket slot as a 'bye' faction and scores the real team 1-0. It is not a series."""
    conn, raw_conn = db
    _seed_championship(conn)
    sink = RawPayloadStore(raw_conn)
    client = FakeClient(sink)
    bye_id = "1-00000000-0000-0000-0000-00000000b7e0"
    item = load_fixture("list_item_bo5_4rounds.json")
    item = dict(item, match_id=bye_id, teams=dict(item["teams"]))
    item["teams"]["faction2"] = dict(item["teams"]["faction2"], faction_id="bye", name="bye")
    detail = load_fixture("match_detail_bo5_4rounds.json")
    detail = dict(detail, match_id=bye_id, teams=dict(detail["teams"]))
    detail["teams"]["faction2"] = dict(detail["teams"]["faction2"], faction_id="bye", name="bye")
    client.list_items.append(item)
    client.details[bye_id] = detail
    client.stats_404.add(bye_id)  # FACEIT has no map stats for a bye: the shape that used to become 'result_only'
    col = Collector(conn, client, _settings(), sink)
    col.run_list()
    assert _one(conn, "SELECT ingest_state FROM matches WHERE match_id=%s", bye_id)["ingest_state"] == "skipped"
    col.run_detail(refresh=True)
    row = _one(conn, "SELECT ingest_state, ingest_error FROM matches WHERE match_id=%s", bye_id)
    assert row["ingest_state"] == "skipped" and row["ingest_error"].startswith("bye:")
    assert _one(conn, "SELECT count(*) AS n FROM fact_team_matches WHERE match_id=%s", bye_id)["n"] == 0
    # the two real fixture matches are unaffected
    assert _one(conn, "SELECT count(*) AS n FROM matches WHERE ingest_state='complete'")["n"] == 2


def test_migration_021_reclassifies_existing_bye_rows_and_is_idempotent(db):
    conn, _ = db
    _seed_championship(conn)
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO teams (team_id, name) VALUES ('bye', 'bye'), ('t1', 'Real')""")
        cur.execute("""INSERT INTO matches (match_id, championship_id, status, ingest_state, faction1_team_id, faction2_team_id,
                                            faction1_name, faction2_name, faction1_score, faction2_score)
                       VALUES ('m-bye', %s, 'FINISHED', 'result_only', 't1', 'bye', 'Real', 'bye', 1, 0),
                              ('m-real', %s, 'FINISHED', 'result_only', 't1', 't1', 'Real', 'Real', 1, 0)""", (CHAMP, CHAMP))
    conn.commit()
    sql = open(os.path.join(MIGRATIONS, "021_bye_is_not_a_match.sql"), encoding="utf-8").read()
    for _ in range(2):
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()
    assert _one(conn, "SELECT ingest_state FROM matches WHERE match_id='m-bye'")["ingest_state"] == "skipped"
    assert _one(conn, "SELECT ingest_state FROM matches WHERE match_id='m-real'")["ingest_state"] == "result_only"


def test_an_unchanged_faceit_response_is_recorded_as_seen_not_stored_again(db):
    """050: the nightly re-listing stored identical pages every night (170 MB by 2026-11-03)."""
    _, raw_conn = db
    sink = RawPayloadStore(raw_conn)
    t0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
    page = {"items": [{"match_id": "1-a", "status": "FINISHED"}]}
    first = sink.store(endpoint="/championships/c/matches", params={"offset": 0}, http_status=200, payload=page,
                       body_text=None, fetched_at=t0, championship_id="c")
    again = sink.store(endpoint="/championships/c/matches", params={"offset": 0}, http_status=200, payload=dict(page),
                       body_text=None, fetched_at=t0 + timedelta(days=1), championship_id="c")
    assert again == first
    row = _one(raw_conn, "SELECT times_seen, last_seen_at, fetched_at FROM raw_payloads WHERE id = %s", first)
    assert row["times_seen"] == 2 and row["last_seen_at"] == t0 + timedelta(days=1) and row["fetched_at"] == t0
    # another page, a changed page, and a change back are each stored: every distinct version is kept
    other = sink.store(endpoint="/championships/c/matches", params={"offset": 100}, http_status=200, payload=page,
                       body_text=None, fetched_at=t0)
    changed = {"items": [{"match_id": "1-a", "status": "FINISHED"}, {"match_id": "1-b", "status": "FINISHED"}]}
    v2 = sink.store(endpoint="/championships/c/matches", params={"offset": 0}, http_status=200, payload=changed,
                    body_text=None, fetched_at=t0 + timedelta(days=2))
    back = sink.store(endpoint="/championships/c/matches", params={"offset": 0}, http_status=200, payload=page,
                      body_text=None, fetched_at=t0 + timedelta(days=3))
    assert len({first, other, v2, back}) == 4
    # an error is never folded, and Liquipedia responses always count as a request
    e1 = sink.store(endpoint="/matches/1-a/stats", params={}, http_status=404, payload={"errors": []}, body_text=None,
                    fetched_at=t0, match_id="1-a")
    e2 = sink.store(endpoint="/matches/1-a/stats", params={}, http_status=404, payload={"errors": []}, body_text=None,
                    fetched_at=t0, match_id="1-a")
    lp1 = sink.store(endpoint="match", params={"q": 1}, http_status=200, payload={"result": []}, body_text=None,
                     fetched_at=t0, source="liquipedia")
    lp2 = sink.store(endpoint="match", params={"q": 1}, http_status=200, payload={"result": []}, body_text=None,
                     fetched_at=t0, source="liquipedia")
    assert e1 != e2 and lp1 != lp2


def test_a_championship_found_in_a_players_history_gets_its_own_region(db):
    """Each row was stored with the classification of the last item read, so an NA stage could be filed under EMEA."""
    from types import SimpleNamespace

    from owcsmuse.crawl import Crawler, CrawlStats

    conn, _ = db
    at = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp())

    def item(i, championship, name):
        side = lambda f: {"team_id": f"t{i}{f}", "nickname": f, "players": [{"player_id": "p1", "nickname": "x"}] if f == "a" else []}  # noqa: E731
        return {"match_id": f"1-{i}", "competition_id": championship, "competition_name": name, "started_at": at + i, "finished_at": at + i + 9,
                "status": "finished", "organizer_id": "o1", "region": "US", "game_id": "ow2", "teams": {"faction1": side("a"), "faction2": side("b")}}

    pages = [[item(1, "c-na", "S9 NA OWCS Central - Regular Season"), item(2, "c-emea", "S9 EMEA OWCS Central - Regular Season"),
              item(3, "c-other", "A cup that is not OWCS")], []]
    client = SimpleNamespace(player_history=lambda *a: SimpleNamespace(payload={"items": pages.pop(0) if pages else []}))
    crawler = Crawler(conn, client, Settings(_env_file=None, faceit_api_key="x", database_url=DB_URL))
    crawler.seed_players(["p1"])
    crawler.crawl_player({"player_id": "p1"}, 0, None, CrawlStats())
    rows = conn.execute("SELECT championship_id, derived_region FROM championships ORDER BY 1").fetchall()
    assert [(r["championship_id"], r["derived_region"]) for r in rows] == [("c-emea", "EMEA"), ("c-na", "NA")]
