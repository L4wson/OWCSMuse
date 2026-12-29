"""Work out every NA and EMEA player's notability score and rarity tier. Read-only on the database.

    python scripts/grid/build_rarity.py            # writes scope/grid_rarity.json
    python scripts/grid/build_rarity.py --dry-run  # prints the same report, writes nothing

The weights, the team lists and the tier percentiles are in `scope/grid_rarity_config.json`, edited by hand. Run this after
editing it, after adding puzzles, and whenever new series should count: the service only ever reads the file this writes.

    score = team + results + playing time + career + experience      (26.25 + 26.25 + 16.25 + 16.25 + 15 as shipped)

- **team**: the best of (tier value x share of `team_series` played at that tier or better). Partner teams and big orgs
  are notable; a team that reached a 2024 playoff, a 2025+ league or an international event is main-series; the rest,
  and the listed academy teams, are open.
- **results**: points per event for titles, finals and appearances, on a square root to `result_points`.
- **playing time**: series and maps, half each, each on a square root. Where a competition has no map stats, a player
  in a series' line-up is given every map of it: an upper bound, since nothing says who sat out.
- **career**: stages and international events played (square root) and seasons (straight), half each.
- **experience**: years on an Overwatch League or Contenders roster before OWCS (`scope/grid_experience.json`), on a square
  root. A year in both counts as the better one. A player with no reviewed Liquipedia page earns nothing here.

The tiers divide the players who are a correct answer in `scope/grid_puzzles.json` by the shares in the config, counting
each partly once and partly by the cells they fit (`tier_spot_weight`). Rated players who fit no cell get a tier from the
same cutoffs. `tier_overrides` then sets a few by hand; it moves neither the score nor the cutoffs.

Only a player with a series in a rated region is scored. One known only from international events (most Korean and
Chinese players) is left out, and has no tier, until the owner decides how to rate them (2026-12-29).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(REPO))

from build_facts import bracket_round  # noqa: E402
from data import Warehouse  # noqa: E402

from owcsmuse.grid.rarity import TIERS, cutoffs_from_shares, rarity_points, tier_for  # noqa: E402

CONFIG_PATH = REPO / "scope" / "grid_rarity_config.json"
EXPERIENCE_PATH = REPO / "scope" / "grid_experience.json"
STAGES_PATH = REPO / "scope" / "grid_stages.json"
PUZZLES_PATH = REPO / "scope" / "grid_puzzles.json"
OUT_PATH = REPO / "scope" / "grid_rarity.json"

STAGE_NAME = re.compile(r"^OWCS (\d{4}) (NA|EMEA) Stage (\d)(?: (.+))?$")
PLAYOFF_PHASES = {"Playoffs", "Main Event"}
PARTS = ("team", "results", "playing_time", "career", "experience")
LP_PLAYER = "lp:player:"
RESULT_KINDS = ("lan_title", "lan_top4", "lan", "stage_title", "stage_final", "playoffs")

SERIES_SQL = """
    SELECT s.series_id, s.championship_id, s.played_at, s.has_player_stats, s.winner_side,
           COALESCE(s.maps_played, COALESCE(s.score1, 0) + COALESCE(s.score2, 0)) AS maps,
           a.org_key AS key1, b.org_key AS key2, lm.match2id
      FROM series s
      JOIN championships c ON c.championship_id = s.championship_id AND c.include
      JOIN LATERAL team_identity_at(s.side1_team_id, s.played_at) a ON true
      JOIN LATERAL team_identity_at(s.side2_team_id, s.played_at) b ON true
      LEFT JOIN liquipedia_matches lm ON lm.objectname = s.lp_objectname
"""


@dataclass
class Record:
    """What one player's score is worked out from."""
    team_series: Counter = field(default_factory=Counter)       # notable | main | open -> series
    series: int = 0
    maps: int = 0
    stages: int = 0
    seasons: int = 0
    results: Counter = field(default_factory=Counter)           # a RESULT_KINDS name -> events
    experience: Counter = field(default_factory=Counter)        # league | contenders -> years


