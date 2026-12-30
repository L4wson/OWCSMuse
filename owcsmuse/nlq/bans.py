"""Hero-ban answers (049): which heroes were banned, by which teams, and which never were.

Bans come from Liquipedia only (owner, 2026-11-03): each map records one ban per team (team1ban1, team2ban1), so a ban
is per map and belongs to the team that made it. The grain is the map, as everywhere else: a hero is banned on a map
or it is not (Liquipedia never records both teams banning the same hero), so a hero's bans count maps, and its rate is
bans over the maps of the slice it was available on.

Availability is the hero list's (scope/heroes.json, `heroes`): a hero is available on a map played on or after its
`available_from` day. "Least banned" ranks the heroes available in the slice and banned at least once; "never banned"
is its own answer, the available heroes with no ban, because a hero never banned has zero and would otherwise lead every
"least" list (the "least deaths" problem). A hero not yet released is not "never banned": it was not available.

Bans were introduced in 2025. A ban question about a season before that says so (`hero_ban_settings`), rather than
returning an empty list that reads as "nobody banned anything".

Like compile.py and evidence.py, every value here is a bound parameter and every column name is fixed text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import get_close_matches
from typing import Any, Optional

import psycopg

from .. import heroes as hero_list
from ..regions import ASIA_NOTE, KOREAN_TEAMS, counts_asia, label, region_filter
from .compile import Resolved, _where, _where_sql
from .evidence import Evidence, clamp_page, fetch_rows, page_of
from .schema import StructuredQuery, Unanswerable
from .sentence import Sentence, _Builder, num, pct
from .validate import SchemaInfo, no_region, no_season, several_matched

AVAILABLE = "(h.available_from IS NULL OR (m.played_at AT TIME ZONE 'UTC')::date >= h.available_from)"


@dataclass
class BanSlice:
    """A validated ban question: the hero, the competitions and the team, resolved."""
    query: StructuredQuery
    hero: Optional[str] = None                 # canonical
    championship_ids: list[str] = field(default_factory=list)
    championship_names: list[str] = field(default_factory=list)
    map_name: Optional[str] = None
    mode_name: Optional[str] = None
    team_key: Optional[str] = None             # the org key whose bans (or opponents' bans) count
    team_name: Optional[str] = None
    team_entity: Optional[dict] = None
    notes: list[str] = field(default_factory=list)


def introduced(conn: psycopg.Connection) -> Optional[int]:
    with conn.cursor() as cur:
        cur.execute("SELECT min(bans_introduced_season) AS s FROM hero_ban_settings")
        row = cur.fetchone()
    conn.commit()
    return row["s"] if row else None


def _before_bans(season: int, intro: int, asked: str) -> Unanswerable:
    return Unanswerable(code="no_data",
                        reason=f"Hero bans were introduced in {intro}, so {asked} has none: no {season} map has a ban "
                               "to count.",
                        suggestions=[f"Ask about {intro} or later, e.g. `most banned hero in {intro}`."])


def validate_bans(conn: psycopg.Connection, q: StructuredQuery, r: Resolved, info: SchemaInfo,
                  entities: dict[str, dict]) -> BanSlice | Unanswerable:
    f = q.filters
    s = BanSlice(query=q)
    intro = introduced(conn)

    # --- the hero, against the reviewed list
    if f.hero:
        hl = hero_list.from_db(conn)
        canon = hl.by_key().get(hero_list.key(f.hero))
        if not canon:
            close = get_close_matches(f.hero, [h.name for h in hl.heroes], n=3, cutoff=0.6)
            return Unanswerable(code="unknown_entity", reason=f"no hero named '{f.hero}' in the hero list",
                                suggestions=[f"did you mean: {', '.join(close)}"] if close else
                                ["Heroes are named as Liquipedia names them, e.g. D.Va, Lúcio, Soldier: 76."])
        s.hero = canon
    if q.entity == "team" and not s.hero:
        return Unanswerable(code="invalid_query", reason="which hero? Every team bans once per map, so ranking teams "
                            "needs a hero, e.g. `which teams ban Tracer the most`")

    # --- the team: an org or team that bans; a player bans nothing
    if f.team:
        if r.player_id and not r.team_id:
            name = r.names.get("team") or f.team
            return Unanswerable(code="unsupported_question",
                                reason=f"{name} is a player; hero bans are made by teams",
                                suggestions=["Ask about the player's team, e.g. `which heroes does <team> ban most`."])
        s.team_key = r.org_key(r.team_id, r.subject_type)
        s.team_name = r.names.get("team")
        s.team_entity = entities.get("team")

    # --- the slice: what exists, as validate() checks it for every other answer
    if f.season is not None:
        if intro is not None and f.season < intro:
            return _before_bans(f.season, intro, str(f.season))
        if f.season not in info.seasons:
            return no_season(f.season, info)
    if f.region is not None and info.regions and f.region not in info.regions:
        return no_region(f.region, info)
    if f.map:
        s.map_name = info.match_map(f.map)
        if not s.map_name:
            return Unanswerable(code="no_data", reason=f"no maps named '{f.map}' in the warehouse")
    if f.mode:
        s.mode_name = info.match_mode(f.mode)
        if not s.mode_name:
            return Unanswerable(code="no_data", reason=f"no game mode '{f.mode}' in the warehouse")
    if f.championship:
        matches = info.match_championships(f.championship, f.season, f.region)
        if not matches:
            return Unanswerable(code="no_data", reason=f"no tournament in scope matches '{f.championship}'")
        seasons = {info.championship_season.get(cid) for cid, _ in matches} - {None}
        if intro is not None and seasons and max(seasons) < intro:
            return _before_bans(max(seasons), intro, " and ".join(n for _, n in matches[:2]))
        s.championship_ids = [cid for cid, _ in matches]
        s.championship_names = [n for _, n in matches]
        s.notes += several_matched(f.championship, matches, "tournaments; bans cover all of them")
    if counts_asia(q):
        s.notes.append(ASIA_NOTE)
    return s


# ------------------------------------------------------------------ SQL

def _slice(s: BanSlice, alias: str) -> tuple[list[str], list[Any]]:
    """The slice's filters on a row of hero_ban_maps or fact_hero_bans (`alias`)."""
    f = s.query.filters
    clauses, params = [], []
    for col, val in (("season", f.season), ("map_name", s.map_name), ("game_mode", s.mode_name),
                     ("championship_id", s.championship_ids or None)):
        _where(clauses, params, f"{alias}.{col}", val)
    return clauses, params


