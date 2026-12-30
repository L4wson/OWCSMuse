-- 055: OWCS Korea, OWCS China and the Asia events (Stage 5), from Liquipedia alone.
--
-- They load as Liquipedia-only championships (038: `lp:<root page>`), so nothing about their storage is new; only the
-- region tags are. `korea` and `china` are the regional leagues. `asia` is the Asia main events and wild cards, where
-- Korean teams meet Japan's and the Pacific's: its own tag, so an Asia series is never a Korea stage's
-- (owcsmuse/regions.py has the rule for when a Korea question counts them).
--
-- Every FACEIT championship keeps the region it has.

ALTER TABLE championships DROP CONSTRAINT IF EXISTS championships_scope_region_check;
ALTER TABLE championships ADD CONSTRAINT championships_scope_region_check
    CHECK (scope_region IN ('na', 'emea', 'international', 'korea', 'china', 'asia', 'other'));

INSERT INTO region_sources (region, sources, player_stats, note) VALUES
    ('china', '{liquipedia}', false, 'OWCS China (from 2025): Liquipedia carries results, map scores and line-ups, never player stats'),
    ('asia',  '{liquipedia}', false, 'Asia main events and wild cards: Liquipedia carries results, map scores and line-ups, never player stats')
ON CONFLICT (region) DO UPDATE SET sources = EXCLUDED.sources, player_stats = EXCLUDED.player_stats, note = EXCLUDED.note;