def check_config(config: Mapping[str, Any]) -> None:
    """Refuse a config that would quietly score wrongly: a mistyped name is an error, never a zero."""
    if set(config["weights"]) != set(PARTS):
        raise ValueError(f"weights must name exactly {', '.join(PARTS)}")
    if any(w < 0 for w in config["weights"].values()) or not math.isclose(sum(config["weights"].values()), 100):
        raise ValueError("weights must be 0 or more and sum to 100")
    if set(config["result_points"]) != set(RESULT_KINDS):
        raise ValueError(f"result_points must name exactly {', '.join(RESULT_KINDS)}")
    if set(config["team_values"]) != {"notable", "main", "open"}:
        raise ValueError("team_values must name exactly notable, main, open")
    if set(config["experience_points"]) != {"league", "contenders"}:
        raise ValueError("experience_points must name exactly league, contenders")
    if not 0 <= config["tier_spot_weight"] <= 1:
        raise ValueError("tier_spot_weight must be from 0 to 1")
    for player, override in config["tier_overrides"].items():
        if override["tier"] not in TIERS:
            raise ValueError(f"tier_overrides gives {override['name']} ({player}) no tier: {override['tier']!r}")
    if any(v <= 0 for v in config["full_marks"].values()):
        raise ValueError("full_marks must all be above 0")
    cutoffs_from_shares(((s, 1) for s in range(1, 101)), config["tier_percentiles"])        # the shares alone, on scores that never tie


def answer_spots(puzzles: Iterable[Mapping[str, Any]]) -> Counter:
    """player -> how many cells they are a correct answer in, over every puzzle."""
    return Counter(player for puzzle in puzzles for cell in puzzle["cells"] for player in cell["answers"])


def org_keys(config: Mapping[str, Any], *lists: str) -> set[str]:
    return {team["org_key"] for name in lists for team in config[name]}


def score_parts(record: Record, config: Mapping[str, Any]) -> dict[str, float]:
    """The points each part earns. They sum to the notability score."""
    full, value = config["full_marks"], config["team_values"]

    def share(have: float, need: float) -> float:
        return min(1.0, have / need)

    def rooted(have: float, need: float) -> float:
        return math.sqrt(share(have, need))

    counted, team = 0, 0.0
    for tier in ("notable", "main", "open"):         # series for a better team also count towards a lesser tier
        counted += record.team_series[tier]
        team = max(team, value[tier] * share(counted, full["team_series"]))
    points = sum(config["result_points"][kind] * n for kind, n in record.results.items())
    experience = sum(config["experience_points"][kind] * n for kind, n in record.experience.items())
    earned = {
        "team": team,
        "results": rooted(points, full["result_points"]),
        "playing_time": (rooted(record.series, full["series"]) + rooted(record.maps, full["maps"])) / 2,
        "career": (rooted(record.stages, full["stages"]) + share(record.seasons, full["seasons"])) / 2,
        "experience": rooted(experience, full["experience_points"]),
    }
    return {part: config["weights"][part] * earned[part] for part in PARTS}


def notability(record: Record, config: Mapping[str, Any]) -> float:
    """0 to 100, one decimal: the published score, and the number the tier is read from."""
    return round(sum(score_parts(record, config).values()), 1)


def international_places(warehouse: Warehouse, series: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], int]:
    """(event, org) -> best place. From Liquipedia's prize pools; where an event has none stored, first and second come
    from its last series, and only when Liquipedia numbers that series as the bracket's last round."""
    places: dict[tuple[str, str], int] = {}
    for p in warehouse.placements:
        key = (p.championship_id, p.org_key)
        places[key] = min(p.place_high, places.get(key, p.place_high))
    placed = {cid for cid, _ in places}
    by_event: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for s in series:
        c = warehouse.championships.get(s["championship_id"])
        if c and c.region == "international" and c.championship_id not in placed:
            by_event[c.championship_id].append(s)
    for cid, played in by_event.items():
        final = max(played, key=lambda s: s["played_at"])
        last_round = max(bracket_round(s["match2id"]) for s in played)
        side = final["winner_side"]
        if side in (1, 2) and last_round > (-1, -1) and bracket_round(final["match2id"]) == last_round:
            places[(cid, final[f"key{side}"])] = 1
            places[(cid, final[f"key{3 - side}"])] = 2
    return places


