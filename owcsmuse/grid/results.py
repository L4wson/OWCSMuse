"""Finished games: store one, and say where it stands among the others of the same puzzle.

A row says nothing about who played (migrations/054_grid_results.sql). A comparison is a nicety: whatever goes wrong
with the database, the player still gets their score and their board's rarity, so `compare` returns None and logs.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, ContextManager, Optional
from uuid import UUID

import psycopg

from ..log import get_logger, log_event
from .rarity import percent_beaten

log = get_logger("owcsmuse.grid")

# New rows in any one day, everyone together: a loop posting games cannot fill the database (about 100 bytes a row).
MAX_RESULTS_PER_DAY = 5000

INSERT_SQL = """
    INSERT INTO grid_results (puzzle_number, game_id, score, board_rarity, guesses_used)
    SELECT %(puzzle)s, %(game_id)s, %(score)s, %(board_rarity)s, %(guesses_used)s
     WHERE (SELECT count(*) FROM grid_results WHERE finished_on = (now() AT TIME ZONE 'utc')::date) < %(ceiling)s
    ON CONFLICT (puzzle_number, game_id) DO NOTHING
"""
# Everyone else's games: this one is told apart by its id, so it is never compared with itself.
COMPARE_SQL = """
    SELECT count(*) FILTER (WHERE game_id <> %(game_id)s) AS others,
           count(*) FILTER (WHERE game_id <> %(game_id)s AND board_rarity < %(board_rarity)s) AS less_rare,
           count(*) FILTER (WHERE game_id <> %(game_id)s AND score < %(score)s) AS lower_score,
           count(*) FILTER (WHERE game_id = %(game_id)s) AS mine
      FROM grid_results
     WHERE puzzle_number = %(puzzle)s
"""


@dataclass(frozen=True)
class Result:
    puzzle: int
    game_id: UUID
    score: int
    board_rarity: int
    guesses_used: int


def record_and_compare(conn: psycopg.Connection, result: Result, max_per_day: int = MAX_RESULTS_PER_DAY) -> dict[str, Any]:
    """Store a finished game once, then compare it with the others. Commits.

    The first result sent under a game id is the one that counts; sending it again changes nothing. A game ended without
    a guess is not stored and gets no percentages, only how many finished.
    """
    params = {"puzzle": result.puzzle, "game_id": result.game_id, "score": result.score,
              "board_rarity": result.board_rarity, "guesses_used": result.guesses_used, "ceiling": max_per_day}
    played = result.guesses_used > 0
    if played:
        conn.execute(INSERT_SQL, params)
    row = conn.execute(COMPARE_SQL, params).fetchone()
    conn.commit()
    if played and not row["mine"]:
        log_event(log, logging.WARNING, "daily_grid_results_used_up", limit=max_per_day)
    return {
        "finished": row["others"] + row["mine"],
        "recorded": bool(row["mine"]),
        "rarer_than": percent_beaten(row["less_rare"], row["others"]) if played else None,
        "scored_higher_than": percent_beaten(row["lower_score"], row["others"]) if played else None,
    }


class Results:
    """`compare` on a connection of its own from the API's pool."""

    def __init__(self, connection: Callable[[], ContextManager[psycopg.Connection]]) -> None:
        self._connection = connection

    def compare(self, result: Result) -> Optional[dict[str, Any]]:
        try:
            with self._connection() as conn:
                return record_and_compare(conn, result)
        except Exception:
            log_event(log, logging.WARNING, "grid_result_not_compared", puzzle=result.puzzle, exc_info=True)
            return None