-- 052's `series`, the same columns and rows. Its Liquipedia half matched every record against every team-name anchor and
-- then the two sides pair by pair, so its cost grew with the square of the records: twice the series (these events) took
-- 0.6 s against 0.11 s, and every answer reads it several times.
CREATE OR REPLACE VIEW series AS
WITH linked AS (
    SELECT lk.faceit_match_id, lk.lp_objectname, lk.tier, lm.page_url, lm.played_at AS lp_played_at,
           lm.team1_name, lm.team2_name, lm.score1 AS lp_score1, lm.score2 AS lp_score2, lm.best_of AS lp_best_of,
           lm.winner AS lp_winner, lm.n_games
      FROM liquipedia_links lk JOIN liquipedia_matches lm ON lm.objectname = lk.lp_objectname
     WHERE lk.faceit_match_id IS NOT NULL AND NOT lk.provisional AND coalesce(lk.decision, '') <> 'rejected'
), lp_name AS MATERIALIZED (              -- each side of every Liquipedia record, its name folded once
    SELECT lm.objectname, s.side, fold_name(s.name) AS anchor, coalesce(lm.region, '') AS region, lm.played_at
      FROM liquipedia_matches lm
      CROSS JOIN LATERAL (VALUES (1, lm.team1_name), (2, lm.team2_name)) AS s(side, name)
), lp_side AS MATERIALIZED (              -- resolved by a decided anchor, at the series' time; the region's own entry first
    SELECT DISTINCT ON (n.objectname, n.side) n.objectname, n.side, t.team_id
      FROM lp_name n
      JOIN entity_anchors a ON a.anchor_kind = 'team_name' AND a.anchor = n.anchor
                           AND (a.region = '' OR a.region = n.region)
                           AND n.played_at >= a.valid_from AND n.played_at < a.valid_to
      JOIN teams t ON t.team_id = CASE a.entity_type WHEN 'team' THEN a.entity_id
                ELSE 'lp:team:' || a.anchor || CASE WHEN a.region <> '' THEN '|' || a.region ELSE '' END END
     ORDER BY n.objectname, n.side, a.region DESC
), lp_sides AS MATERIALIZED (             -- one row per record: joined to itself, lp_side was compared pair by pair
    SELECT objectname, max(team_id) FILTER (WHERE side = 1) AS team1_id, max(team_id) FILTER (WHERE side = 2) AS team2_id
      FROM lp_side GROUP BY objectname
), oriented AS (   -- is Liquipedia's team 1 FACEIT's faction 1? decided anchors, then names, then an unlevel score, then the winner
    SELECT l.faceit_match_id, l.lp_score1, l.lp_score2, l.lp_best_of, l.lp_winner,
           CASE WHEN a.team1_id = m.faction1_team_id AND a.team2_id = m.faction2_team_id THEN false
                WHEN a.team1_id = m.faction2_team_id AND a.team2_id = m.faction1_team_id THEN true
                WHEN fold_name(l.team1_name) = fold_name(m.faction1_name) OR fold_name(l.team2_name) = fold_name(m.faction2_name) THEN false
                WHEN fold_name(l.team1_name) = fold_name(m.faction2_name) OR fold_name(l.team2_name) = fold_name(m.faction1_name) THEN true
                WHEN l.lp_score1 <> l.lp_score2 AND (l.lp_score1, l.lp_score2) = (m.faction1_score, m.faction2_score) THEN false
                WHEN l.lp_score1 <> l.lp_score2 AND (l.lp_score1, l.lp_score2) = (m.faction2_score, m.faction1_score) THEN true
                WHEN l.lp_winner IN (1, 2) AND m.winner_faction IN ('faction1', 'faction2') THEN (l.lp_winner = 1) <> (m.winner_faction = 'faction1')
           END AS flip
      FROM linked l
      JOIN matches m ON m.match_id = l.faceit_match_id
      LEFT JOIN lp_sides a ON a.objectname = l.lp_objectname
)
SELECT 'faceit:' || m.match_id AS series_id,
       m.match_id, m.match_id AS faceit_match_id, l.lp_objectname,
       m.championship_id,
       coalesce(m.liquipedia_played_at, match_time(m.started_at, m.finished_at, m.configured_at, m.scheduled_at)) AS played_at,
       CASE WHEN m.liquipedia_played_at IS NOT NULL THEN 'liquipedia' ELSE 'faceit' END AS played_at_source,
       CASE WHEN u.use_lp THEN CASE WHEN o.lp_best_of IN (1, 3, 5, 7) AND GREATEST(o.lp_score1, o.lp_score2) <= (o.lp_best_of + 1) / 2 THEN o.lp_best_of
                                    WHEN 2 * GREATEST(o.lp_score1, o.lp_score2) - 1 <= 7 THEN 2 * GREATEST(o.lp_score1, o.lp_score2) - 1 END
            ELSE sc.best_of END AS best_of,
       CASE WHEN u.use_lp THEN CASE WHEN o.lp_best_of IN (1, 3, 5, 7) AND GREATEST(o.lp_score1, o.lp_score2) <= (o.lp_best_of + 1) / 2 THEN 'liquipedia'
                                    WHEN 2 * GREATEST(o.lp_score1, o.lp_score2) - 1 <= 7 THEN 'derived from score' ELSE 'implausible' END
            ELSE sc.best_of_source END AS best_of_source,
       m.faction1_team_id AS side1_team_id, m.faction2_team_id AS side2_team_id,
       CASE WHEN u.use_lp THEN CASE WHEN o.flip THEN o.lp_score2 ELSE o.lp_score1 END ELSE sc.score1 END AS score1,
       CASE WHEN u.use_lp THEN CASE WHEN o.flip THEN o.lp_score1 ELSE o.lp_score2 END ELSE sc.score2 END AS score2,
       CASE WHEN u.use_lp THEN CASE WHEN o.lp_winner NOT IN (1, 2) THEN 0 WHEN o.flip THEN 3 - o.lp_winner ELSE o.lp_winner END
            ELSE CASE m.winner_faction WHEN 'faction1' THEN 1 WHEN 'faction2' THEN 2 ELSE 0 END END AS winner_side,
       CASE WHEN u.use_lp THEN 'liquipedia' ELSE 'faceit' END::text AS result_source,
       m.maps_played,
       CASE WHEN EXISTS (SELECT 1 FROM match_rounds r WHERE r.match_id = m.match_id AND r.source = 'liquipedia') THEN 'liquipedia'
            WHEN EXISTS (SELECT 1 FROM match_rounds r WHERE r.match_id = m.match_id) THEN 'faceit' END AS maps_source,
       m.ingest_state AS state,
       EXISTS (SELECT 1 FROM match_players mp WHERE mp.match_id = m.match_id) AS has_player_stats,
       coalesce(l.tier, 'single-source') AS link_tier,
       ARRAY['faceit'::text] || CASE WHEN l.lp_objectname IS NOT NULL THEN ARRAY['liquipedia'::text] ELSE ARRAY[]::text[] END AS sources,
       'https://www.faceit.com/en/ow2/room/' || m.match_id AS source_url,
       l.page_url AS liquipedia_page_url,
       CASE WHEN u.use_lp THEN 'liquipedia' ELSE sc.score_source END AS score_source,
       CASE WHEN l.lp_objectname IS NOT NULL THEN o.flip END AS lp_flip
  FROM matches m
  JOIN championships c ON c.championship_id = m.championship_id
  LEFT JOIN linked l ON l.faceit_match_id = m.match_id
  LEFT JOIN oriented o ON o.faceit_match_id = m.match_id
  CROSS JOIN LATERAL (SELECT o.flip IS NOT NULL AND o.lp_score1 IS NOT NULL AND o.lp_score2 IS NOT NULL AS use_lp) u
  CROSS JOIN LATERAL series_score(m.match_id, m.faction1_team_id, m.faction2_team_id, m.faction1_score, m.faction2_score, m.best_of) sc
 WHERE has_result(m.ingest_state) AND m.status = 'FINISHED' AND c.include