def experience_years(player: str, pages: Mapping[str, Iterable[str]], experience: Mapping[str, Any],
                     value: Mapping[str, float]) -> Counter:
    """league | contenders -> years, over every Liquipedia page linked to the player. A year counts once, as the better."""
    own = [player.removeprefix(LP_PLAYER)] if player.startswith(LP_PLAYER) else []
    best: dict[int, str] = {}
    for page in (*pages.get(player, ()), *own):
        for kind, years in experience.get(page, {}).items():
            for year in years:
                if year not in best or value[kind] > value[best[year]]:
                    best[year] = kind
    return Counter(best.values())


def tier_weights(spots: Mapping[str, int], spot_weight: float) -> dict[str, float]:
    """How much each answer player counts when the tiers are cut: a blend of one each and one for every cell they fit.
    The weights sum to 1."""
    total = sum(spots.values())
    return {p: spot_weight * n / total + (1 - spot_weight) / len(spots) for p, n in spots.items()}


def player_records(warehouse: Warehouse, series: list[Mapping[str, Any]], stages: list[Mapping[str, Any]],
                   config: Mapping[str, Any]) -> dict[str, Record]:
    """Every player with a series in a rated region, and what their score is worked out from."""
    championships = warehouse.championships
    notable, academy = org_keys(config, "partner_teams", "big_orgs"), org_keys(config, "academy_teams")
    by_id = {s["series_id"]: s for s in series}

    main_orgs = set()
    for a in warehouse.appearances:
        c = championships[a.championship_id]
        m = STAGE_NAME.match(c.name)
        if c.region == "international" or (c.tier == "main" and m and (int(m[1]) > 2024 or m[4] in PLAYOFF_PHASES)):
            main_orgs.add(a.org_key)

    def tier_of(org: str) -> str:
        if org in notable:
            return "notable"
        return "main" if org in main_orgs and org not in academy else "open"

    champions = {(cid, s["winner"]["org_key"]) for s in stages if s["agree"] for cid in s["playoff_championships"]}
    finalists = {(cid, s["runner_up"]["org_key"]) for s in stages if s["agree"] for cid in s["playoff_championships"]}
    places = international_places(warehouse, series)

    def result(cid: str, org: str) -> str | None:
        c = championships[cid]
        if c.region == "international":
            place = places.get((cid, org))
            return "lan_title" if place == 1 else "lan_top4" if place and place <= 4 else "lan"
        if (cid, org) in champions:
            return "stage_title"
        if (cid, org) in finalists:
            return "stage_final"
        m = STAGE_NAME.match(c.name)
        return "playoffs" if c.tier == "main" and m and m[4] in PLAYOFF_PHASES else None

    recorded_maps = Counter(m.player_id for m in warehouse.map_rows)
    rated = set(config["rated_regions"])
    by_player: dict[str, list] = defaultdict(list)
    for a in warehouse.appearances:
        by_player[a.player_id].append(a)

    out = {}
    for player, rows in by_player.items():
        if not any(a.region in rated for a in rows):
            continue
        seen = {a.series_id for a in rows}
        teams: dict[str, set[str]] = defaultdict(set)
        for a in rows:
            teams[tier_of(a.org_key)].add(a.series_id)
        stages_played = set()
        for a in rows:
            m = STAGE_NAME.match(championships[a.championship_id].name)
            stages_played.add((m[1], m[2], m[3]) if m else a.championship_id)
        results = Counter(filter(None, (result(cid, org) for cid, org in {(a.championship_id, a.org_key) for a in rows})))
        unrecorded = sum(by_id[s]["maps"] for s in seen if s in by_id and not by_id[s]["has_player_stats"])
        out[player] = Record(Counter({t: len(ids) for t, ids in teams.items()}), len(seen),
                             recorded_maps[player] + unrecorded, len(stages_played), len({a.season for a in rows}), results)
    return out