def _map_region(s: BanSlice, clauses: list[str], params: list[Any]) -> None:
    """The region on hero_ban_maps `hm`, which has a row per map and no team: an Asia event's map counts as Korea's
    (regions.py) when the team asked about, or with none named either team, is a Korean one."""
    if not counts_asia(s.query):
        _where(clauses, params, "hm.region", s.query.filters.region)
        return
    who = " AND k.org_key = %s" if s.team_key else ""
    clauses.append("(hm.region = 'korea' OR (hm.region = 'asia' AND EXISTS (SELECT 1 FROM fact_hero_bans k "
                   "WHERE k.series_id = hm.series_id AND k.round_number = hm.round_number "
                   f"AND k.season || ':' || k.org_key = {KOREAN_TEAMS}{who})))")
    params += [s.team_key] if s.team_key else []


def _maps_cte(s: BanSlice) -> tuple[str, list[Any]]:
    """`m`: the slice's maps with bans; with a team, the maps that team played (it banned on every one)."""
    clauses, params = _slice(s, "hm")
    _map_region(s, clauses, params)
    if s.team_key:
        clauses.append("EXISTS (SELECT 1 FROM fact_hero_bans x WHERE x.series_id = hm.series_id "
                       "AND x.round_number = hm.round_number AND x.org_key = %s)")
        params.append(s.team_key)
    return (f"m AS (SELECT hm.series_id, hm.round_number, hm.played_at, hm.season, hm.liquipedia_page_url "
            f"FROM hero_ban_maps hm{_where_sql(clauses)})"), params


