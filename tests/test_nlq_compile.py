"""Validator and compiler tests with a hand-built SchemaInfo: no database, no model."""

import re

from owcsmuse.nlq.compile import LEADERBOARD_MIN_MAPS, Compiled, Resolved, compile_query
from owcsmuse.nlq.parser import parse_question
from owcsmuse.nlq.schema import Filters, StructuredQuery, Unanswerable
from owcsmuse.nlq.validate import SchemaInfo, Validated, validate

INFO = SchemaInfo(
    stat_keys={
        "Eliminations": {2024, 2026}, "Deaths": {2024, 2026}, "Assists": {2024, 2026}, "Damage Dealt": {2024, 2026},
        "Healing Done": {2024, 2026}, "Damage Mitigated": {2024, 2026}, "K/D Ratio": {2024, 2026}, "Result": {2024, 2026},
        "Final Blows": {2026}, "Time Played": {2026}, "Eliminations/10m": {2026}, "Solo Kills": {2026},
    },
    maps={"Lijiang Tower", "Blizzard World", "Esperança", "Suravasa", "Colosseo", "Midtown"},
    modes={"Control", "Hybrid", "Push", "Flashpoint"},
    seasons={2024, 2026},
    championships={
        "f57f9c5f": "OWCS 2024: EMEA Stage 1 - Main Event",
        "7af2d2fa": "OWCS 2024: NA Stage 1 - Main Event",
        "9c926cbf": "OWCS 2024: EMEA Stage 1 - Group A",
        "05eef1be": "OWCS 2026 OQ - EMEA",
    },
    regions={"emea", "na"},
)
R_PLAYER = Resolved(player_id="p1", names={"player": "KSAA0"})
R_TEAM = Resolved(team_id="t1", names={"team": "Twisted Minds"})
R_H2H = Resolved(team_id="t1", opponent_id="t2", names={"team": "Twisted Minds", "opponent": "ENCE"})


def parse(q: str) -> StructuredQuery:
    r = parse_question(q)
    assert isinstance(r, StructuredQuery), r
    return r


def val(q: str) -> Validated:
    v = validate(parse(q), INFO)
    assert isinstance(v, Validated), v
    return v


# ------------------------------------------------------------------- validation

def test_valid_leaderboard_passes_and_keeps_query():
    v = val("who had the most eliminations in 2024")
    assert v.query.metric == "Eliminations" and v.championship_ids == [] and v.notes == []


def test_unknown_stat_key_is_rejected_with_suggestion():
    q = StructuredQuery(intent="leaderboard", entity="player", metric="Elimination Count")
    u = validate(q, INFO)
    assert isinstance(u, Unanswerable) and u.code == "unsupported_metric"
    assert any("Eliminations" in s for s in u.suggestions)


def test_stat_missing_in_requested_season_is_no_data():
    u = validate(parse("who had the most final blows in 2024"), INFO)
    assert isinstance(u, Unanswerable) and u.code == "no_data"
    assert "2026" in u.reason and "Final Blows" in u.reason


def test_per_10_minute_stat_only_where_faceit_provides_it():
    assert isinstance(val("who has the highest eliminations per 10 minutes"), Validated)  # exists in 2026
    q = StructuredQuery(intent="leaderboard", entity="player", metric="Healing Done/10m")
    u = validate(q, INFO)
    assert isinstance(u, Unanswerable) and u.code == "unsupported_metric" and "per-10-minute" in u.reason


def test_unknown_season_map_mode_region():
    u = validate(parse("most eliminations in 2023"), INFO)
    assert u.code == "no_data" and "2024, 2026" in u.reason
    u = validate(parse("most eliminations on Numbani"), INFO)
    assert u.code == "no_data" and "Numbani" in u.reason
    u = validate(StructuredQuery(intent="leaderboard", entity="player", metric="Eliminations", filters=Filters(mode="Clash")), INFO)
    assert u.code == "no_data" and "Clash" in u.reason
    u = validate(StructuredQuery(intent="leaderboard", entity="player", metric="Eliminations", filters=Filters(region="international")), INFO)
    assert u.code == "no_data"


