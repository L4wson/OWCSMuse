-- 061: the LAN player stats of 060 become player map rows like any other.
--
-- fact_lan_player_maps holds, for a series only Liquipedia has, one row per linked player per map: result, map, mode,
-- date and teams from Liquipedia's record of the series, the six stats and the role from the LAN page. A row exists only
-- where the match, the player and the map name all agree between the two. fact_player_maps and player_map_rows gain
-- those rows, and fact_player_maps says of every row where its stats are from (stats_source: 'faceit' | 'lan').
-- `stats` uses FACEIT's keys, so every reader of a stat reads both; K/D Ratio is worked out as FACEIT does it (no
-- deaths counts as one). The other FACEIT keys do not exist for these maps and are absent, not zero.
--
-- Materialized, for the reason 051 gives for hero bans: it joins the series view, which must not run inside each
-- question. `refresh` rebuilds it before the aggregates that read it.
--
-- The three views below are extended from their live definitions, not from a copy of the migration that last wrote
-- them: a copy would silently undo any change another branch lands in between. Each step fails if it does not find what
-- it extends.

CREATE MATERIALIZED VIEW fact_lan_player_maps AS
SELECT s.match_id, pm.round_number, a.entity_id AS player_id, t.team_id, t.opponent_team_id,
       s.championship_id, c.season, c.scope_region AS region, c.tier, s.played_at AS started_at,
       lr.map_name, lr.game_mode,
       coalesce(map_winner('1', lr.score1, '2', lr.score2, nullif(lr.winner, 0)::text) = t.lp_side::text, false) AS map_won,
       map_is_drawn(lr.score1, lr.score2, nullif(lr.winner, 0)::text) AS map_drawn,
       pm.role, pm.eliminations, pm.deaths, pm.assists,
       pm.damage_dealt::numeric AS damage_dealt, pm.healing_done::numeric AS healing_done,
       pm.damage_mitigated::numeric AS damage_mitigated,
       jsonb_strip_nulls(jsonb_build_object(
           'Role', pm.role, 'Eliminations', pm.eliminations::text, 'Deaths', pm.deaths::text, 'Assists', pm.assists::text,
           'Damage Dealt', pm.damage_dealt::text, 'Healing Done', pm.healing_done::text,
           'Damage Mitigated', pm.damage_mitigated::text,
           'K/D Ratio', round(pm.eliminations::numeric / greatest(pm.deaths, 1), 2)::text)) AS stats,
       ti.org_key, ti.org_id, ti.display_name,
       oi.org_key AS opponent_org_key, oi.org_id AS opponent_org_id, oi.display_name AS opponent_display_name,
       -- all five of this side are linked: then its line-up on this map is known, and nobody else on the roster played it
       count(*) OVER (PARTITION BY pm.match_id, pm.round_number, pm.side) = 5 AS side_complete
  FROM lan_matches om
  JOIN series s ON s.lp_objectname = om.lp_objectname AND s.sources = ARRAY['liquipedia'::text]
  JOIN championships c ON c.championship_id = s.championship_id
  JOIN lan_maps m ON m.match_id = om.match_id
  JOIN liquipedia_rounds lr ON lr.lp_objectname = om.lp_objectname AND lr.round_number = m.round_number
                           AND fold_name(lr.map_name) = fold_name(m.map_name)
  JOIN lan_player_maps pm ON pm.match_id = m.match_id AND pm.round_number = m.round_number
  JOIN lan_player_links l ON l.player_id = pm.player_id
  JOIN entity_anchors a ON a.anchor_kind = 'player_page' AND a.entity_type = 'player' AND a.anchor = l.page
 CROSS JOIN LATERAL (                       -- a Liquipedia-only series' side 1 is Liquipedia's team 1 (041)
       SELECT x.lp_side, CASE x.lp_side WHEN 1 THEN s.side1_team_id ELSE s.side2_team_id END AS team_id,
              CASE x.lp_side WHEN 1 THEN s.side2_team_id ELSE s.side1_team_id END AS opponent_team_id
         FROM (SELECT CASE WHEN om.lp_flip THEN 3 - pm.side ELSE pm.side END AS lp_side) x) t
  LEFT JOIN LATERAL team_identity_at(t.team_id, s.played_at) ti ON true
  LEFT JOIN LATERAL team_identity_at(t.opponent_team_id, s.played_at) oi ON true;
CREATE UNIQUE INDEX fact_lan_player_maps_key ON fact_lan_player_maps (match_id, round_number, player_id);
CREATE INDEX fact_lan_player_maps_player_idx ON fact_lan_player_maps (player_id);

DO $do$
DECLARE
    live   text;
    lp_row constant text := 'false AS has_player_stats';