UNION ALL
SELECT 'lp:' || lm.objectname,
       'lp:' || lm.objectname, NULL, lm.objectname,
       lm.championship_id,
       lm.played_at, 'liquipedia',
       CASE WHEN lm.best_of IN (1, 3, 5, 7) AND GREATEST(lm.score1, lm.score2) <= (lm.best_of + 1) / 2 THEN lm.best_of
            WHEN 2 * GREATEST(lm.score1, lm.score2) - 1 <= 7 THEN 2 * GREATEST(lm.score1, lm.score2) - 1 END,
       CASE WHEN lm.best_of IN (1, 3, 5, 7) AND GREATEST(lm.score1, lm.score2) <= (lm.best_of + 1) / 2 THEN 'liquipedia'
            WHEN 2 * GREATEST(lm.score1, lm.score2) - 1 <= 7 THEN 'derived from score' ELSE 'implausible' END,
       s.team1_id, s.team2_id,
       lm.score1, lm.score2,
       lm.winner, 'liquipedia',
       lm.n_games,
       NULL,
       'result_only',
       false,
       'single-source',
       ARRAY['liquipedia'::text],
       lm.page_url, lm.page_url,
       'liquipedia',
       false
  FROM liquipedia_matches lm
  JOIN championships c ON c.championship_id = lm.championship_id AND c.include
  JOIN lp_sides s ON s.objectname = lm.objectname AND s.team1_id IS NOT NULL AND s.team2_id IS NOT NULL
 WHERE lm.finished AND NOT lm.placeholder AND lm.score1 IS NOT NULL AND lm.score2 IS NOT NULL
   AND lm.winner IN (1, 2)
   AND EXISTS (SELECT 1 FROM liquipedia_links lk
                WHERE lk.lp_objectname = lm.objectname AND lk.faceit_match_id IS NULL
                  AND ((lk.tier = 'unmatched' AND lk.evidence->>'kind' = 'no_faceit_counterpart')
                       OR lk.decision = 'rejected'));

