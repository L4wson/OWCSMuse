# Grid rarity and comparison

Added 2026-12-29 on branch `grid-notability`. Grid scoring, puzzle generation and the puzzles are unchanged.

## Player rarity

How little known a player is, from stored results and old Liquipedia rosters. How often others pick a player never counts.

| part | points | full marks at |
|---|---|---|
| team | 26.25 | 10 series for a partner team or big org; other main-series teams are worth half, open and academy teams nothing |
| results | 26.25 | 30 result points |
| playing time | 16.25 | 120 series and 450 maps, half each |
| career | 16.25 | 18 stages and international events, 3 seasons, half each |
| experience | 15 | 8 points: four Overwatch League years, or eight Contenders years |

- Result points per event: LAN title 5, LAN top 4 2.5, other LAN 1.5, stage title 2, runner-up 1.25, other playoffs 0.5.
- Results, series, maps, stages and experience are on a square root (`sqrt(have / full marks)`); team series and seasons are straight.
- **Experience** is years on a roster before OWCS: 2 points for an Overwatch League year, 1 for a Contenders year, and a
  year in both counts once, as League. Qualifiers, showmatches and coaching do not count.
- **Tiers** divide the players who are a correct answer in `scope/grid_puzzles.json`, best known first: Common 20%,
  Uncommon 25%, Rare 25%, Epic 20%, Legendary 10% (owner, 2026-12-29). Half of a player's weight is one per player and
  half is one per cell they fit (`tier_spot_weight`, 0.5). By player alone, two thirds of correct answers were Common; by
  cell alone, only 9 players were. Players who fit no cell get a tier from the same cutoffs; ties are never split.
  With puzzles #1 to #76: Common from 86.3, Uncommon 75.3, Rare 52.4, Epic 32.0.
- **Overrides** (`tier_overrides`) set a tier by hand after scoring: Kellan Uncommon, xomba Epic. The score, the points and
  the cutoffs do not change; `scored_tier` in `scope/grid_rarity.json` keeps the tier the score gave.
- **Only players with a series in NA or EMEA are rated** (owner, 2026-12-29); most Korean and Chinese players are known only
  from international events and have no tier yet. Every answer in puzzles #1 to #76 is rated.

To change it, edit `scope/grid_rarity_config.json` (weights, team lists, tier percentiles, blend, overrides), then:

```bash
python scripts/grid/build_rarity.py --dry-run   # the top and bottom 15 and the tier counts
python scripts/grid/build_rarity.py             # writes scope/grid_rarity.json; commit both files and deploy
```

It reads the database read-only. **Nothing runs it automatically:** run it with `build_facts.py` when new series should
count, and **after adding puzzles**: they change the answer spots, so the cutoffs can move. A test fails until it is run.

Experience comes from `scope/grid_experience.json`, which `scripts/grid/build_experience.py` writes from Liquipedia's
rosters (CC-BY-SA 3.0; 7 requests, 2026-12-29). Both competitions are over, so it needs no refresh.

## Board rarity

The sum, over the filled cells, of 100 less the player's score. Rare answers and full boards both raise it; the most is
under 900. The service works it out from the answers; the browser's own numbers are never used.

## Comparison

`POST /api/grid/{number}/result` checks a finished board, stores it in `grid_results` (migration 054) and returns the
percentage of the puzzle's other results with a strictly lower board rarity, and with a strictly lower score.

- A row holds the puzzle, score, board rarity, guesses used, the day, and a random id made for that one game. No names
  picked, IP address, account or cookie. The id stops a reload counting twice; it cannot link two games.
- A game ended without a guess is not stored. New rows stop at 5,000 a day.
- Without the database, or before the migration, the end screen shows the board rarity and no comparison.

## Known limits

- Experience needs a reviewed Liquipedia page: a player without one, or listed there under another page, gets none. Names
  are never matched by likeness.
- Where a competition has no map stats, a player gets every map of each series they were listed for: an upper bound.
- The 2026 Champions Clash has no stored prize pool: only first and second come from its final, so its third and fourth
  count as an appearance.
- A browser with cleared storage can play again and count twice.
- A result keeps the board rarity it had when it was stored; new weights do not rescore old rows.