def test_championship_text_resolves_to_ids_and_notes_multiples():
    v = val("most eliminations in the 2024 main event")
    assert set(v.championship_ids) == {"f57f9c5f", "7af2d2fa"} and any("2 tournaments" in n for n in v.notes)
    v = val("most eliminations in the EMEA main event")
    assert v.championship_ids == ["f57f9c5f"] and v.notes == []
    u = validate(parse("most eliminations in the world finals"), INFO)
    assert isinstance(u, Unanswerable) and u.code == "no_data" and "world finals" in u.reason


def test_slicing_a_non_typed_stat_by_map_is_rejected_specifically():
    q = StructuredQuery(intent="leaderboard", entity="player", metric="K/D Ratio", filters=Filters(map="Lijiang Tower"))
    u = validate(q, INFO)
    assert isinstance(u, Unanswerable) and u.code == "unsupported_metric" and "K/D Ratio" in u.reason
    # typed stats are fine
    assert isinstance(validate(q.model_copy(update={"metric": "Eliminations"}), INFO), Validated)


def test_team_metric_asked_of_a_player_is_rejected():
    q = StructuredQuery(intent="leaderboard", entity="player", metric="record")
    u = validate(q, INFO)
    assert isinstance(u, Unanswerable) and u.code == "unsupported_metric"


def test_map_filter_is_allowed_on_versus_but_not_on_a_series_record():
    # "X vs Y" is answered at map grain now, so filtering to one map is meaningful
    assert isinstance(validate(parse("Twisted Minds vs ENCE on Lijiang Tower"), INFO), Validated)
    # the series-grain record has no map dimension to filter on
    u = validate(parse("Twisted Minds series record against ENCE on Lijiang Tower"), INFO)
    assert isinstance(u, Unanswerable) and u.code == "unsupported_question"


# ------------------------------------------------------------------- compilation

def _sql(v: Validated, r: Resolved) -> Compiled:
    c = compile_query(v, r)
    assert isinstance(c, Compiled), c
    assert c.sql.count("%s") == len(c.params), (c.sql, c.params)
    return c


def test_leaderboard_reuses_stat_leaderboard_function():
    c = _sql(val("top 5 by eliminations in 2024"), Resolved())
    assert "stat_leaderboard(" in c.sql
    assert c.params == ["Eliminations", 2024, None, 1, 5, "total"]
    assert c.coverage_stat == "Eliminations" and c.coverage_season == 2024


def test_leaderboard_ascending_wraps_the_function():
    c = _sql(val("worst 5 players by deaths"), Resolved())
    assert "stat_leaderboard(" in c.sql and "ORDER BY total ASC" in c.sql and c.params[-1] == 5


def test_a_ranking_names_the_column_it_is_ordered_by_and_nothing_else_does():
    for q, r, column in [("top 5 by eliminations in 2024", Resolved(), "total"),
                         ("highest average healing per map", Resolved(), "avg_per_map"),
                         ("best K/D in 2026", Resolved(), "kd_ratio"),
                         ("which team has the best win rate in EMEA", Resolved(), "win_pct"),
                         ("what are the most played maps in 2024", Resolved(), "maps")]:
        c = _sql(val(q), r)
        assert c.ranked_by == column and re.search(rf"ORDER BY {column} |stat_leaderboard\(", c.sql), (q, c.ranked_by, c.sql)
    assert _sql(val("KSAA eliminations"), R_PLAYER).ranked_by is None


def test_leaderboard_average_orders_by_avg():
    c = _sql(val("highest average healing per map"), Resolved())
    assert c.params[-1] == "avg"


