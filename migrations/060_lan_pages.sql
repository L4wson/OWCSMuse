-- 060: LAN match pages.
--
-- FACEIT holds nothing for the OWCS World Finals, Midseason Championships and Champions Clash, and Liquipedia holds their
-- results, maps, picks and bans but never a player stat. A set of LAN match pages has both, with six stats per player per
-- map (eliminations, assists, deaths, damage, healing, mitigation). The site is configured, not named (docs/lan-stats.md).
--
-- These tables are a parsed copy of the pages, rebuilt per match by `python -m owcsmuse lan load`. Every row says
-- source = 'lan', so nothing here can be read as FACEIT's or Liquipedia's. Results stay Liquipedia's: the pages' own
-- scores, winners and bans are kept to be cross-checked (`lan crosscheck`), never to answer from. What answers read from
-- here is the player stats, in 061.
--
-- Identity is decided, never guessed (as 027): lan_team_links and lan_player_links are written only from the reviewed
-- file scope/lan_links.json. A team is linked to the Liquipedia team name it plays under and a player to a Liquipedia
-- player page, so both reach the identity already decided for that name or page and follow it if that decision changes.
-- (Numbered from 060: 055-059 are left to the branch being written alongside this one.)

CREATE TABLE lan_events (
    event_id        integer PRIMARY KEY,                -- the pages' own ids, here and below
    slug            text NOT NULL UNIQUE,
    name            text NOT NULL,
    championship_id text NOT NULL,                      -- the `lp:` championship it is (scope/lan_events.json)
    event_type      text NOT NULL DEFAULT 'lan' CHECK (event_type = 'lan'),
    starts_on       timestamptz NOT NULL,
    ends_on         timestamptz NOT NULL,
    source          text NOT NULL DEFAULT 'lan' CHECK (source = 'lan'),
    loaded_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE lan_teams (
    team_id integer PRIMARY KEY,
    name    text NOT NULL,
    source  text NOT NULL DEFAULT 'lan' CHECK (source = 'lan')
);

CREATE TABLE lan_players (
    player_id   integer PRIMARY KEY,
    alias       text NOT NULL,
    real_name   text,
    nationality text,
    source      text NOT NULL DEFAULT 'lan' CHECK (source = 'lan')
);

CREATE TABLE lan_matches (
    match_id         integer PRIMARY KEY,
    event_id         integer NOT NULL REFERENCES lan_events (event_id) ON DELETE CASCADE,
    slug             text NOT NULL UNIQUE,
    phase            text NOT NULL,
    team1_id         integer NOT NULL REFERENCES lan_teams (team_id),
    team2_id         integer NOT NULL REFERENCES lan_teams (team_id),
    score1           integer NOT NULL,
    score2           integer NOT NULL,
    starts_at        timestamptz NOT NULL,               -- in the event's year; up to an hour off Liquipedia's
    starts_at_stated timestamptz NOT NULL,               -- as the page has it
    event_type       text NOT NULL DEFAULT 'lan' CHECK (event_type = 'lan'),
    source           text NOT NULL DEFAULT 'lan' CHECK (source = 'lan'),
    lp_objectname    text UNIQUE,                        -- the same series on Liquipedia, once both teams are linked
    lp_flip          boolean,                            -- its team 1 is this match's team 2
    loaded_at        timestamptz NOT NULL DEFAULT now(),
    CHECK ((lp_objectname IS NULL) = (lp_flip IS NULL))
);

CREATE TABLE lan_maps (
    match_id     integer NOT NULL REFERENCES lan_matches (match_id) ON DELETE CASCADE,
    round_number integer NOT NULL CHECK (round_number >= 1),  -- play order
    map_index    integer NOT NULL,                            -- the page's own number
    map_name     text NOT NULL,
    game_mode    text NOT NULL,
    score1       numeric,
    score2       numeric,
    winner       smallint NOT NULL CHECK (winner IN (0, 1, 2)),
    source       text NOT NULL DEFAULT 'lan' CHECK (source = 'lan'),
    PRIMARY KEY (match_id, round_number)
);

CREATE TABLE lan_bans (
    match_id     integer NOT NULL,
    round_number integer NOT NULL,
    side         smallint NOT NULL CHECK (side IN (1, 2)),    -- the team that banned
    hero         text NOT NULL,                               -- canonical spelling (heroes, 049)
    source       text NOT NULL DEFAULT 'lan' CHECK (source = 'lan'),
    PRIMARY KEY (match_id, round_number, side),
    FOREIGN KEY (match_id, round_number) REFERENCES lan_maps (match_id, round_number) ON DELETE CASCADE
);

CREATE TABLE lan_player_maps (
    match_id         integer NOT NULL,
    round_number     integer NOT NULL,
    player_id        integer NOT NULL REFERENCES lan_players (player_id),
    side             smallint NOT NULL CHECK (side IN (1, 2)),
    role             text CHECK (role IN ('Tank', 'Damage', 'Support')),
    eliminations     integer,
    assists          integer,
    deaths           integer,
    damage_dealt     integer,
    healing_done     integer,
    damage_mitigated integer,
    source           text NOT NULL DEFAULT 'lan' CHECK (source = 'lan'),
    PRIMARY KEY (match_id, round_number, player_id),
    FOREIGN KEY (match_id, round_number) REFERENCES lan_maps (match_id, round_number) ON DELETE CASCADE
);
CREATE INDEX lan_player_maps_player_idx ON lan_player_maps (player_id);

CREATE TABLE lan_team_links (
    team_id         integer PRIMARY KEY REFERENCES lan_teams (team_id) ON DELETE CASCADE,
    liquipedia_name text NOT NULL UNIQUE                -- fold_name() of the name Liquipedia's matches use
);

CREATE TABLE lan_player_links (
    player_id integer PRIMARY KEY REFERENCES lan_players (player_id) ON DELETE CASCADE,
    page      text NOT NULL                             -- Liquipedia player page: entity_anchors.anchor. Not unique:
                                                        -- the pages can hold two records of one person (Checkmate)
);
CREATE INDEX lan_player_links_page_idx ON lan_player_links (page);