def _side(s: BanSlice) -> tuple[str, list[Any]]:
    """Whose bans count on the slice's maps: the team's own, its opponents', or everyone's."""
    if not s.team_key:
        return "", []
    col = "fb.opponent_org_key" if s.query.filters.ban_side == "against" else "fb.org_key"
    return f" AND {col} = %s", [s.team_key]


def _order(q: StructuredQuery, name: str) -> str:
    """Never-banned rows by name; ranked ones by bans, then rate, then name."""
    if q.metric == "never_banned":
        return name
    d = "ASC" if q.sort == "asc" else "DESC"
    return f"bans {d}, ban_pct {d} NULLS LAST, {name}"


def hero_rows_sql(s: BanSlice) -> tuple[str, list[Any]]:
    """One row per hero available in the slice: its bans, the maps it was available on, its ban rate."""
    q = s.query
    maps, params = _maps_cte(s)
    side, side_params = _side(s)
    # one named hero answers even at zero ("Tracer was never banned in ..."); a ranking holds the heroes banned at
    # least once, never-banned being its own question
    never = q.metric == "never_banned"
    keep = "coalesce(n.bans, 0) = 0" if never else "coalesce(a.hero, n.hero) = %s" if s.hero else "coalesce(n.bans, 0) >= 1"
    sql = (f"WITH {maps}, "
           f"b AS (SELECT fb.hero FROM fact_hero_bans fb JOIN m USING (series_id, round_number) WHERE true{side}), "
           "n AS (SELECT hero, count(*) AS bans FROM b GROUP BY hero), "
           f"a AS (SELECT h.hero, h.available_from, count(*) AS maps, array_agg(DISTINCT m.season ORDER BY m.season) AS seasons "
           f"      FROM heroes h JOIN m ON {AVAILABLE} GROUP BY h.hero, h.available_from) "
           "SELECT x.*, count(*) OVER (PARTITION BY x.bans) AS tied FROM ("
           "SELECT coalesce(a.hero, n.hero) AS hero, coalesce(n.bans, 0) AS bans, a.maps, "
           "round(100.0 * coalesce(n.bans, 0) / nullif(a.maps, 0), 1) AS ban_pct, a.available_from, a.seasons "
           "FROM a FULL JOIN n ON n.hero = a.hero "
           f"WHERE {keep}) x ORDER BY {_order(q, 'hero')} LIMIT %s")
    return sql, params + side_params + ([s.hero] if s.hero and not never else []) + [q.limit]


def team_rows_sql(s: BanSlice) -> tuple[str, list[Any]]:
    """One row per team in the slice: how often it banned the hero, over its maps the hero was available on."""
    q = s.query
    maps, params = _maps_cte(s)
    keep = "= 0" if q.metric == "never_banned" else ">= 1"
    # a Japanese or Pacific team met at an Asia event is not one of Korea's
    korean = f" AND fb.season || ':' || fb.org_key = {KOREAN_TEAMS}" if counts_asia(q) else ""
    sql = (f"WITH {maps}, "
           "t AS (SELECT fb.org_key, fb.display_name, fb.hero, m.played_at, m.season, "
           f"            {AVAILABLE} AS available "
           "       FROM fact_hero_bans fb JOIN m USING (series_id, round_number) JOIN heroes h ON h.hero = %s "
           f"      WHERE fb.org_key IS NOT NULL{korean}) "
           "SELECT x.*, count(*) OVER (PARTITION BY x.bans) AS tied FROM ("
           "SELECT org_key, (array_agg(display_name ORDER BY played_at DESC))[1] AS team, "
           "count(*) FILTER (WHERE hero = %s) AS bans, count(*) FILTER (WHERE available) AS maps, "
           "round(100.0 * count(*) FILTER (WHERE hero = %s) / nullif(count(*) FILTER (WHERE available), 0), 1) AS ban_pct, "
           "array_agg(DISTINCT season ORDER BY season) AS seasons "
           "FROM t GROUP BY org_key "
           f"HAVING count(*) FILTER (WHERE available) > 0 AND count(*) FILTER (WHERE hero = %s) {keep}"
           f") x ORDER BY {_order(q, 'team')} LIMIT %s")
    return sql, params + [s.hero, s.hero, s.hero, s.hero, q.limit]


