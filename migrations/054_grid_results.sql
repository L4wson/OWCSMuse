-- 054: finished OWCS Grid games, so the end screen can say how a result compares with everyone else's.
--
-- One row per finished game: which puzzle, how many cells were filled, how rare the board was, how many guesses it took.
-- Nothing about the player is stored - no IP, no user agent, no account, no names picked. `game_id` is a random id the
-- browser makes for that one game, only so that reloading the end screen does not count the game twice: another puzzle
-- gets another id, so two rows cannot be tied to one person. The day is kept, not the time. Do not add such a column.
--
--   score         cells filled, 0 to 9
--   board_rarity  sum over the filled cells of 100 less the player's notability score (owcsmuse/grid/rarity.py); worked
--                 out by the service from the answers sent, never taken from the browser
--   guesses_used  1 to 9: a game ended without a guess is not a result
--
-- The primary key leads with the puzzle, which is how a comparison reads the table.

CREATE TABLE grid_results (
    puzzle_number integer  NOT NULL CHECK (puzzle_number > 0),
    game_id       uuid     NOT NULL,
    score         smallint NOT NULL CHECK (score BETWEEN 0 AND 9),
    board_rarity  smallint NOT NULL CHECK (board_rarity BETWEEN 0 AND 900),
    guesses_used  smallint NOT NULL CHECK (guesses_used BETWEEN 1 AND 9),
    finished_on   date     NOT NULL DEFAULT (now() AT TIME ZONE 'utc')::date,
    PRIMARY KEY (puzzle_number, game_id),
    CHECK (score <= guesses_used)
);

-- the daily ceiling on new rows counts one day's
CREATE INDEX grid_results_finished_on_idx ON grid_results (finished_on);

COMMENT ON TABLE grid_results IS
    'One row per finished OWCS Grid game. Nothing about the player: game_id is random and used for one game only.';
