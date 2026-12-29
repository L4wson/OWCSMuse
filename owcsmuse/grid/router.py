"""OWCS Grid's HTTP routes. Every answer comes from `GridStore`'s JSON files; only a finished game touches the database.

Conventions follow the rest of the API: a wrong guess is a 200 with the result in the body, 404 is a puzzle that is
not published, 422 a request that names a cell or player that does not exist. The server keeps nothing about who is
playing, so the nine-guess budget and the one-cell-per-player rule are the client's to enforce during a game
(docs/grid/BETA.md). A finished game is checked against both, stored without anything about the player
(`results.py`), and compared with the others of its puzzle.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .results import Result, Results
from .store import BadGuess, GridStore, UnknownPuzzle


class GuessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cell: int = Field(ge=0, le=8, description="row * 3 + column")
    player_id: str = Field(min_length=1, max_length=200, description="an id from /api/grid/players, never a name")


class FinishedCell(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cell: int = Field(ge=0, le=8)
    player_id: str = Field(min_length=1, max_length=200)


class ResultRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_id: UUID = Field(description="random, made by the browser for this one game: resending it counts once")
    guesses_used: int = Field(ge=0, le=9)
    filled: list[FinishedCell] = Field(max_length=9)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def build_router(store: Optional[GridStore] = None, throttled: Optional[Callable[..., Any]] = None,
                 clock: Callable[[], datetime] = _utc_now, results: Optional[Results] = None) -> APIRouter:
    """The Grid router. `throttled` is the app's per-client dependency, applied to guesses, results and
    reveals: the routes that say anything about answers. `results` stores and compares finished games; without it a
    finished game still gets its rarity, and `comparison` is null. `clock` exists so a test can stand on either side of midnight UTC."""
    store = store or GridStore()
    router = APIRouter(prefix="/api/grid", tags=["grid"])
    limited = [Depends(throttled)] if throttled else []

    def published(number: int) -> dict[str, Any]:
        try:
            return store.get(number, clock())
        except UnknownPuzzle as e:
            raise HTTPException(status_code=404, detail=str(e)) from None

    @router.get("/today", summary="today's puzzle: the clues, no answers")
    def today() -> dict[str, Any]:
        now = clock()
        try:
            return GridStore.public(store.today(now), now)
        except UnknownPuzzle as e:
            raise HTTPException(status_code=404, detail=str(e)) from None

    @router.get("/archive", summary="every published puzzle, newest first")
    def archive() -> dict[str, Any]:
        now = clock()
        return {"puzzles": [
            {"number": p["number"], "date": p["date"], "is_today": view["is_today"],
             "difficulty": view["difficulty"], "kind": view["kind"],
             "rows": [r["label"] for r in p["rows"]], "cols": [c["label"] for c in p["cols"]]}
            for p in store.published(now) for view in (GridStore.public(p, now),)
        ]}

    @router.get("/players", summary="name search for the guess box")
    def players(q: str = Query(default="", max_length=60)) -> dict[str, Any]:
        return {"query": q, "players": store.search(q)}

    @router.get("/{number}", summary="a published puzzle: the clues, no answers")
    def puzzle(number: int) -> dict[str, Any]:
        return GridStore.public(published(number), clock())

    @router.post("/{number}/guess", summary="check one player in one cell", dependencies=limited)
    def guess(number: int, body: GuessRequest) -> dict[str, Any]:
        published(number)
        try:
            return store.guess(number, body.cell, body.player_id, clock())
        except BadGuess as e:
            raise HTTPException(status_code=422, detail=str(e)) from None

    @router.post("/{number}/result", summary="a finished game: its board rarity, and how it compares with the others",
                 dependencies=limited)
    def result(number: int, body: ResultRequest) -> dict[str, Any]:
        published(number)
        filled = {c.cell: c.player_id for c in body.filled}
        if len(filled) != len(body.filled):
            raise HTTPException(status_code=422, detail="a cell holds one player")
        try:
            board = store.finish(number, filled, body.guesses_used, clock())
        except BadGuess as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        finished = Result(number, body.game_id, board["score"], board["board_rarity"], body.guesses_used)
        return {**board, "comparison": results.compare(finished) if results else None}

    @router.get("/{number}/reveal", summary="a few example answers per cell, for the end of a game",
                dependencies=limited)
    def reveal(number: int) -> dict[str, Any]:
        published(number)
        return store.reveal(number, clock())

    return router