def slice_facts(conn: psycopg.Connection, s: BanSlice) -> dict[str, Any]:
    """The slice's size, its Liquipedia pages, the maps the warehouse has there with no recorded bans, and the bans no
    team holds (a linked series Liquipedia's record could not be oriented against)."""
    maps, params = _maps_cte(s)
    side, side_params = _side(s)
    row = fetch_rows(conn, f"""WITH {maps}
        SELECT (SELECT count(*) FROM m) AS maps, (SELECT min(played_at) FROM m) AS first_at,
               (SELECT max(played_at) FROM m) AS last_at,
               (SELECT array_agg(DISTINCT liquipedia_page_url) FROM m WHERE liquipedia_page_url IS NOT NULL) AS pages,
               (SELECT count(*) FROM fact_hero_bans fb JOIN m USING (series_id, round_number)
                 WHERE fb.org_key IS NULL{side}) AS unattributed,
               (SELECT array_agg(DISTINCT fb.hero) FROM fact_hero_bans fb JOIN m USING (series_id, round_number)
                 WHERE NOT EXISTS (SELECT 1 FROM heroes h WHERE h.hero = fb.hero)) AS unknown_heroes""",
                params + side_params)[0]
    # maps the warehouse holds in the same slice, in seasons with bans, that have none recorded: series Liquipedia does
    # not record (a FACEIT-only relegation series), or a linked record whose games carry no bans
    clauses, wparams = _slice(s, "t")
    region_filter(clauses, wparams, s.query, "t.")
    _where(clauses, wparams, "t.org_key", s.team_key)
    clauses.append("t.season >= (SELECT min(bans_introduced_season) FROM hero_ban_settings)")
    clauses.append("NOT EXISTS (SELECT 1 FROM hero_ban_maps hm WHERE hm.series_id = t.series_id "
                   "AND hm.round_number = t.round_number)")
    row["maps_without_bans"] = fetch_rows(conn, "SELECT count(DISTINCT (t.series_id, t.round_number)) AS n "
                                                "FROM fact_team_maps t" + _where_sql(clauses), wparams)[0]["n"]
    return row


def evidence(conn: psycopg.Connection, s: BanSlice, rows: list[dict], evidence_for: Optional[str], page: int,
             page_size: int) -> Evidence:
    """The ban rows behind the first row (or the row `evidence_for` names): one per map, newest first."""
    q = s.query
    if q.metric == "never_banned":
        return Evidence(reason="a hero that was never banned has no ban rows; the maps it was available on are the "
                               "slice's maps")
    page, page_size = clamp_page(page, page_size)
    by = "org_key" if q.entity == "team" else "hero"
    target = next((x for x in rows if evidence_for and str(x.get(by)) == evidence_for), rows[0] if rows else None)
    if not target or not target.get("bans"):
        return Evidence(reason="no ban rows to show")
    maps, params = _maps_cte(s)
    if q.entity == "team":
        cond, cparams = "fb.org_key = %s AND fb.hero = %s", [target["org_key"], s.hero]
    else:
        side, side_params = _side(s)
        cond, cparams = "fb.hero = %s" + side, [target["hero"]] + side_params
    sql = (f"WITH {maps} SELECT fb.match_id, fb.round_number, fb.played_at, fb.season, fb.championship_id, "
           "championship_display_name(c.name) AS competition, fb.hero, fb.display_name AS team, "
           "fb.opponent_display_name AS opponent, fb.map_name, fb.game_mode, fb.banned_first, "
           "fb.liquipedia_page_url AS match_url, count(*) OVER () AS total_rows "
           "FROM fact_hero_bans fb JOIN m USING (series_id, round_number) "
           "JOIN championships c ON c.championship_id = fb.championship_id "
           f"WHERE {cond} ORDER BY fb.played_at DESC, fb.match_id DESC, fb.round_number LIMIT %s OFFSET %s")
    found = fetch_rows(conn, sql, params + cparams + [page_size, (page - 1) * page_size])
    label = f"{target['team']}'s bans of {s.hero}" if q.entity == "team" else f"the maps {target['hero']} was banned on"
    return page_of(found, page, page_size, available=bool(found), grain="map", description=label,
                   expanded_for={"id": target.get(by), "name": target.get("team") or target.get("hero")}, expandable_by=by)