def test_map_floor_applies_where_a_small_sample_can_win():
    # an ascending total, a per-map average and a rate, on each leaderboard path: the function, the sliced
    # aggregate, the role rows and the derived K/D
    for question in ("worst 5 players by deaths", "highest average healing per map", "highest kd in 2024",
                     "least deaths on Lijiang Tower", "which support had the least deaths in 2024",
                     "highest K/D Ratio in 2024"):
        c = _sql(val(question), Resolved())
        assert c.min_maps_floor == LEADERBOARD_MIN_MAPS, question
        assert LEADERBOARD_MIN_MAPS in c.params, question
    # a FACEIT rate key (stat_kind derived_rate) is a rate too, ranked descending
    info = SchemaInfo(**{**INFO.__dict__, "stat_kinds": {"Eliminations/10m": "derived_rate"}})
    v = validate(parse("highest eliminations/10m in 2026"), info)
    assert isinstance(v, Validated)
    assert _sql(v, Resolved()).min_maps_floor == LEADERBOARD_MIN_MAPS


def test_no_map_floor_on_a_descending_total_or_an_explicit_minimum():
    for question in ("most deaths in 2024", "most eliminations on Lijiang Tower", "which tank had the most deaths in 2024"):
        c = _sql(val(question), Resolved())
        assert c.min_maps_floor is None and LEADERBOARD_MIN_MAPS not in c.params, question
    c = _sql(val("least deaths in 2024 with at least 2 maps"), Resolved())
    assert c.min_maps_floor is None and 2 in c.params


def test_leaderboard_sliced_by_map_uses_typed_columns_only():
    c = _sql(val("most eliminations on Lijiang Tower"), Resolved())
    assert "agg_player_stats" in c.sql and "sum_eliminations" in c.sql and "map_name = %s" in c.sql
    assert "Lijiang Tower" in c.params and "stat_leaderboard" not in c.sql


def test_leaderboard_over_several_championships_uses_any():
    c = _sql(val("most healing in the 2024 main event"), Resolved())
    lists = [p for p in c.params if isinstance(p, list)]
    assert "= ANY(%s)" in c.sql and sorted(lists[0]) == ["7af2d2fa", "f57f9c5f"]
    assert c.coverage_championship is None  # more than one championship: coverage by season only


def test_entity_stat_uses_long_format_with_coverage():
    c = _sql(val("how many eliminations did player KSAA have in 2024"), R_PLAYER)
    assert "agg_player_stat_long" in c.sql and "maps_played" in c.sql and c.params[:1] == ["p1"] and "Eliminations" in c.params
    assert c.sample_columns == ("maps_with_stat", "maps_played")


def test_entity_stat_sliced_by_mode_uses_typed_table():
    c = _sql(val("what was player KSAA's average healing on control maps"), R_PLAYER)
    assert "agg_player_stats" in c.sql and "game_mode = %s" in c.sql and "sum_healing_done" in c.sql


def test_kd_ratio_compiles_from_sums():
    c = _sql(val("which player has the highest kd"), Resolved())
    assert "sum(a.sum_eliminations)::numeric / nullif(sum(a.sum_deaths), 0)" in c.sql and "ORDER BY kd_ratio DESC" in c.sql


def test_team_record_and_map_record():
    v = validate(StructuredQuery(intent="team_record", entity="team", metric="record", filters=Filters(team="tm", season=2024)), INFO)
    c = _sql(v, R_TEAM)
    # team-level aggregates key on org_key; an unmapped team id keys as team:<id>
    assert "agg_team_matches" in c.sql and c.params == ["team:t1", 2024]
    v = validate(StructuredQuery(intent="team_record", entity="team", metric="record", filters=Filters(team="tm", mode="Control")), INFO)
    c = _sql(v, R_TEAM)
    # series counted once each, from the fact view: summing agg_team_maps' per-map `matches` gave Virtus pro 57 for 15
    assert "fact_team_maps" in c.sql and "count(DISTINCT t.match_id) AS matches" in c.sql and "game_mode = %s" in c.sql


def test_team_leaderboard_by_win_rate():
    c = _sql(val("which team has the best win rate in EMEA"), Resolved())
    assert "agg_team_matches" in c.sql and "region = %s" in c.sql and "ORDER BY win_pct DESC" in c.sql