-- 031's source_capabilities, the same columns and rows, reading `series` once instead of twice per championship: with
-- these 35 events and the 2026 World Finals its refresh went to 30 s, and this one takes under a second.
DROP MATERIALIZED VIEW IF EXISTS source_capabilities;
CREATE MATERIALIZED VIEW source_capabilities AS
WITH s AS MATERIALIZED (SELECT championship_id, maps_played, has_player_stats, sources FROM series)
SELECT c.championship_id, c.name, c.scope_region AS region, c.season,
       coalesce(a.series, 0)           AS series,
       coalesce(a.map_results, false)  AS map_results,
       coalesce(a.player_stats, false) AS player_stats,
       coalesce((SELECT array_agg(DISTINCT x) FROM s, unnest(s.sources) x
                  WHERE s.championship_id = c.championship_id), '{}'::text[]) AS sources
  FROM championships c
  LEFT JOIN (SELECT championship_id, count(*) AS series, bool_or(maps_played > 0) AS map_results,
                    bool_or(has_player_stats) AS player_stats
               FROM s GROUP BY championship_id) a USING (championship_id)
 WHERE c.include;
CREATE UNIQUE INDEX source_capabilities_idx ON source_capabilities (championship_id);

-- 037's `entity_names`, the same rows, with one change: a player's matches count the Liquipedia-only series they were
-- fielded in as well as the FACEIT ones. A player known from Liquipedia alone counted none, so any FACEIT player who had
-- ever used the same name was taken for them: "Proper" answered for kevster, who once played under it.
DROP MATERIALIZED VIEW IF EXISTS entity_names;
CREATE MATERIALIZED VIEW entity_names AS
WITH player_matches AS (
    SELECT player_id, match_id, season, started_at FROM fact_player_maps
    UNION ALL
    SELECT a.entity_id, s.match_id, c.season, s.played_at
      FROM series s
      JOIN championships c ON c.championship_id = s.championship_id
      JOIN liquipedia_match_players lp ON lp.lp_objectname = s.lp_objectname
      JOIN entity_anchors a ON a.anchor_kind = 'player_page' AND a.entity_type = 'player' AND a.anchor = lp.page
     WHERE s.sources = ARRAY['liquipedia'::text]
), player_activity AS (
    SELECT player_id,
           count(DISTINCT match_id) AS n,
           array_agg(DISTINCT season ORDER BY season) FILTER (WHERE season IS NOT NULL) AS seasons,
           min(started_at) AS first_at, max(started_at) AS last_at
    FROM player_matches GROUP BY player_id
), team_activity AS (
    SELECT team_id,
           count(DISTINCT match_id) AS n,
           array_agg(DISTINCT season ORDER BY season) FILTER (WHERE season IS NOT NULL) AS seasons,
           min(started_at) AS first_at, max(started_at) AS last_at
    FROM fact_team_matches WHERE org_id IS NULL GROUP BY team_id
), org_activity AS (
    SELECT org_id,
           count(DISTINCT match_id) AS n,
           array_agg(DISTINCT season ORDER BY season) FILTER (WHERE season IS NOT NULL) AS seasons,
           min(started_at) AS first_at, max(started_at) AS last_at
    FROM fact_team_matches WHERE org_id IS NOT NULL GROUP BY org_id
), team_entities AS (
    SELECT t.team_id, t.name AS current_name, t.last_seen_at
      FROM teams t
     WHERE t.name IS NOT NULL AND NOT EXISTS (SELECT 1 FROM team_orgs w WHERE w.team_id = t.team_id)
    UNION ALL
    SELECT t.team_id, COALESCE(team_era_name(t.team_id), t.name), t.last_seen_at
      FROM teams t
     WHERE EXISTS (SELECT 1 FROM team_orgs w WHERE w.team_id = t.team_id)
       AND EXISTS (SELECT 1 FROM team_activity ta WHERE ta.team_id = t.team_id)
), org_names AS (
    SELECT w.org_id, tn.name, max(tn.last_seen_at) AS last_seen_at
      FROM team_orgs w JOIN team_names tn ON tn.team_id = w.team_id
     WHERE tn.first_seen_at >= w.valid_from AND tn.first_seen_at < w.valid_to
     GROUP BY w.org_id, tn.name
    UNION
    SELECT w.org_id, t.name, max(t.last_seen_at)
      FROM team_orgs w JOIN teams t ON t.team_id = w.team_id
     WHERE t.name IS NOT NULL
       AND (t.last_seen_at IS NULL OR (t.last_seen_at >= w.valid_from AND t.last_seen_at < w.valid_to))
     GROUP BY w.org_id, t.name
), current_names AS (                       -- what each entity is called, for the Liquipedia rows below
    SELECT 'player' AS entity_type, p.player_id AS entity_id, player_display_name(p.display_name, p.nickname, p.game_player_name) AS current_name,
           p.last_seen_at, coalesce(pa.n, 0) AS matches, pa.seasons, pa.first_at, pa.last_at
      FROM players p LEFT JOIN player_activity pa ON pa.player_id = p.player_id
    UNION ALL
    SELECT 'org', o.org_id, o.name, NULL::timestamptz, coalesce(oa.n, 0), oa.seasons, oa.first_at, oa.last_at
      FROM orgs o LEFT JOIN org_activity oa ON oa.org_id = o.org_id
    UNION ALL
    SELECT 'team', te.team_id, te.current_name, te.last_seen_at, coalesce(ta.n, 0), ta.seasons, ta.first_at, ta.last_at
      FROM team_entities te LEFT JOIN team_activity ta ON ta.team_id = te.team_id
)
SELECT 'player'::text AS entity_type, p.player_id AS entity_id, p.nickname AS name,
       'current_nickname'::text AS name_kind, fold_name(p.nickname) AS name_folded,
       player_display_name(p.display_name, p.nickname, p.game_player_name) AS current_name, p.last_seen_at, coalesce(pa.n, 0) AS matches,
       pa.seasons, pa.first_at, pa.last_at