def rarity_table(records: Mapping[str, Record], names: Mapping[str, str], spots: Mapping[str, int],
                 config: Mapping[str, Any]) -> tuple[dict[str, float], list[dict[str, Any]]]:
    """(the cutoffs that divide the answer spots, one row per player, best known first)."""
    scores = {player: notability(r, config) for player, r in records.items()}
    weights = tier_weights({p: n for p, n in spots.items() if p in scores}, config["tier_spot_weight"])
    cutoffs = cutoffs_from_shares([(scores[p], w) for p, w in weights.items()], config["tier_percentiles"])
    for player, override in config["tier_overrides"].items():
        if player not in records or names.get(player, player) != override["name"]:
            raise ValueError(f"tier_overrides: {player} is not a rated player named {override['name']!r}")
    rows = []
    for player, r in records.items():
        score = scores[player]
        rows.append({"id": player, "name": names.get(player) or player, "score": score,
                     "tier": config["tier_overrides"].get(player, {}).get("tier") or tier_for(score, cutoffs), "points": rarity_points(score),
                     "parts": {k: round(v, 1) for k, v in score_parts(r, config).items()},
                     "series": r.series, "maps": r.maps, "stages": r.stages, "seasons": r.seasons,
                     "results": {k: r.results[k] for k in RESULT_KINDS if r.results[k]},
                     "experience": {k: r.experience[k] for k in ("league", "contenders") if r.experience[k]},
                     **({"scored_tier": tier_for(score, cutoffs)} if player in config["tier_overrides"] else {})})
    return cutoffs, sorted(rows, key=lambda row: (-row["score"], row["name"].casefold(), row["id"]))


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="Score every NA and EMEA player into scope/grid_rarity.json (reads the database read-only).")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    check_config(config)
    stages = json.loads(STAGES_PATH.read_text(encoding="utf-8"))["stages"]

    experience = json.loads(EXPERIENCE_PATH.read_text(encoding="utf-8"))["pages"]

    from build_facts import PLAYER_PAGES_SQL
    from data import load
    from db import connect_readonly
    conn = connect_readonly()
    try:
        warehouse = load(conn)
        series = conn.execute(SERIES_SQL).fetchall()
        pages: dict[str, list[str]] = defaultdict(list)
        for r in conn.execute(PLAYER_PAGES_SQL).fetchall():
            pages[r["player_id"]].append(r["page"])
        conn.rollback()
    finally:
        conn.close()

    known = {a.org_key for a in warehouse.appearances}
    unknown = sorted(org_keys(config, "partner_teams", "big_orgs", "academy_teams") - known)
    if unknown:
        raise SystemExit(f"no series for these org_keys in {CONFIG_PATH.name}: {', '.join(unknown)}")

    spots = answer_spots(json.loads(PUZZLES_PATH.read_text(encoding="utf-8"))["puzzles"])
    records = player_records(warehouse, series, stages, config)
    for player, record in records.items():
        record.experience = experience_years(player, pages, experience, config["experience_points"])
    cutoffs, rows = rarity_table(records, warehouse.player_names, spots, config)
    unrated = len({a.player_id for a in warehouse.appearances}) - len(rows)
    counts, in_pool = Counter(r["tier"] for r in rows), Counter(r["tier"] for r in rows if r["id"] in spots)
    held = Counter()
    for r in rows:
        held[r["tier"]] += spots[r["id"]]
    for r in rows[:15] + rows[-15:]:
        print(f"{r['score']:5.1f}  {r['tier']:9s} {r['name']:16s} {r['series']:3d} series {r['maps']:3d} maps  {r['parts']}")
    for t in TIERS:
        print(f"{t:9s} {'from ' + format(cutoffs[t], '.1f') if t in cutoffs else 'the rest':9s} answer spots {held[t]:4d} ({held[t] / held.total():5.1%})   players who fit a cell {in_pool[t]:3d}   all rated {counts[t]:3d}")
    print(f"{len(rows)} players rated, {unrated} without a series in {' or '.join(config['rated_regions']).upper()} left unrated")
    if not args.dry_run:
        head = {"note": "Every NA and EMEA player's notability score and rarity tier, written by scripts/grid/build_rarity.py "
                        "from the weights in scope/grid_rarity_config.json. Never edit it by hand. 'points' is what the "
                        "player adds to a board's rarity: 100 less the score.",
                "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "answer_spots": held.total(), "tier_cutoffs": cutoffs}
        lines = ",\n".join("  " + json.dumps(r, ensure_ascii=False) for r in rows)      # a player a line: a readable diff
        OUT_PATH.write_text(json.dumps(head, indent=1, ensure_ascii=False)[:-2] + ',\n "players": [\n' + lines + "\n ]\n}\n",
                            encoding="utf-8")
        print(f"wrote {OUT_PATH.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