def test_head_to_head_keys_both_sides_by_org_and_presents_from_the_first_named():
    v = validate(parse("Twisted Minds series record against ENCE in 2024"), INFO)
    c = _sql(v, Resolved(team_id="t2", opponent_id="t1", names={"team": "Twisted Minds", "opponent": "ENCE"}))
    # from the first-named team's row of each series, by org key: a raw team id never matched an org's series
    assert "fact_team_matches" in c.sql and c.params[2:4] == ["team:t2", "team:t1"]
    assert "fact_team_matches.org_key = %s AND fact_team_matches.opponent_org_key = %s" in c.sql
    assert "HAVING count(*) > 0" in c.sql
    c = _sql(v, Resolved(team_id="spacestation-gaming", subject_type="org", opponent_id="t1",
                         names={"team": "SpaceStation Gaming", "opponent": "ENCE"}))
    assert c.params[2:4] == ["spacestation-gaming", "team:t1"]
    u = compile_query(v, Resolved(team_id="t1"))
    assert isinstance(u, Unanswerable) and u.code == "invalid_query"


def test_map_stats_for_team_player_and_global():
    c = _sql(val("which map does Twisted Minds win the most"), R_TEAM)
    assert "fact_team_maps" in c.sql and "count(DISTINCT match_id) AS matches" in c.sql
    assert "GROUP BY map_name" in c.sql and "ORDER BY win_pct" in c.sql
    c = _sql(val("KSAA eliminations by map"), R_PLAYER)
    assert "agg_player_stats" in c.sql and "eliminations_total" in c.sql
    c = _sql(val("what are the most played maps in 2024"), Resolved())
    assert "agg_map_modes" in c.sql and "avg_duration_seconds" in c.sql and "ORDER BY maps DESC" in c.sql
    c = _sql(val("best mode for KSAA"), R_PLAYER)
    assert "GROUP BY game_mode" in c.sql


def test_stat_availability_sql():
    c = _sql(val("do you have final blows for 2026"), Resolved())
    assert "stat_coverage_season" in c.sql and c.params == ["Final Blows", 2026]
    c = _sql(val("what stats are available"), Resolved())
    assert c.params == [] and "WHERE" not in c.sql


# --------------------------------------------------------------------- role

def test_role_alone_reuses_the_leaderboard_function_with_p_role():
    """The bug: "tank with the most kills" used to drop "tank" silently and rank everyone."""
    c = _sql(val("tank with the most kills"), Resolved())
    assert "stat_leaderboard(" in c.sql
    assert c.params == ["Eliminations", None, None, 1, 10, "total", "Tank"]


def test_role_combined_with_a_slice_reads_fact_player_maps_not_the_aggregate():
    # agg_player_stats has no role column; role always reads the raw per-map rows.
    c = _sql(val("tank with the most kills on Lijiang Tower"), Resolved())
    assert "fact_player_maps fp" in c.sql and "agg_player_stats" not in c.sql
    assert "fp.role = %s" in c.sql and "fp.map_name = %s" in c.sql
    assert c.params == ["Lijiang Tower", "Tank", 1, 10]


def test_a_players_own_role_filtered_stat_also_reads_fact_player_maps():
    c = _sql(val("KSAA eliminations as tank"), R_PLAYER)
    assert "fact_player_maps fp" in c.sql and "fp.player_id = %s" in c.sql and "fp.role = %s" in c.sql
    assert c.params == ["p1", "Tank"]


def test_role_is_scoped_to_player_leaderboards_and_player_stats():
    # role is per player per map; a team-grain question has no clean meaning for it
    u = validate(parse("Twisted Minds record as tank"), INFO)
    assert isinstance(u, Unanswerable) and u.code == "unsupported_question" and "Tank" in u.reason


def test_role_requires_a_typed_stat_same_rule_as_map_and_mode():
    q = StructuredQuery(intent="leaderboard", entity="player", metric="K/D Ratio", filters=Filters(role="Tank"))
    u = validate(q, INFO)
    assert isinstance(u, Unanswerable) and u.code == "unsupported_metric" and "role" in u.reason