# ------------------------------------------------------------------ the sentence

def where_phrase(s: BanSlice) -> str:
    """' in NA 2025 on Ilios', ' at OWCS 2025 World Finals': the slice, as a reader would say it."""
    f = s.query.filters
    if s.championship_names and len(s.championship_names) <= 2:
        out = " at " + " and ".join(s.championship_names)
    else:
        bits = ([label(f.region)] if f.region else []) + ([str(f.season)] if f.season else [])
        out = " in " + " ".join(bits) if bits else ""
    if s.map_name:
        out += f" on {s.map_name}"
    elif s.mode_name:
        out += f" on {s.mode_name} maps"
    return out


def _team(b: _Builder, s: BanSlice) -> None:
    e = s.team_entity or {}
    b.mark(str(s.team_name or s.query.filters.team), e.get("entity_type") or "team", e.get("entity_id"))


def _names(b: _Builder, names: list[str], kind: str, more: int = 0) -> None:
    """'A', 'A and B', 'A, B and C', or 'A, B, C and 7 more' when more share the place than are named."""
    for i, n in enumerate(names):
        last = i == len(names) - 1 and not more
        b.add(("" if not i else " and " if last else ", "))
        b.mark(n, kind)
    if more:
        b.add(f" and {num(more)} more")


def sentence(s: BanSlice, rows: list[dict], facts: dict) -> Sentence:
    q = s.query
    where = where_phrase(s)
    against = q.filters.ban_side == "against"
    b = _Builder()
    if q.metric == "never_banned":
        if q.entity == "team":
            if not rows:
                return b.add(f"Every team with a map{where} where {s.hero} was available banned it at least once").done()
            b.add(f"{num(len(rows))} team{'s' if len(rows) != 1 else ''} never banned ").mark(s.hero, "hero")
            b.add(f"{where}: ")
            _names(b, [r["team"] for r in rows], "team")
            return b.done()
        if not rows:
            b.add("Every hero available")
            if s.team_key:
                b.add(" on ")
                _team(b, s)
                b.add("'s maps")
            return b.add(f"{where} was banned at least once").done()
        if s.team_key:
            b.add("Heroes ")
            _team(b, s)
            b.add(f"{' never had banned against them' if against else ' never banned'}{where} ({num(len(rows))}): ")
        else:
            b.add(f"{num(len(rows))} hero{'es' if len(rows) != 1 else ''} available{where} {'were' if len(rows) != 1 else 'was'} never banned: ")
        _names(b, [r["hero"] for r in rows], "hero")
        return b.done()

    top = rows[0]
    tied = [r for r in rows if r["bans"] == top["bans"]][:3]
    more = max(int(facts.get("tied") or len(tied)) - len(tied), 0)
    if q.entity == "team":
        _names(b, [str(r["team"]) for r in tied], "team", more)
        b.add(" banned ").mark(s.hero, "hero")
        b.add(" the least" if q.sort == "asc" else " the most")
        b.add(f"{where}{' among teams that banned it' if q.sort == 'asc' else ''}: ")
        if len(tied) == 1 and not more:
            return b.add(f"on {num(top['bans'])} of its {num(top['maps'])} maps ({pct(top['ban_pct'])})").done()
        return b.add(f"{num(top['bans'])} time{'s' if top['bans'] != 1 else ''} each").done()

    if s.hero:   # one named hero
        if s.team_key:
            if against:
                b.mark(s.hero, "hero").add(" was banned against ")
                _team(b, s)
            else:
                _team(b, s)
                b.add(" banned ").mark(s.hero, "hero")
            if not top["bans"]:
                return b.add(f" on none of {num(top['maps'])} maps{where}" if top.get("maps") else f" on no map{where}").done()
            return b.add(f" on {num(top['bans'])} of {num(top['maps'])} maps{where} ({pct(top['ban_pct'])})").done()
        b.mark(s.hero, "hero")
        if not top["bans"]:
            return b.add(f" was never banned{where}, on any of the {num(top['maps'])} maps it was available on").done()
        return b.add(f" was banned on {num(top['bans'])} of the {num(top['maps'])} maps it was available on{where} "
                     f"({pct(top['ban_pct'])})").done()

    word = "least" if q.sort == "asc" else "most"
    several = len(tied) > 1 or more
    if s.team_key and not against:
        _team(b, s)
        b.add(" banned ")
        _names(b, [r["hero"] for r in tied], "hero", more)
        b.add(f" {word}{where}: ")
    else:
        _names(b, [r["hero"] for r in tied], "hero", more)
        b.add(f" {'were' if several else 'was'} the {word} banned hero{'es' if several else ''}")
        if s.team_key:
            b.add(" against ")
            _team(b, s)
        b.add(where)
        if q.sort == "asc":
            b.add(" among those banned at least once")
        b.add(": ")
    if not several:
        b.add(f"banned on {num(top['bans'])} of the {num(top['maps'])} maps it was available on ({pct(top['ban_pct'])})")
    else:
        b.add(f"{num(top['bans'])} ban{'s' if top['bans'] != 1 else ''} each")
    return b.done()