FROM players p LEFT JOIN player_activity pa ON pa.player_id = p.player_id
UNION ALL
SELECT 'player', p.player_id, p.game_player_name, 'game_name', fold_name(p.game_player_name),
       player_display_name(p.display_name, p.nickname, p.game_player_name),
       p.last_seen_at, coalesce(pa.n, 0), pa.seasons, pa.first_at, pa.last_at
FROM players p LEFT JOIN player_activity pa ON pa.player_id = p.player_id
WHERE p.game_player_name IS NOT NULL AND fold_name(p.game_player_name) <> fold_name(p.nickname)
UNION ALL
-- the owner's display name (037): shown everywhere, so searchable too
SELECT 'player', p.player_id, p.display_name, 'display_name', fold_name(p.display_name),
       player_display_name(p.display_name, p.nickname, p.game_player_name),
       p.last_seen_at, coalesce(pa.n, 0), pa.seasons, pa.first_at, pa.last_at
FROM players p LEFT JOIN player_activity pa ON pa.player_id = p.player_id
WHERE nullif(p.display_name, '') IS NOT NULL
  AND fold_name(p.display_name) NOT IN (fold_name(p.nickname), fold_name(coalesce(p.game_player_name, '')))
UNION ALL
SELECT 'player', pn.player_id, pn.nickname, 'historical_nickname', fold_name(pn.nickname),
       player_display_name(p.display_name, p.nickname, p.game_player_name),
       pn.last_seen_at, coalesce(pa.n, 0), pa.seasons, pa.first_at, pa.last_at
FROM player_nicknames pn JOIN players p ON p.player_id = pn.player_id
LEFT JOIN player_activity pa ON pa.player_id = pn.player_id
WHERE pn.nickname <> p.nickname
UNION ALL
SELECT 'player', gn.player_id, gn.game_player_name, 'historical_game_name', fold_name(gn.game_player_name),
       player_display_name(p.display_name, p.nickname, p.game_player_name),
       gn.last_seen_at, coalesce(pa.n, 0), pa.seasons, pa.first_at, pa.last_at
FROM player_game_names gn JOIN players p ON p.player_id = gn.player_id
LEFT JOIN player_activity pa ON pa.player_id = gn.player_id
WHERE gn.game_player_name <> coalesce(p.game_player_name, '')
UNION ALL
SELECT 'org', o.org_id, o.name, 'current_name', fold_name(o.name), o.name, max(t.last_seen_at),
       coalesce(max(oa.n), 0), max(oa.seasons), min(oa.first_at), max(oa.last_at)
