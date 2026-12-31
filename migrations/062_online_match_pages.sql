-- 062: match pages for an online stage, beside the LAN events of 060.
--
-- FACEIT ran no 2026 Stage 3 room to a result after its first weekend, so NA and EMEA Stage 3 are Liquipedia-only:
-- results and maps, no player stats. The same match pages that carry the LAN events carry these two stages too, with
-- the same six stats per player per map. They load into the same tables, through the same reviewed links, and reach
-- answers through the same view (061). See docs/lan-stats.md.
--
-- Two things differ from a LAN event, and this migration makes room for both:
--   * an online stage is not a LAN: lan_events and lan_matches say which it is (event_type 'lan' or 'online');
--   * one page holds two championships: the regular season (a FACEIT competition that scope/liquipedia_map.json pairs
--     with Liquipedia's /Regular_Season page) and the playoffs (an `lp:` event). lan_matches.championship_id names the
--     championship of a match whose phase is not the event's own; NULL is the event's.

ALTER TABLE lan_events DROP CONSTRAINT lan_events_event_type_check;
ALTER TABLE lan_events ADD CONSTRAINT lan_events_event_type_check CHECK (event_type IN ('lan', 'online'));

ALTER TABLE lan_matches DROP CONSTRAINT lan_matches_event_type_check;
ALTER TABLE lan_matches ADD CONSTRAINT lan_matches_event_type_check CHECK (event_type IN ('lan', 'online'));

ALTER TABLE lan_matches ADD COLUMN championship_id text;   -- NULL: the event's (lan_events.championship_id)
