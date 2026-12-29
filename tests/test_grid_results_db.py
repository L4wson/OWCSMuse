"""Stored Grid results against a real Postgres: one row a game, the comparison, the ceiling (needs OWCS_TEST_DATABASE_URL)."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from owcsmuse.db import connect, migrate
from owcsmuse.grid.results import Result, record_and_compare

DB_URL = os.environ.get("OWCS_TEST_DATABASE_URL")
SCHEMA = os.environ.get("OWCS_TEST_SCHEMA", "owcs_test") + "_grid"
pytestmark = pytest.mark.skipif(not DB_URL, reason="OWCS_TEST_DATABASE_URL not set")


@pytest.fixture(scope="module")
def schema():
    admin = connect(DB_URL, autocommit=True, schema=SCHEMA)
    admin.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    conn = connect(DB_URL, schema=SCHEMA)
    migrate(conn, Path(__file__).resolve().parents[1] / "migrations", SCHEMA)
    yield conn
    conn.close()
    admin.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    admin.close()


@pytest.fixture
def db(schema):
    schema.execute("DELETE FROM grid_results")
    schema.commit()
    return schema


def played(rarity: int, score: int = 5, used: int = 9, puzzle: int = 1, game_id=None) -> Result:
    return Result(puzzle, game_id or uuid4(), score, rarity, used)


def test_the_first_to_finish_has_nobody_to_be_compared_with(db):
    assert record_and_compare(db, played(100)) == {"finished": 1, "recorded": True, "rarer_than": None, "scored_higher_than": None}


def test_a_result_is_compared_with_the_others_of_its_puzzle_and_a_tie_is_not_a_win(db):
    for rarity, score in ((100, 4), (200, 5), (300, 5), (400, 6)):
        record_and_compare(db, played(rarity, score))
    record_and_compare(db, played(0, 0, puzzle=2))          # another puzzle's game counts for nothing here
    # below 300: 100 and 200, of four others; below a score of 5: one of four
    assert record_and_compare(db, played(300, 5)) == {"finished": 5, "recorded": True, "rarer_than": 50, "scored_higher_than": 25}


def test_reloading_the_end_screen_counts_a_game_once_and_keeps_its_first_result(db):
    record_and_compare(db, played(100))
    game = uuid4()
    first = record_and_compare(db, played(200, game_id=game))
    assert record_and_compare(db, played(200, game_id=game)) == first
    assert first["finished"] == 2 and first["rarer_than"] == 100
    record_and_compare(db, played(900, 9, game_id=game))
    assert db.execute("SELECT board_rarity FROM grid_results WHERE game_id = %s", (game,)).fetchone()["board_rarity"] == 200


def test_a_game_ended_without_a_guess_is_not_a_result(db):
    record_and_compare(db, played(100))
    assert record_and_compare(db, played(0, 0, used=0)) == {
        "finished": 1, "recorded": False, "rarer_than": None, "scored_higher_than": None}
    assert db.execute("SELECT count(*) AS n FROM grid_results").fetchone()["n"] == 1


def test_past_the_daily_ceiling_a_game_is_compared_but_not_stored(db):
    record_and_compare(db, played(100), max_per_day=1)
    assert record_and_compare(db, played(200), max_per_day=1) == {
        "finished": 1, "recorded": False, "rarer_than": 100, "scored_higher_than": 0}


def test_the_table_refuses_an_impossible_row_and_holds_nothing_about_the_player(db):
    for bad in (played(901), played(1, 10), played(1, 5, used=4)):
        with pytest.raises(psycopg.errors.CheckViolation):
            record_and_compare(db, bad)
        db.rollback()
    columns = {r["column_name"] for r in db.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = 'grid_results'", (SCHEMA,))}
    assert columns == {"puzzle_number", "game_id", "score", "board_rarity", "guesses_used", "finished_on"}
