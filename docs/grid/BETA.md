# OWCS Grid beta

A small, playable beta of the daily grid, built on branch `grid/beta` on 2026-11-17. It adds no migration, writes
nothing to the database, and stores nothing about visitors. Background: [AUDIT.md](AUDIT.md),
[CELL_COUNTS.md](CELL_COUNTS.md), [PLAN.md](PLAN.md).

Player rarity and comparison came later and do store finished games, anonymously: [RARITY.md](RARITY.md) (2026-12-29).

## January 2027 puzzles (2026-12-29)

Puzzles 46 to 76 cover 2027-01-01 to 2027-01-31, made with `generate_puzzles.py --start-date 2027-01-01 --days 31` and no
rule changed. 14 Medium, 10 Hard, 7 Easy; only #63 missed its target (Easy wanted, Medium made). No two puzzles within 21
days share more than 2 clues. Run output: `runs/generate_2027-01-01_31d_seed20270101.txt`. **The last puzzle is for
2027-01-31:** generate February before then, and run `build_rarity.py` after it.

## Tester fixes (2026-12-03)

The latest state. Where a later section disagrees, this one is right.

- **A line-up is proof of play (owner, 2026-12-03, second pass).** Liquipedia's line-ups for the stages with no map
  stats list no player who did not play, and FACEIT's hold a substitute only when he played a map. So every "did
  they play" clue counts a series line-up as well as a map: played in a season or region, all three seasons, NA and
  EMEA, played for an org, N+ orgs, won a stage, stage finalist. Their "can't verify" cases for a line-up with no
  maps are gone. Roles, "N+ maps" and stat clues still need map stats: a line-up says nothing about how many maps,
  in which role or with which numbers. "N+ orgs" still can't judge a player with an unmapped team.
- **Teammates are one organisation's line-ups in one stage.** Map teammates keep their map reason; anyone else on
  the anchor's organisation in a stage the anchor was there for is an answer ("Both on Team Peps in 2026 EMEA Stage
  3"). A stage's regular season and playoffs are one stage. A season was tried first and was too wide: Bliss
  (SpaceStation Gaming, 2025 NA Stage 1) and Kronik (the same org, 2025 NA Stage 3) came out as teammates though
  they never played together.
- **`--rescore`** (was `--rescore-teammates`, still accepted) now recounts every cell, not only teammate ones, with
  the same guarantees: answers only added, clues and dates unchanged, served labels kept. Run file
  `runs/rescore_<date>.txt`. **Not yet run for this pass:** it needs `DATABASE_URL`.