FROM orgs o JOIN team_orgs w ON w.org_id = o.org_id JOIN teams t ON t.team_id = w.team_id
LEFT JOIN org_activity oa ON oa.org_id = o.org_id
GROUP BY o.org_id, o.name
UNION ALL
SELECT 'org', n.org_id, n.name, 'historical_team_name', fold_name(n.name), o.name, n.last_seen_at,
       coalesce(oa.n, 0), oa.seasons, oa.first_at, oa.last_at
FROM org_names n JOIN orgs o ON o.org_id = n.org_id
LEFT JOIN org_activity oa ON oa.org_id = n.org_id
WHERE fold_name(n.name) <> fold_name(o.name)
UNION ALL
SELECT 'team', te.team_id, te.current_name, 'current_name', fold_name(te.current_name), te.current_name,
       te.last_seen_at, coalesce(ta.n, 0), ta.seasons, ta.first_at, ta.last_at
FROM team_entities te LEFT JOIN team_activity ta ON ta.team_id = te.team_id
WHERE te.current_name IS NOT NULL
UNION ALL
SELECT 'team', tn.team_id, tn.name, 'historical_name', fold_name(tn.name), te.current_name, tn.last_seen_at,
       coalesce(ta.n, 0), ta.seasons, ta.first_at, ta.last_at
FROM team_entities te JOIN team_names tn ON tn.team_id = te.team_id
LEFT JOIN team_activity ta ON ta.team_id = te.team_id
WHERE tn.name <> te.current_name
  AND NOT EXISTS (SELECT 1 FROM team_orgs w WHERE w.team_id = tn.team_id
                    AND tn.first_seen_at >= w.valid_from AND tn.first_seen_at < w.valid_to)
-- Liquipedia: every handle and real name an anchored player's page has carried ...
UNION ALL
SELECT 'player', a.entity_id, n.name, n.kind, fold_name(n.name), c.current_name, n.last_seen_at,
       c.matches, c.seasons, c.first_at, c.last_at
FROM entity_anchors a
JOIN lp_player_names n ON n.page = a.anchor
JOIN current_names c ON c.entity_type = 'player' AND c.entity_id = a.entity_id
WHERE a.anchor_kind = 'player_page' AND fold_name(n.name) <> fold_name(c.current_name)
-- ... and every name an anchored team or org has carried on Liquipedia (the decided name itself, and its template's history)
UNION ALL
SELECT a.entity_type, a.entity_id, n.name, 'lp_team_name', fold_name(n.name), c.current_name, n.last_seen_at,
       c.matches, c.seasons, c.first_at, c.last_at
FROM entity_anchors a
JOIN current_names c ON c.entity_type = a.entity_type AND c.entity_id = a.entity_id
JOIN LATERAL (
    SELECT t.name, t.last_seen_at FROM lp_team_names t
     WHERE fold_name(t.name) = a.anchor AND (a.region = '' OR t.region = a.region OR t.region = '')
       AND t.first_seen_at < a.valid_to AND t.last_seen_at >= a.valid_from
    UNION
    SELECT t2.name, t2.last_seen_at FROM lp_team_names t1 JOIN lp_team_names t2 ON t2.template = t1.template
     WHERE t1.template IS NOT NULL AND fold_name(t1.name) = a.anchor AND (a.region = '' OR t1.region = a.region OR t1.region = '')
       AND t1.first_seen_at < a.valid_to AND t1.last_seen_at >= a.valid_from
       AND t2.first_seen_at < a.valid_to AND t2.last_seen_at >= a.valid_from
) n ON true
WHERE a.anchor_kind = 'team_name' AND fold_name(n.name) <> fold_name(c.current_name);
CREATE INDEX entity_names_idx ON entity_names (entity_type, name_folded);
CREATE INDEX entity_names_id_idx ON entity_names (entity_id);
