# Grid rarity and comparison

Added 2026-12-29 on branch `grid-notability`. Grid scoring, puzzle generation and the puzzles are unchanged.

## Player rarity

How little known a player is, from data already stored. How often others pick a player never counts.

| part | points | full marks at |
|---|---|---|
| team | 30 | 10 series for a partner team or big org; other main-series teams are worth half, open and academy teams nothing |
| results | 30 | 30 result points |
| playing time | 20 | 120 series and 450 maps, half each |
| career | 20 | 18 stages and international events, 3 seasons, half each |

- Result points per event: LAN title 5, LAN top 4 2.5, other LAN 1.5, stage title 2, runner-up 1.25, other playoffs 0.5.
- Results, series, maps and stages are on a square root (`sqrt(have / full marks)`); team series and seasons are straight.
- **Tiers** divide the correct-answer spots in `scope/grid_puzzles.json`, best known players first: Common 20%, Uncommon
  25%, Rare 25%, Epic 20%, Legendary 10% (owner, 2026-12-29). A player holds one spot for every cell they fit, so the
  tiers are even across what can be answered, not across players: well-known players fit far more cells, so few players
  are Common and most are Legendary. Players who fit no cell get a tier from the same cutoffs; ties are never split.
  On 2026-12-29, over 4,709 spots: Common from 92.3, Uncommon 85.1, Rare 77.2, Epic 60.7.
- **Only players with a series in NA or EMEA are rated** (owner, 2026-12-29); most Korean and Chinese players are known only
  from international events and have no tier yet. Every answer in the 45 published puzzles is rated.

To change it, edit `scope/grid_rarity_config.json` (weights, team lists, tier percentiles), then:

```bash
python scripts/grid/build_rarity.py --dry-run   # the top and bottom 15 and the tier counts
python scripts/grid/build_rarity.py             # writes scope/grid_rarity.json; commit both files and deploy
```

It reads the database read-only. **Nothing runs it automatically:** run it with `build_facts.py` when new series should
count, and **after adding puzzles**: they change the answer spots, so the cutoffs can move. A test fails until it is run.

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

- Where a competition has no map stats, a player gets every map of each series they were listed for: an upper bound.
- The 2026 Champions Clash has no stored prize pool: only first and second come from its final, so its third and fourth
  count as an appearance.
- A browser with cleared storage can play again and count twice.
- A result keeps the board rarity it had when it was stored; new weights do not rescore old rows.