- **"Teammate of" counts shared line-ups (owner's decision).** A player on the same side of the same series' line-up
  as the anchor is an answer even with no map together on record ("On Team Peps's line-up with xzodyal for 4 series,
  2026 EMEA Stage 3 (no map stats)"). Before, they were "can't verify", so on puzzle #1 current Team Peps players
  could not fill "Teammate of xzodyal": their games together are in a stage FACEIT kept no map stats for. FACEIT
  line-ups hold a substitute only when he played a map; a line-up still lists who was rostered, not who played.
- **Applied to published puzzles too (owner's decision),** with `generate_puzzles.py --rescore-teammates` (reads
  the database, no `--start-date`; `--dry-run` prints what would change). It recounts only cells with a teammate
  clue, only adds answers, and keeps every clue, number, date and difficulty label. An answer that was right stays
  right with its old reason, so no finished game turns wrong. It also rewrites the player index. Run file:
  `runs/rescore_teammates_<date>.txt`. **Run 2026-12-03** (`runs/rescore_teammates_2026-12-03.txt`): 130 cells in
  41 puzzles gained answers. On #1, KroxZ and Willys now fill Tank x "Teammate of xzodyal" and Scyle fills Support;
  Rav is still "can't verify" (no role data), and Dip shares no line-up with xzodyal on record.
- **A rescored puzzle carries `rescored`.** One already served keeps its difficulty label; an unserved one is
  relabelled by its new counts (#18, #24, #37, #38, #45 Medium to Easy; #33, #34 Hard to Medium). Line-up teammates
  can make one player fit 6 cells, over the generator's limit of 5. That rule is for choosing a grid, so the file
  check skips it for rescored puzzles. 14 puzzles have such a player.
- **A filled cell shows the player's name only.** The reason stays under the board in "Your answers".
- **Role headers are in sentence case** ("Support", not "SUPPORT").
- **The player index leaves out an earlier name that is another player's Liquipedia handle.** kevster's history
  held "Proper" (the Falcons / ZETA player, whose page is still an undecided class C identity), so typing "proper"
  found only kevster. Removed by hand from `scope/grid_players.json`; the generator drops such names on every run.

## Final pass before the PR (2026-11-17, branch `grid/polish`)

The latest state. Where a later section disagrees, this one is right.

- **Muse points at Grid by default.** A "Daily Grid" link in the masthead and one line under the landing page's
  question box ("Daily Grid · Puzzle #N · difficulty", linking to `/grid`). `VITE_GRID_NAV=false` hides both;
  unset or any other value shows them. The landing-page line renders at once as a plain link and adds the puzzle
  number when `/api/grid/today` answers (no database query behind it); nothing waits on it. `/grid` has an "Ask
  Muse a question" link back to the search.
- **Anchors, the owner's default:** approved only with 2+ seasons, a stage final *and* an international roster,
  capped at the 35 with the most career maps. 35 of the 60 candidates are approved.
  `build_facts.py --reset-approvals` restores that starting value; a plain rebuild keeps edits made by hand.
- **Org mappings and awards:** none applied, none marked reviewed (the owner's defaults).
- **Puzzles 1 and 2 (2026-11-17, -18) are unchanged; 2026-11-19 to 2026-12-31 were regenerated** (puzzles 3 to 45)
  with `--replace-future`. Run output: `runs/generate_2026-11-19_43d_seed20261119.txt`. Largest clue overlap between
  any two puzzles within 21 days: 2 of 6. 25 Medium, 12 Hard, 8 Easy; 5 days missed their target and are relabelled.
- **Season-scoped clues**, added because 35 anchors were too few to fill every day under the variety rules: "Won a
  stage in 2025", "Stage finalist in 2024", "Rostered at a 2026 LAN" and so on, offered when they have 8+ answers.
  Anchors with 7+ teammates are now offered (was 10).
- **A question asked by id reads by name.** A Grid link (`/?q=player:<id> record`) and a shared link to one show
  "sug2rfree record" in the question box, not an empty box, using the names the answer itself resolved. Only when
  every id in the question resolved; a typed question is never rewritten. Frontend only.
- Screenshots of the homepage and `/grid` at 360, 390 and 1280 px: `runs/home_*.png`, `runs/grid_*.png`.

### What Grid's links do to Muse (checked read-only)

- **Suggestions are not affected.** `/suggestions` (`owcsmuse/web.py`, `suggestions()`) is built from the
  aggregates only: top players by maps, top teams by matches, stats by coverage. It never reads `saved_queries` or
  `query_log`.
- **Nothing public lists saved questions.** The API has five routes; the only one that reads `saved_queries` is
  `GET /query/{slug}`, by exact slug, and it returns that one question with `times_asked`. There is no "popular
  questions" view.
- **The owner's own report is affected.** `python -m owcsmuse queries` (`querylog.build_report`) ranks the most
  asked questions and clusters phrasings. Grid links will put many `player:<id> record` rows into the log, all
  `source = ask`, and they will crowd the "most asked" lists. Each is about 0.5 KB; retention prunes answered
  questions after 90 days.
- **Proposed fix (backend, not made):** let `/ask` take an optional `source` (for example `"grid"`), store it in
  the existing `query_log.source` column, and have the report filter or group by it. The frontend would send it
  when a question arrives through `/?q=` with a referrer of `/grid`. That is an API and query-log change, so it is
  left to a later PR.
- **How such a question looks to a visitor:** the answer sentence names the player ("sug2rfree is ...") from the
  answer's own entity spans, and the question box now shows the name too. The id appears only in the URL bar
  before it is replaced by the answer's `/q/<slug>`.

## Polish (2026-11-17, branch `grid/polish`)

The latest state. It changes the rules, the anchors, the links and every puzzle; where a later section disagrees,
this one is right.

- **Every puzzle was regenerated**, today's included: 35 puzzles, 2026-11-17 to 2026-12-21, numbered from 1. That
  breaks the "a published puzzle never changes" rule on purpose and was safe only because nothing had been deployed.
  `generate_puzzles.py --rebuild-all` did it; do not use that flag once anyone has been served a puzzle.
- **Three more rules** (table below): no puzzle shares 3 of its 6 clues with one from the previous 21 days; at most
  one "N+ maps" clue, two "Teammate of" clues, and one stat clue among the rows and one among the columns.
- **Difficulty needs the smallest cell too.** Easy: median 9+ and no cell under 5. Medium: median 7+ and no cell
  under 4. Anything else is Hard, down to the floor of 3. A grid carries the label it earns: 6 of the 35 missed
  their weekday's target and are labelled as what they are (the run file says which).
- **Anchors are curated.** `scope/grid_anchors.json` lists 60 candidates ranked by maps, seasons, stage finals and
  international rosters, each with a one-line reason. `approved` starts true for 2+ seasons and a final or a LAN
  (52 of 60). The generator names approved anchors only. Edit the flags by hand; `build_facts.py` keeps them.
- **Answers link to Muse.** `/?q=<question>` on the Muse site now asks that question as if it had been typed. A
  correct answer and each revealed example link to `/?q=player:<id> record`.
- **The search backtracks.** When a day has no valid grid, the run steps back a day and chooses differently.
- **The pool is wider**, because the stricter rules need more to choose from: mapped orgs with 6+ players (21, was
  8+), anchors with 10+ teammates (was 12), and "N+ maps" at 25, 50, 75, 100, 125, 150 and 175.

| Largest clue overlap between two puzzles within 21 days | 2 of 6 (59 pairs share 2, 59 share 1, 386 share none) |
|---|---|
| Difficulty | 17 Medium, 12 Hard, 6 Easy |
| Role grids | 2 (2026-11-17, 2026-12-09) |
| Distinct clues used | 82, of them 37 anchors |
| Cells with 3 or 4 answers | 34 of 315 |

### The prefilled question and the links

- `web/src/App.jsx`: on the landing page, a `?q=` in the URL is asked through the same `load()` and `/ask` call a
  typed question uses, and the answer's `/q/<slug>` replaces the `/?q=` entry in the history, so Back does not ask
  again. Nothing else in the search flow changed, and nothing in the query pipeline. Tests:
  `web/tests/prefill.test.jsx` (7).
- The link is by id, never by name: three players are called Danny. Muse's parser reads `player:<FACEIT id>` as
  exactly that player, and the app already keeps such ids out of the search box.
- **Only players with a FACEIT id get a link.** A Liquipedia-born id (`lp:player:...`) is not something the parser
  accepts in a question, so those answers carry `"link": null` and show none.
- **Not verified live.** Asking Muse writes the question to `saved_queries` and `query_log`, and this work could
  not write to the database. What is tested: the parser reads the question as a record for that id, and the page
  sends exactly what a typed question sends. Click one link after deploying.

### Step skipped

The request's list of org mappings to apply was left as its placeholder, so none was applied and the golden suite
was not run for that purpose.

## Mixed clues (added 2026-11-17, branch `grid/categories`)

The role x season grids of the first beta were too easy and too alike. From puzzle 2 (2026-11-19) a puzzle is six
clues from at least four families, in the style of Immaculate Grid. Everything else in this document still holds:
no migration, no database writes, no visitor data, the same routes.

- **Clue types in use:** teammate of a player, played for a (mapped) org, won a stage, reached a stage final,
  rostered at an international LAN, played in both regions, N+ maps, top 25% in a per-10 stat, and the beta's
  role, season and region. What each means, what data it rests on and what it cannot see:
  [CATEGORIES.md](CATEGORIES.md).
- **Not in any puzzle:** awards (written to `scope/grid_awards.json`, none reviewed), "3+ orgs" (too many unmapped
  teams) and hero clues (no hero data).
- **A cell** is the players who fit both clues, each on its own evidence. One exception from the beta: a role
  beside a season or a region means that role in that season or region.
- **Difficulty** is Easy, Medium or Hard by the median and the smallest cell (see the polish section). Monday and
  Tuesday aim for Easy, Wednesday to Friday Medium, the weekend Hard. A role grid can recur every eight days.
- **Every clue has a definition**, shown when its header is tapped, and its own sentence for a guess it cannot
  check ("They were rostered for Team Peps only in series we have no map data for").
- **After the game**, each cell shows how many answers it had.

### The rules a puzzle must pass

`scripts/grid/mixed.py`, one test each in `tests/grid/test_categories.py`. A grid is rejected if:

| Rule | Value |
|---|---|
| a cell is empty (two clues of one family that cannot overlap, or otherwise) | 0 answers |
| a cell has too few answers | under 3 |
| too many thin cells | more than 2 cells with 3 or 4 answers |
| one clue all but implies the other | a cell holds 90% or more of either clue's own answers |
| one player fits too many cells | more than 5 |
| it cannot be filled without reusing a player | fewer than 9 distinct |
| it has too few families | under 4 of the six clues |
| a clue was used recently | in the previous 7 days |
| a teammate clue's player was used recently | in the previous 14 days |
| it is a near-repeat (added in the polish) | 3 or more clues shared with any puzzle of the previous 21 days |
| too many "N+ maps" clues (polish) | more than 1 |
| too many "Teammate of" clues (polish) | more than 2 |
| too many stat clues on one axis (polish) | more than 1 among the rows, or among the columns |

The search judges 40 random grids a day for the record (nearly all fail), then builds grids a clue at a time so
that every cell already has 3+ answers. The run report lists how many candidates failed each rule every day and a
few rejected grids in full: `runs/generate_2026-11-17_35d_seed20261117.txt`.

### New files

| File | What |
|---|---|
| `scripts/grid/clues.py` | the typed clue classes: answers with a reason each, the can't-verify set, label, definition |
| `scripts/grid/mixed.py` | the clue pool, the rules (`Judge`), difficulty, the day-by-day search |
| `scripts/grid/build_facts.py` | derives stage results and awards into `scope/`, read-only on the database |
| `scope/grid_stages.json` | 20 stage results with a source link and cross-checks each |
| `scope/grid_awards.json` | 21 awards, all `reviewed: false` |
| `CATEGORIES.md`, `VERIFY.md`, `proposed_org_mappings.md` | verdicts per clue type; what to check by hand; unapplied org proposals |

### What needs a person before these puzzles publish

1. **[VERIFY.md](VERIFY.md)**: two answers from every cell of puzzles 2 to 8, all 20 stage winners, all 21 awards.
2. **[proposed_org_mappings.md](proposed_org_mappings.md)**: 49 unmapped team ids, each with evidence and a
   confidence. Nothing is applied. Mapping Twisted Minds alone adds a "Played for" clue with 15 players.
3. **`scope/grid_awards.json`**: set `"reviewed": true` on the awards you accept; fill in Proper's `player_id`.

### Puzzle file format

An entry with `"format": 2` is a mixed puzzle. Each clue carries `family`, `label`, `help`, `cannot_verify` and
typed `params` (`{"type": "teammate", "player_id": ...}`). Each cell carries `count`, `answers` (id to name and
`why`) and `unverifiable` (id to `"row"` or `"col"`: which clue lacks the data). An entry without `format` is a
beta puzzle and is read exactly as before; puzzle 1 is one, and `test_an_old_beta_puzzle_still_loads_and_plays_beside_a_mixed_one`
holds that.

## What it is (the first beta, and still true of role grids)

- A 3x3 grid. Rows are always Tank, DPS, Support. Columns are three of: 2024, 2025, 2026, NA, EMEA, "Played all 3
  seasons".
- A player answers a cell with **10 or more maps in that role inside the column**: that season, that region, or
  the whole in-scope career for "Played all 3 seasons" (which also needs a line-up in each of the three seasons).
- Scope is OWCS NA and EMEA main series. Relegation and international events are not counted.
- Nine guesses a puzzle. A player fills one cell only. Score is cells filled out of nine.
- A guess for a player with no role data in the column returns "can't verify": the cell stays open and no guess is
  spent. Any other miss spends one.
- A new puzzle at 00:00 UTC.

## How the pieces fit

| Piece | Where | Notes |
|---|---|---|
| Generator | `scripts/grid/generate_puzzles.py` | Reads the warehouse read-only. Reuses the Phase 0 `conditions.py`, `cell_counter.py` and `data.py` unchanged |
| Puzzles | `scope/grid_puzzles.json` | Every puzzle with its full answer set, written by the generator |
| Player index | `scope/grid_players.json` | Every player ever in a line-up: id, name, other names, last team, seasons. For the guess box |
| Store | `owcsmuse/grid/store.py` | Loads the two files. Standard library only |
| Routes | `owcsmuse/grid/router.py` | `/api/grid/...`, registered by one line in `create_app()` |
| Page | `web/src/grid/` | `GridPage.jsx`, `game.js` (rules and localStorage), `api.js`, `grid.css` |
| Tests | `tests/grid/test_beta.py`, `web/tests/grid.test.jsx` | offline; no database |

**The API makes no database query for Grid, at all.** Autocomplete and explanations come from the two files too.
`test_the_app_serves_grid_without_a_database_and_throttles_guesses` runs the real app factory against a database
URL nothing listens on.

Edits to existing files, all of them: the import and the `include_router` line in `owcsmuse/api.py`; the `/grid`
patterns in `web/src/router.js`; the page, the flagged nav link and one guard on the suggestions fetch in
`web/src/App.jsx`; the flag's documentation in `web/.env.example`.

### Routes

| Route | Returns |
|---|---|
| `GET /api/grid/today` | number, date, `kind`, `difficulty`, each clue's label, family and definition (`help`), guesses, the coverage note. No answers, no ids: a mixed clue's stored key can hold a teammate anchor's id, so the page gets positional keys |
| `GET /api/grid/archive` | every published puzzle, newest first: number, date, difficulty, row and column labels |
| `GET /api/grid/{n}` | a published puzzle, same shape as today's. 404 for a number that is not published yet |
| `GET /api/grid/players?q=` | up to 8 players matching a current or earlier name: `id`, `name`, `detail` ("Team Liquid, 2024-2025"), and `matched` when an earlier name is what matched |
| `POST /api/grid/{n}/guess` | body `{"cell": 0-8, "player_id": "..."}` where cell is row x 3 + column. `result` is `correct`, `wrong` or `cannot_verify`; `uses_guess` says whether it costs one. A correct guess carries `explanation` ("23 Tank maps in 2025 (FACEIT map stats)") |
| `GET /api/grid/{n}/reveal` | up to 5 example answers a cell, and `count`: how many answers the cell had. Beta puzzles list most maps first; mixed ones the players with the most seasons on record |

A wrong guess is a 200. 404 is a puzzle that is not published. 422 is a cell outside 0-8, an id not in the player
index, or a name sent where an id belongs. Guess and reveal sit behind the app's existing per-IP throttle (20
burst, 30 a minute); the other four do not, because typing in the guess box calls `/players` repeatedly.

**Muse links.** A correct guess and each revealed example carry `link`: `/?q=player:<id> record` for a player with
a FACEIT id, `null` otherwise (see the polish section).

## Run it locally

Two terminals. The API needs `DATABASE_URL` only because Muse's own routes do; Grid does not use it.

```bash
pip install -e ".[dev]"
python -m owcsmuse serve                                   # http://127.0.0.1:8000

cd web && npm install
VITE_API_BASE=http://127.0.0.1:8000 npm run dev            # http://localhost:5173/grid
```

`VITE_API_BASE` is needed in development: the dev server's proxy lists Muse's paths (`/ask`, `/query`, ...) and not
`/api`, and `vite.config.js` was outside what this beta was allowed to change. CORS is open, so pointing the page
straight at the API works. The nav link and the landing-page entry show by default; `VITE_GRID_NAV=false` hides them.

`/grid` shows "no puzzle for today yet" until the first puzzle's date (2026-11-18 UTC). To play before then, copy
`scope/grid_puzzles.json` and `scope/grid_players.json` into `<some dir>/scope/`, move the dates back in the copy,
and start the API from `<some dir>`: the files are read relative to the working directory. That is how the smoke
test below was run. Do not edit dates in the real file.

Tests:

```bash
pytest tests/grid -q          # 74 tests, about two seconds
pytest -q                     # the whole offline suite
cd web && npm test && npm run build
```

## Generate more puzzles

```bash
python scripts/grid/build_facts.py                                                      # refresh stage results and awards first
python scripts/grid/generate_puzzles.py --start-date 2027-01-01 --days 14               # mixed clues (the default)
python scripts/grid/generate_puzzles.py --start-date 2027-01-01 --days 14 --dry-run     # report only
python scripts/grid/generate_puzzles.py --start-date 2026-11-25 --replace-future        # redo unpublished ones
python scripts/grid/generate_puzzles.py --start-date 2026-12-19 --days 14 --classic     # the first beta's role x column grids
python scripts/grid/generate_puzzles.py --start-date 2026-12-19 --dry-run --include-unreviewed   # see what awards would add
```

- `build_facts.py` rewrites `scope/grid_stages.json` and `scope/grid_awards.json` from the database and keeps every
  `reviewed` flag and `note` already set. Run it after a new stage finishes.
- `--replace-future` starts the day after tomorrow at the earliest: today's and tomorrow's puzzles are left alone.
- `--include-unreviewed` is refused without `--dry-run`. An unreviewed award is never published.
- `--attempts` (default 15,000) is how many grids are built per day. A run of 30 days takes about a minute.
- If any requested day has no valid grid, nothing is written and the exit code is 3.
- The bullets below about seeds, the report and immutability apply to both modes; the rejection rules listed there
  are the classic mode's. The mixed rules are in the table near the top.

- `--seed` defaults to the start date as a number; the same seed and data give the same puzzles.
- It prints the nine counts of every puzzle and writes the same report, with every rejected candidate and why, to
  `docs/grid/runs/generate_<start>_<days>d_seed<seed>.txt`.
- A candidate is rejected if any cell has under 5 answers, if nine different players cannot fill the grid, or if
  its three columns were used in the previous 7 days.
- **Published puzzles are immutable.** A start date of today or earlier (UTC) is refused, with exit code 2 and
  nothing written. A future date already in the file is left alone and new dates are appended after the last one.
  `--replace-future` regenerates from the start date on and still cannot reach a published date.
- It regenerates `scope/grid_players.json` each run, so new players become guessable.
- Commit both files. They reach production with the next deploy: the image copies `scope/`.

The database is read on one connection that cannot write (`scripts/grid/db.py`): nine SELECTs, rolled back.
Before generating, check that the nightly ingest has run recently; a puzzle is a snapshot of the warehouse at
generation, and each entry records the last series date it saw.

**The supply is 45 puzzles, 2026-11-17 to 2026-12-31.** Nothing generates more automatically. On 2027-01-01 `/grid`
will say there is no puzzle unless more have been generated, committed and deployed. The run outputs of the two
earlier, discarded sets were removed; the smoke-test transcripts in `runs/` are from those sets, so their puzzle
numbers no longer match the file.

## Deploy it

1. Merge to `main`. CI runs; `deploy.yml` deploys the API to Fly. There is no migration, so `release_command` finds
   nothing to apply. Vercel builds the frontend from the same merge.
2. Grid is visible by default: the masthead link and the landing-page line. To ship it hidden instead, set
   `VITE_GRID_NAV=false` in Vercel for Production before the build; `/grid` still works by direct link. The flag is
   read at build time, so changing it needs a redeploy.
3. `/grid/<n>` opens a specific puzzle and `/grid/archive` lists them. `web/vercel.json` already rewrites every path
   to the app.
4. To take Grid away: remove the two `scope/grid_*.json` puzzle and player files and set `VITE_GRID_NAV=false`.
   Every Grid route then answers 404 or an empty list.

Check after deploying: `curl https://owcsmuse-api.fly.dev/api/grid/today` returns today's puzzle with a number that
matches the date (puzzle 1 is 2026-11-17), and the response contains no `answers`.

## Known limitations

- **During a game, the guess limit and the one-cell-per-player rule are enforced in the browser only** (a finished
  board is checked again before it is compared, [RARITY.md](RARITY.md)). The server is stateless:
  it checks one player against one cell and remembers nothing. Clearing site data resets a game. Acceptable while
  there is no leaderboard and nothing to win.
- **The reveal endpoint works at any time.** The page calls it only after a game ends, but anyone can request it
  for today's puzzle and see up to five answers a cell. It never returns a full set.
- **A cell can be enumerated** by guessing every player. The throttle makes that 30 guesses a minute per IP.
- **The answers are in the repository**, in `scope/grid_puzzles.json`, including future puzzles. Anyone who can
  read the repo can read them. If the repository becomes public, move the file out or generate later.
- **Roles are missing for part of the scope.** There is role data for 2024 Stages 1-2, 2025 Stages 1-3 and 2026
  Stages 1-2 only. Per column, the players who return "can't verify": 159 for 2024, 61 for 2025, 66 for 2026, 54
  for NA, 44 for EMEA, 16 for "Played all 3 seasons". Most of the 2024 ones played Stages 3-4.
- **"Can't verify" means no role data at all in the column.** A player with some role data there is judged on it.
  Someone with 8 Tank maps in 2026 Stages 1-2 who also played Tank in Stage 3, where no roles exist, is "wrong",
  not "can't verify".
- **A line-up is not proof of playing** for Liquipedia-only series, which list the roster. This affects only
  "Played all 3 seasons" and who counts as "seen" for can't-verify. Role maps are FACEIT's per-map record.
- **No Muse link for a player without a FACEIT id**, and the links were not tried against the live site.
- **No streak across devices**, and private windows or in-app browsers that block storage play without saving.
- **The end-screen examples show names as they were at generation.** A filled cell and the guess box show the
  name in the current player index.
- **Columns repeat.** Six columns give 20 sets; consecutive days often share two columns.
- **Nothing was verified by hand.** The answer sets are what the warehouse says. The three golden cells proposed in
  CELL_COUNTS.md are still unconfirmed, and they were drawn at a 4-map floor, not this beta's 10.
- **Not checked here:** the Docker image build (Docker was not running; CI's `API image` job builds it), and real
  phones. The page was driven in a desktop browser at 360 and 390 px wide.

### Added with mixed clues

- **Nothing in the mixed puzzles has been verified by a person.** Not the answers, not the 20 stage winners (which
  are in use), not the awards (which are not). See VERIFY.md.
- **Stage winners were cross-checked only against records already stored.** Ten of the twenty have no Liquipedia
  placement table to compare with: fetching one writes to the database, which this work could not do.
- **"Played for" clues are limited to mapped orgs** (21 with 6+ players), and the best-known teams are not among
  them.
- **A stage clue needs a playoff map on record.** Six stages have none, so their winners return "can't verify".
- **"Rostered at" is a roster, not an appearance**, and the clue says so.
- **"N+ maps" is loose about what it cannot see**: it assumes 7 maps for every series with no map stats, so more
  players return "can't verify" than strictly need to.
- **Stats clues are 2025 and 2026 only**, and 2026 has 3 qualifying Tanks.
- **Small cells.** The floor is 3 answers, not the first beta's 5, and 34 of the 315 cells in the 35 puzzles have 3
  or 4. A Hard puzzle is hard.
- **A teammate anchor's id is in the puzzle file** and nowhere in a response. The anchor is named in the clue, so
  this hides nothing; it only keeps ids out of the page.
- **Six puzzles missed their weekday's target difficulty** and carry the label they earned instead.
- **Easy is scarce.** Under the stricter definition only 6 of 35 are Easy; several Mondays and Tuesdays are Medium
  or Hard.
- **Checked in a desktop browser at 360 and 390 px**, not on phones.

## What Phase 2 would add

- **Aggregate guess counts** in a `grid_guess_counts` table (puzzle, cell, player, count). The first schema
  change, and still nothing about a visitor.
- **Rarity scoring** from those counts, once there is enough play for a percentage to mean something.
- **Puzzles in a table with an immutability trigger**, published by a step after the nightly `check`, a week ahead
  (PLAN.md section 2). That removes the answers from the repository and the manual generate-commit-deploy.
- **A server-side guess budget**, if leaderboards ever need one. It requires a per-player token, which changes
  Muse's "nothing about the asker" stance and is a decision of its own.
- **Team clues** ("played for X"), once the unmapped team ids that matter are mapped to orgs (AUDIT.md, issue 8).
- **The Dreamhack Dallas line-up fix**: read Liquipedia's line-up for linked result-only series. It changes Muse's
  own answers, so it needs its own review and golden cases.
- **A role source for the gaps**: a reviewed per-season role from Liquipedia player pages, to shrink "can't
  verify".
- **A real player page** in Muse to link to, in place of a record question; and links for Liquipedia-only players.
- **`/api` in the dev proxy**, one line in `vite.config.js`.

## Smoke test of the mixed puzzles, 2026-11-17

Same method as below: the real API code and the real generated data, in a scratch copy with every date moved back
ten days so that puzzles 1 to 10 were published. Transcript: [runs/smoke_mixed_2026-11-17.txt](runs/smoke_mixed_2026-11-17.txt).

| Puzzle | Correct | Wrong | Can't verify |
|---|---|---|---|
| 6, Easy, 390 px | cookie084, Team Peps x 2025: "26 maps for Team Peps, 2025. 50 maps in 2025" | Neutral, one guess spent | KroxZ: "They were rostered for Team Peps only in series we have no map data for." No guess spent |
| 2, Medium, 360 px | Admiral, 2025 Champions Clash x NA stage finalist | Neutral | cal: "They were on a stage finalist's playoff roster, but we have no map data for those playoffs" |
| 4, Hard, 390 px | Chase, fewest deaths 2025 x teammate of kevster: "4.3 deaths/10 as Tank in 2025, #3 of 28. 21 maps together, most on The Ultimates in 2025 EMEA Stage 1" | Neutral | WMaimone: "They were rostered with kevster only in series we have no map data for" |
| 1, the beta puzzle | amdp, Tank x EMEA: "11 Tank maps in EMEA (FACEIT map stats)" | Neutral | Scraine |

Also checked in the page: no horizontal scroll and no clipped header at either width; tapping a header opens its
definition; the difficulty badge; after "End game", every cell shows its count ("8 possible") and the list shows
"8 possible answers" with up to five names; the share text is unchanged in shape and holds no names; the archive
lists difficulty; puzzle 1 has no badge and plays as before.

## Smoke test of the first beta, 2026-11-17

Run against the real API code and the real generated data, with the puzzle dates moved back two days in a scratch
copy so that puzzle 2 (EMEA / Played all 3 seasons / 2025) was "today". Transcript:
[runs/smoke_2026-11-17.txt](runs/smoke_2026-11-17.txt).

| Step | Result |
|---|---|
| `GET /today` | puzzle 2, no answer data |
| Tank x EMEA, TVNT | `correct`: "107 Tank maps in EMEA (FACEIT map stats)" |
| Tank x EMEA, sugarfree | `wrong`, one guess spent |
| Tank x 2025, MER1T | `cannot_verify`, no guess spent |
| Support x 2025, searched as "zss" | found ZZZ by an earlier name; `correct`, 80 Support maps |
| cell 9 | 422 |
| puzzle 3 (tomorrow's) | 404 |
| `GET /reveal` | 5 examples in every cell |
| In the browser at 390 px | played the same guesses through the page; progress survived a reload; end screen showed 2/9, the examples and the share text; archive listed both puzzles with the score |
| Share text | `OWCS Grid #2  2/9`, three rows of squares, the `/grid/2` link, no names |
| Before any puzzle's date (the real file) | `/today` 404 "no puzzle is published for 2026-11-17", archive empty |
