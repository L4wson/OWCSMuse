"""Rarity: how niche a player is, how rare a finished board is, and where it stands among other boards.

A player's notability score (0 to 100, higher is better known) is worked out ahead of time by
`scripts/grid/build_rarity.py` from the weights in `scope/grid_rarity_config.json`. Nothing here looks at how often
anyone picked a player. This module holds only the arithmetic the service needs on each request.
"""

from __future__ import annotations

import math
from typing import Iterable, Mapping, Optional

# Best known first. A tier's cutoff is the lowest score in it; the last tier takes everything below.
TIERS = ("Common", "Uncommon", "Rare", "Epic", "Legendary")


def check_cutoffs(cutoffs: Mapping[str, float]) -> None:
    """The four cutoffs, every one named, falling from Common to Epic."""
    if set(cutoffs) != set(TIERS[:-1]):
        raise ValueError(f"cutoffs must name exactly {', '.join(TIERS[:-1])}")
    values = [cutoffs[t] for t in TIERS[:-1]]
    if any(a <= b for a, b in zip(values, values[1:], strict=False)) or not (0 < values[-1] and values[0] <= 100):
        raise ValueError("cutoffs must fall from Common to Epic, inside 0 to 100")


def cutoffs_from_shares(weighted: Iterable[tuple[float, float]], shares: Mapping[str, float]) -> dict[str, float]:
    """The cutoffs that divide the weight of `weighted`, (score, weight) pairs, into each tier's share, best score first.
    The shares are percentages that sum to 100.

    A tier ends at the score whose running total of weight comes nearest to its share. Players tied on a score are never
    split, so a tier can be a little over or under.
    """
    if set(shares) != set(TIERS) or any(s <= 0 for s in shares.values()) or not math.isclose(sum(shares.values()), 100):
        raise ValueError(f"shares must name exactly {', '.join(TIERS)}, each above 0, and sum to 100")
    at_score: dict[float, float] = {}
    for score, weight in weighted:
        if weight < 0:
            raise ValueError("a weight cannot be negative")
        at_score[score] = at_score.get(score, 0) + weight
    total = sum(at_score.values())
    if not total:
        raise ValueError("no weight to divide into tiers")
    running, reached = 0.0, []
    for score in sorted((s for s, w in at_score.items() if w), reverse=True):
        running += at_score[score]
        reached.append((score, 100 * running / total))
    cutoffs, share = {}, 0.0
    for tier in TIERS[:-1]:
        share += shares[tier]
        target = share
        cutoffs[tier] = min(reached, key=lambda r: abs(r[1] - target))[0]
    check_cutoffs(cutoffs)
    return cutoffs


def tier_for(score: float, cutoffs: Mapping[str, float]) -> str:
    """The tier a notability score falls in. A score exactly on a cutoff belongs to that tier."""
    for tier in TIERS[:-1]:
        if score >= cutoffs[tier]:
            return tier
    return TIERS[-1]


def rarity_points(score: float) -> int:
    """What a correct answer adds to its board: 100 less the notability score, so the less known, the more."""
    return max(0, min(100, 100 - math.floor(score + 0.5)))


def board_rarity(points: Iterable[Optional[int]]) -> int:
    """The sum over a board's filled cells. An empty cell, or a player who has no rating, adds nothing."""
    return sum(p for p in points if p is not None)


def percent_beaten(below: int, others: int) -> Optional[int]:
    """Of the `others` who finished, the percentage strictly below this result, rounded down. A tie is not a win.
    None when nobody else has finished."""
    if below < 0 or below > others:
        raise ValueError("below must be between 0 and others")
    return None if others == 0 else below * 100 // others