def test_every_param_is_bound_never_interpolated():
    for q, r in [("most eliminations on Lijiang Tower in 2024", Resolved()), ("KSAA damage dealt on Lijiang Tower", R_PLAYER),
                 ("Twisted Minds record on control", R_TEAM), ("Twisted Minds vs ENCE", R_H2H)]:
        c = _sql(val(q), r)
        assert "Lijiang" not in c.sql and "2024" not in c.sql and "t1" not in c.sql and "p1" not in c.sql


# ------------------------------------------------- a competition answers to its FACEIT name and its displayed name

def _competitions():
    info = SchemaInfo()
    rows = {  # id: (FACEIT's stored name, the displayed OWCS name, season, region)
        "s8na": ("S8 NA OWCS Central - Regular Season", "OWCS 2026 NA Stage 1 Regular Season", 2026, "na"),
        "s9na_rs": ("S9 NA OWCS Central - Regular Season", "OWCS 2026 NA Stage 2 Regular Season", 2026, "na"),
        "s9na_po": ("S9 NA OWCS Central - Playoffs", "OWCS 2026 NA Stage 2 Playoffs", 2026, "na"),
        "s9emea_po": ("S9 EMEA OWCS Central - Playoffs", "OWCS 2026 EMEA Stage 2 Playoffs", 2026, "emea"),
        "s5na_po": ("S5 NA OWCS Central - Playoffs", "OWCS 2025 NA Stage 2 Playoffs", 2025, "na"),
        "g24": ("OWCS 2024: NA Stage 1 - Group A", "OWCS 2024: NA Stage 1 - Group A", 2024, "na"),
    }
    for cid, (stored, shown, season, region) in rows.items():
        info.championships[cid], info.championship_display[cid] = stored, shown
        info.championship_season[cid], info.championship_region[cid] = season, region
    return info


def _ids(info, text, season=None, region=None):
    return [cid for cid, _ in info.match_championships(text, season, region)]


def test_the_displayed_owcs_name_is_searchable():
    info = _competitions()
    assert _ids(info, "stage 2 playoffs", 2026, "na") == ["s9na_po"]
    assert _ids(info, "stage 2 regular season", 2026, "na") == ["s9na_rs"]
    assert _ids(info, "stage 2", 2025, "na") == ["s5na_po"]


def test_the_stored_faceit_name_stays_searchable_too():
    info = _competitions()
    assert _ids(info, "central playoffs", 2026, "na") == ["s9na_po"]
    assert sorted(_ids(info, "OWCS Central", 2026, "na")) == ["s8na", "s9na_po", "s9na_rs"]


def test_a_stage_number_is_not_read_out_of_a_year():
    """'2' is in '2026': 'stage 2' must not match Stage 1 of 2026."""
    info = _competitions()
    assert "s8na" not in _ids(info, "stage 2", 2026, "na")
    assert _ids(info, "stage 1", 2026, "na") == ["s8na"]


def test_season_and_region_come_from_the_championship_not_its_name():
    """FACEIT League names carry no year; the 2026 filter must still find them."""
    info = _competitions()
    assert _ids(info, "playoffs", 2026, "na") == ["s9na_po"]
    assert _ids(info, "playoffs", 2026, "emea") == ["s9emea_po"]


def test_words_cannot_be_assembled_from_two_different_names():
    info = _competitions()
    # 'regular season' is in the stored name of s9na_rs and 'playoffs' in the stored name of s9na_po: no one name has both
    assert _ids(info, "regular season playoffs", 2026, "na") == []


# ------------------------------------------------------------------- relative periods

