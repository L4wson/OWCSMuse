-- 053: player rankings without the team-identity lookups they never use, and main roles worked out once.
--
-- fact_player_maps looks up the identity of both teams for every row (team_identity_at, 026). stat_leaderboard() read it
-- to rank players by one stat and never looked at a team: 1 s of every ranking. With a role it was far worse:
-- player_primary_roles counts every player's maps over the same view, and as an EXISTS it was worked out again for the
-- rows it was tested on, so "most eliminations by a tank" took 10 s on a local copy of production.
--
-- player_map_rows is the rows of fact_player_maps (same joins, same scope, same phantom-map rule) with no team identity.
-- player_primary_roles is 036's view and stat_leaderboard() is 047's function, text unchanged except where they read,
-- and that the main roles are read once, as an array. Same columns, same rows, no data written.

CREATE OR REPLACE VIEW player_map_rows AS
SELECT mp.match_id, mp.round_number, mp.player_id, mp.team_id, m.championship_id, c.season, c.scope_region AS region,
       mp.role, mp.stats
  FROM match_players mp
  JOIN match_rounds  r ON r.match_id = mp.match_id AND r.round_number = mp.round_number
  JOIN matches       m ON m.match_id = mp.match_id
  JOIN championships c ON c.championship_id = m.championship_id
 WHERE m.ingest_state = 'complete' AND c.include
   AND NOT EXISTS (SELECT 1 FROM phantom_maps p WHERE p.match_id = mp.match_id AND p.round_number = mp.round_number);

COMMENT ON VIEW player_map_rows IS
    'The rows of fact_player_maps without its team-identity lookups: for reads that need no team.';

CREATE OR REPLACE VIEW player_primary_roles AS
SELECT player_id, season, role
  FROM (SELECT player_id, season, role,
               rank() OVER (PARTITION BY player_id, season ORDER BY count(*) DESC) AS rk
          FROM player_map_rows
         WHERE role IS NOT NULL
         GROUP BY player_id, season, role) x
 WHERE rk = 1;

CREATE OR REPLACE FUNCTION stat_leaderboard(
    p_stat text, p_season integer DEFAULT NULL, p_championship text DEFAULT NULL,
    p_min_maps integer DEFAULT 1, p_limit integer DEFAULT 20, p_order text DEFAULT 'total',
    p_role text DEFAULT NULL
) RETURNS TABLE (
    player_id text, nickname text, maps_with_stat bigint, maps_played bigint, coverage_pct numeric,
    total numeric, avg_per_map numeric, seasons integer[]
) LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
    WITH kind AS (SELECT stat_kind(p_stat) AS k),
    comp AS (SELECT numerator, denominator FROM stat_rate_components(p_stat)),
    base AS (
        SELECT f.player_id, f.season, f.stats,
               stat_num(f.stats ->> p_stat) AS v,
               stat_num(f.stats ->> (SELECT numerator FROM comp))   AS num,
               stat_num(f.stats ->> (SELECT denominator FROM comp)) AS den
        FROM player_map_rows f
        WHERE (p_season IS NULL OR f.season = p_season)
          AND (p_championship IS NULL OR f.championship_id = p_championship)
          AND (p_role IS NULL OR (f.role = p_role AND f.season || ':' || f.player_id = ANY (ARRAY(
                SELECT r.season || ':' || r.player_id FROM player_primary_roles r WHERE r.role = p_role))))
          AND (SELECT k FROM kind) <> 'non_numeric'
    )
    SELECT
        b.player_id, player_display_name(p.display_name, p.nickname, p.game_player_name),
        count(*) FILTER (WHERE b.v IS NOT NULL) AS maps_with_stat,
        count(*) AS maps_played,
        round(100.0 * count(*) FILTER (WHERE b.v IS NOT NULL) / count(*), 1) AS coverage_pct,
        CASE WHEN (SELECT k FROM kind) = 'countable' THEN sum(b.v)
             WHEN (SELECT count(*) FROM comp) = 1 THEN round(stat_rate_scale(p_stat) * sum(b.num) FILTER (WHERE b.v IS NOT NULL AND b.num IS NOT NULL AND b.den IS NOT NULL)
                   / nullif(sum(b.den) FILTER (WHERE b.v IS NOT NULL AND b.num IS NOT NULL AND b.den IS NOT NULL), 0), 4)
        END AS total,
        CASE WHEN (SELECT k FROM kind) = 'countable' THEN avg(b.v)
             WHEN (SELECT count(*) FROM comp) = 1 THEN round(stat_rate_scale(p_stat) * sum(b.num) FILTER (WHERE b.v IS NOT NULL AND b.num IS NOT NULL AND b.den IS NOT NULL)
                   / nullif(sum(b.den) FILTER (WHERE b.v IS NOT NULL AND b.num IS NOT NULL AND b.den IS NOT NULL), 0), 4)
             ELSE avg(b.v) END AS avg_per_map,
        array_agg(DISTINCT b.season ORDER BY b.season) FILTER (WHERE b.v IS NOT NULL) AS seasons
    FROM base b
    JOIN players p ON p.player_id = b.player_id
    GROUP BY b.player_id, p.display_name, p.nickname, p.game_player_name
    HAVING count(*) FILTER (WHERE b.v IS NOT NULL) >= greatest(p_min_maps, 1)
    ORDER BY CASE WHEN p_order = 'avg'
                  THEN (CASE WHEN (SELECT k FROM kind) = 'countable' THEN avg(b.v)
                             WHEN (SELECT count(*) FROM comp) = 1 THEN sum(b.num) FILTER (WHERE b.v IS NOT NULL AND b.num IS NOT NULL AND b.den IS NOT NULL)
                                  / nullif(sum(b.den) FILTER (WHERE b.v IS NOT NULL AND b.num IS NOT NULL AND b.den IS NOT NULL), 0)
                             ELSE avg(b.v) END)
                  ELSE (CASE WHEN (SELECT k FROM kind) = 'countable' THEN sum(b.v)
                             WHEN (SELECT count(*) FROM comp) = 1 THEN sum(b.num) FILTER (WHERE b.v IS NOT NULL AND b.num IS NOT NULL AND b.den IS NOT NULL)
                                  / nullif(sum(b.den) FILTER (WHERE b.v IS NOT NULL AND b.num IS NOT NULL AND b.den IS NOT NULL), 0)
                             ELSE avg(b.v) END) END DESC NULLS LAST,
             maps_with_stat DESC, b.player_id            -- a deterministic last key: a planner change cannot reorder ties
    LIMIT p_limit
$$;