def notes(s: BanSlice, rows: list[dict], facts: dict) -> list[str]:
    q = s.query
    out = list(s.notes)
    out.append("Bans are Liquipedia's (one per team per map); FACEIT's room vote is not used.")
    if s.team_key and q.entity == "hero":
        out.append(f"Counted on the {num(facts['maps'])} maps with bans that {s.team_name} played: "
                   + ("the bans its opponents made against it." if q.filters.ban_side == "against" else "the bans it made."))
    if facts.get("maps_without_bans"):
        n = facts["maps_without_bans"]
        out.append(f"{num(n)} map{'s' if n != 1 else ''} in this slice {'are' if n != 1 else 'is'} in series whose "
                   "bans Liquipedia's records do not hold, so "
                   f"{'their bans are' if n != 1 else 'its bans are'} unknown and not counted.")
    if facts.get("unattributed"):
        out.append(f"{num(facts['unattributed'])} bans in this slice could not be given to a team (a linked series "
                   "whose Liquipedia record was not oriented) and count for no team.")
    if facts.get("unknown_heroes"):
        out.append("Bans name heroes the hero list does not hold (" + ", ".join(sorted(facts["unknown_heroes"]))
                   + "); add them to scope/heroes.json.")
    if q.entity == "hero" and q.metric != "never_banned" and not s.hero and facts.get("maps"):
        partial = [r for r in rows if r.get("maps") is not None and r["maps"] < facts["maps"]]
        if partial:
            out.append("Not available on every map in this slice, so counted over the maps they were: "
                       + "; ".join(f"{r['hero']} (from {r['available_from']}, {num(r['maps'])} of {num(facts['maps'])})"
                                   for r in partial[:6]) + ".")
    if q.metric != "never_banned" and q.sort == "asc" and not s.hero:
        out.append("Heroes never banned here are not ranked: ask which heroes were never banned.")
    return out


def run(conn: psycopg.Connection, s: BanSlice) -> tuple[list[dict], dict]:
    rows = fetch_rows(conn, *sql_of(s))
    facts = slice_facts(conn, s)
    # how many rows share the first row's count, over every row the ranking kept (not the page): a sentence naming
    # three of ten heroes tied at one ban must say there are ten
    facts["tied"] = int(rows[0]["tied"]) if rows else 0
    for row in rows:
        row.pop("tied", None)
    return rows, facts


def sql_of(s: BanSlice) -> tuple[str, list[Any]]:
    return team_rows_sql(s) if s.query.entity == "team" else hero_rows_sql(s)