def _period_info():
    from datetime import datetime, timezone
    d = lambda m, day: datetime(2026, m, day, tzinfo=timezone.utc)  # noqa: E731
    info = SchemaInfo(**{**INFO.__dict__})
    info.championships = {"na1": "S8 NA", "eu1": "S8 EMEA", "na2": "S9 NA", "eu2": "S9 EMEA", "fin": "World Finals",
                          "old": "OWCS 2024 NA Stage 4"}
    info.championship_display = {"na1": "OWCS 2026 NA Stage 1 Regular Season", "eu1": "OWCS 2026 EMEA Stage 1 Playoffs",
                                 "na2": "OWCS 2026 NA Stage 2 Playoffs", "eu2": "OWCS 2026 EMEA Stage 2 Playoffs",
                                 "fin": "OWCS 2026 World Finals", "old": "OWCS 2024 NA Stage 4"}
    info.championship_season = {"na1": 2026, "eu1": 2026, "na2": 2026, "eu2": 2026, "fin": 2026, "old": 2024}
    info.championship_region = {"na1": "na", "eu1": "emea", "na2": "na", "eu2": "emea", "fin": "international", "old": "na"}
    info.championship_dates = {"na1": (d(3, 21), d(4, 11)), "eu1": (d(3, 22), d(4, 10)), "na2": (d(6, 13), d(7, 6)),
                               "fin": (d(9, 1), d(9, 3)), "old": (datetime(2024, 9, 1, tzinfo=timezone.utc),) * 2}
    return info


def test_this_stage_is_the_latest_stage_with_series_and_the_note_says_which_and_when():
    from owcsmuse.nlq.validate import resolve_period
    q, note = resolve_period(parse("most deaths this stage"), _period_info())
    # EMEA Stage 2 has no series yet (no dates), and the World Finals is no stage: NA's Stage 2 is the latest stage
    assert (q.filters.season, q.filters.championship, q.filters.period) == (2026, "stage 2", None)
    assert note == ("'this stage' is read as OWCS 2026 Stage 2 (NA), the most recent stage in scope, "
                    "played 2026-06-13 to 2026-07-06.")


def test_last_stage_and_a_region_and_a_competition_word():
    from owcsmuse.nlq.validate import resolve_period
    q, note = resolve_period(parse("most deaths last stage"), _period_info())
    assert (q.filters.season, q.filters.championship) == (2026, "stage 1") and "(EMEA and NA)" in note
    q, note = resolve_period(parse("most deaths in emea this stage playoffs"), _period_info())
    assert (q.filters.championship, q.filters.region) == ("stage 1 playoffs", "emea") and "(EMEA)" in note


def test_seasons_are_the_data_not_the_calendar():
    from owcsmuse.nlq.validate import resolve_period
    q, note = resolve_period(parse("most deaths this year"), _period_info())
    assert q.filters.season == 2026 and "the most recent season in scope" in note
    q, note = resolve_period(parse("most deaths last season"), _period_info())
    assert q.filters.season == 2024                          # the season before, with data: not 2025
    q, note = resolve_period(parse("most deaths this year in 2024"), _period_info())
    assert q.filters.season == 2024 and "the year asked for is used" in note


def test_a_period_with_nothing_to_read_is_no_data_not_everything():
    from owcsmuse.nlq.validate import resolve_period
    info = _period_info()
    info.championship_dates = {"fin": info.championship_dates["fin"]}
    u = resolve_period(parse("most deaths this stage"), info)
    assert isinstance(u, Unanswerable) and u.code == "no_data"
    u = resolve_period(parse("most deaths last season"), info)
    assert isinstance(u, Unanswerable) and u.code == "no_data"


def test_a_series_record_with_a_player_on_either_side_puts_him_on_a_line_up():
    v = validate(parse("zeruhh series record against sugarfree in 2024"), INFO)
    c = _sql(v, Resolved(player_id="p1", subject_type="player", opponent_id="p2", opponent_type="player",
                         names={"player": "zeruhh", "opponent": "sugarfree"}))
    # each on his own side's line-up (042), scored from the first-named side's row
    assert c.sql.count("series_lineups l") == 2 and c.params[2:4] == ["p1", "p2"]
    assert "l.team_id = fact_team_matches.team_id" in c.sql and "l.team_id = fact_team_matches.opponent_team_id" in c.sql