BEGIN
    -- series: a Liquipedia-only series has player stats when a linked player has a row on its LAN page
    live := pg_get_viewdef('series'::regclass);
    IF (length(live) - length(replace(live, lp_row, ''))) <> length(lp_row) THEN
        RAISE EXCEPTION '061: the series view no longer has exactly one "%"; extend has_player_stats by hand', lp_row;
    END IF;
    EXECUTE 'CREATE OR REPLACE VIEW series AS ' || replace(live, lp_row,
        '(EXISTS ( SELECT 1 FROM lan_matches om
                     JOIN lan_player_maps pm ON pm.match_id = om.match_id
                     JOIN lan_player_links l ON l.player_id = pm.player_id
                     JOIN entity_anchors pa ON pa.anchor_kind = ''player_page'' AND pa.anchor = l.page
                    WHERE om.lp_objectname = lm.objectname)) AS has_player_stats');

    EXECUTE 'CREATE OR REPLACE VIEW fact_player_maps AS
        SELECT f.*, ''faceit''::text AS stats_source FROM (' || rtrim(pg_get_viewdef('fact_player_maps'::regclass), '; ') || ') f
        UNION ALL
        SELECT match_id, round_number, player_id, team_id, opponent_team_id, championship_id, season, region, tier,
               started_at, map_name, game_mode, map_won, map_drawn, role, eliminations, NULL::integer, deaths, assists,
               NULL::integer, NULL::integer, NULL::integer, damage_dealt, healing_done, damage_mitigated,
               NULL::numeric, NULL::numeric, stats, org_key, org_id, display_name, opponent_org_key, opponent_org_id,
               opponent_display_name, ''lan''::text
          FROM fact_lan_player_maps';

    EXECUTE 'CREATE OR REPLACE VIEW player_map_rows AS
        SELECT f.* FROM (' || rtrim(pg_get_viewdef('player_map_rows'::regclass), '; ') || ') f
        UNION ALL
        SELECT match_id, round_number, player_id, team_id, championship_id, season, region, role, stats
          FROM fact_lan_player_maps';
END
$do$;

-- 045's two matviews. fact_player_map_results gains one condition: a line-up stands in for a map's players only where
-- the LAN page does not say who played it. fact_player_versus is unchanged, rebuilt because it reads the first.
DROP MATERIALIZED VIEW fact_player_versus;
DROP MATERIALIZED VIEW fact_player_map_results;

CREATE MATERIALIZED VIEW fact_player_map_results AS
SELECT f.match_id, f.round_number, f.championship_id, f.season, f.region, f.started_at, f.map_name, f.game_mode,
       f.player_id, f.team_id, f.org_key, f.display_name,
       f.opponent_team_id, f.opponent_org_key, f.opponent_display_name,
       f.map_won AS won, f.map_drawn AS drawn,
       f.eliminations, f.deaths, f.assists, f.damage_dealt, f.healing_done, f.damage_mitigated,
       'map'::text AS lineup_source
  FROM fact_player_maps f
UNION ALL
SELECT t.match_id, t.round_number, t.championship_id, t.season, t.region, t.started_at, t.map_name, t.game_mode,
       l.player_id, t.team_id, t.org_key, t.display_name,
       t.opponent_team_id, t.opponent_org_key, t.opponent_display_name,
       t.won, t.drawn,
       NULL::int, NULL::int, NULL::int, NULL::numeric, NULL::numeric, NULL::numeric,
       'series'::text
  FROM fact_team_maps t
  JOIN series_lineups l ON l.match_id = t.match_id AND l.team_id = t.team_id
 WHERE NOT EXISTS (SELECT 1 FROM match_players mp WHERE mp.match_id = t.match_id AND mp.round_number = t.round_number)
   AND NOT EXISTS (SELECT 1 FROM fact_lan_player_maps o
                    WHERE o.match_id = t.match_id AND o.round_number = t.round_number AND o.team_id = t.team_id
                      AND (o.side_complete OR o.player_id = l.player_id));
CREATE INDEX fact_player_map_results_player_idx ON fact_player_map_results (player_id, opponent_org_key);
CREATE INDEX fact_player_map_results_map_idx    ON fact_player_map_results (match_id, round_number);
CREATE INDEX fact_player_map_results_org_idx    ON fact_player_map_results (opponent_org_key);

CREATE MATERIALIZED VIEW fact_player_versus AS
SELECT a.match_id, a.round_number, a.championship_id, a.season, a.region, a.started_at, a.map_name, a.game_mode,
       a.player_id, a.team_id, a.org_key, a.display_name,
       b.player_id AS opponent_player_id, b.team_id AS opponent_team_id,
       b.org_key AS opponent_org_key, b.display_name AS opponent_display_name,
       a.won, a.drawn,
       a.eliminations, a.deaths, a.assists, a.damage_dealt, a.healing_done, a.damage_mitigated,
       a.lineup_source
  FROM fact_player_map_results a
  JOIN fact_player_map_results b
    ON b.match_id = a.match_id AND b.round_number = a.round_number AND b.team_id IS DISTINCT FROM a.team_id;
CREATE INDEX fact_player_versus_pair_idx ON fact_player_versus (player_id, opponent_player_id);
CREATE INDEX fact_player_versus_org_idx  ON fact_player_versus (player_id, opponent_org_key);
