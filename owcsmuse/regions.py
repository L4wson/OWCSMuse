"""The regions a championship is tagged with: how each is shown, and which rows a region filter means.

`asia` is the Asia main events and wild cards, where Korean teams meet Japan's and the Pacific's. A question that names
no region counts them like any other series. One that names Korea depends on what else it names (owner, 2026-12-29):

  * a stage or event as well ("Korea stage 2"): the Korean league's rows alone;
  * a team or player question with no stage ("Crazy Raccoon's 2025 record in Korea", "best team in Korea"): the league
    plus the Asia events, for the teams that played the Korean league that season, so a Japanese team is never ranked
    among Korea's;
  * a question about no team or player ("most played map in Korea"): the league alone.

Chinese teams have never played the Asia events, so China is its own rows always.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from .nlq.schema import StructuredQuery

LABELS = {"na": "NA", "emea": "EMEA", "international": "international events", "korea": "Korea", "china": "China",
          "asia": "Asia", "japan": "Japan", "pacific": "Pacific"}
# the regional leagues and events no FACEIT data covers: results, maps and line-ups, never a player stat
LIQUIPEDIA_ONLY = ("korea", "china", "asia")

ASIA_NOTE = "Korea here is its league plus the Asia events its teams played; name a stage for the league alone."

# season:org of every team that played the Korean league. Read once, as an array (compile._group has why).
KOREAN_TEAMS = "ANY (ARRAY(SELECT k.season || ':' || k.org_key FROM agg_team_matches k WHERE k.region = 'korea'))"


def label(region: Optional[str]) -> str:
    return LABELS.get(region or "", region or "")


def counts_asia(q: "StructuredQuery") -> bool:
    """Whether this question's Korea includes the Asia events its teams played."""
    f = q.filters
    about_someone = q.entity in ("team", "player") or any((f.subject, f.team, f.player, f.opponent))
    return f.region == "korea" and not f.championship and about_someone


def region_filter(clauses: list[str], params: list[Any], q: "StructuredQuery", prefix: str = "") -> None:
    """Add the question's region to a WHERE on rows that carry region, season and org_key."""
    region = q.filters.region
    if region is None:
        return
    if not counts_asia(q):
        clauses.append(f"{prefix}region = %s")
    else:
        sides = [f"{prefix}org_key"]
        if q.intent in ("versus", "head_to_head"):      # the same series whichever side is named first
            sides.append(f"{prefix}opponent_org_key")
        korean = " OR ".join(f"{prefix}season || ':' || {s} = {KOREAN_TEAMS}" for s in sides)
        clauses.append(f"({prefix}region = %s OR ({prefix}region = 'asia' AND ({korean})))")
    params.append(region)
