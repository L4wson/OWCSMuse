# LAN and online match pages

FACEIT has no room for a LAN series and Liquipedia records no player stats, so until this source a question like "who had
the most eliminations at the 2025 World Finals" was refused. A set of LAN match pages carries six stats per player per map.
`lan fetch` reads them from the address in `OWCS_LAN_SITE_URL`.

## What is there

Read on 2026-12-29 and 30. `scope/lan_events.json` lists the approved tournaments, and nothing else is fetched.

| event | pages | matches | maps | bans | player stat rows |
|---|---|---|---|---|---|
| OWCS 2025 World Finals | complete | 22 | 72 | 144 | 720 |
| OWCS 2025 Midseason Championship | 5 of 28 matches filled in (Group A); 23 are blank placeholders | 5 | 18 | 36 | 0 |
| OWCS 2026 Champions Clash | complete | 14 | 48 | 96 | 480 |
| OWCS 2026 Midseason Championship | complete | 28 | 78 | 156 | 780 |
| OWCS 2026 World Finals | complete | 22 | 74 | 148 | 740 |
| OWCS 2025 Champions Clash, EWC 2024, OWCS 2024 World Finals | none | - | - | - | - |
| OWCS 2026 NA Stage 3 (online; read 2026-12-31) | complete | 21 | 75 | 150 | 750 |
| OWCS 2026 EMEA Stage 3 (online; read 2026-12-31) | complete | 21 | 87 | 174 | 870 |

The pages start at the 2025 Midseason Championship. The 2026 World Finals page also lists a showmatch (Downtown Detectives v
Uptown Sleuths), which is no part of the event: `left_out` in `scope/lan_events.json` keeps it out. Two 2026 stat rows have
no damage mitigated (MAKA, Champions Clash, Weibo Gaming v Virtus.pro, map 2; skewed, Midseason, Crazy Raccoon v T1, map 1): missing, never zero.

A stat row is one player on one map: role, eliminations, assists, deaths, damage dealt, healing done, damage mitigated.
K/D is worked out from two of them. Nothing else exists (no Final Blows, no hero played, no time played), so a question
about another stat at a LAN is refused by name, and a wider ranking of one says the LAN part is not in it.

## Collecting

```bash
python -m owcsmuse lan fetch                 # robots.txt, then each page not cached, one request every 3-5 seconds
python -m owcsmuse lan load                  # the cached pages -> lan_* tables, and the reviewed links; sends nothing
python -m owcsmuse lan links propose         # every team and player with evidence -> scope/lan_links_report.md
python -m owcsmuse lan links accept          # after review: decide every strong proposal
python -m owcsmuse lan links decide --player 364 --name SUNZO --page <Liquipedia page> --note "why"
python -m owcsmuse lan links load            # scope/lan_links.json -> the link tables; the file is the whole truth
python -m owcsmuse refresh
python -m owcsmuse lan crosscheck            # every value on which the pages and Liquipedia differ; reads only
```

`fetch` reads robots.txt first (a 404 there is "no rules"; any other failure stops the run), names the project in its
User-Agent, never retries, and writes each page to `data/lan/` (gitignored). A cached page is not asked for again
without `--refresh`. The pages are a Next.js app whose data is in an embedded payload; `owcsmuse/lan/parser.py` reads
that, and a page that no longer looks like one is an error that stops the load, never a thinner result.

## Storage (migration 060)

`lan_events`, `lan_teams`, `lan_players`, `lan_matches`, `lan_maps`, `lan_bans` and `lan_player_maps` hold what the
pages say, under the pages' own ids. Events and matches carry `event_type = 'lan'` and `source = 'lan'`, and no address. `lan_team_links` and `lan_player_links` hold the reviewed identities.

## Identity

A team is linked to the Liquipedia team name it plays under, a player to their Liquipedia page, so both reach whatever
`scope/liquipedia_team_map.json` and `scope/player_identity_decisions.json` decided: the pages never open a second opinion
on who somebody is. A proposal is `strong` when the same name stands on the same side of the same series on Liquipedia, in
every match they played that has a Liquipedia record in this warehouse, on a page already decided. A match without one
neither helps nor hurts. A player with no such match at all is offered the decided page of the same name, if there is just
one and nobody else has it, but only for review: a name alone is no proof. So **load an event's Liquipedia
records before reviewing its links**: most of those should turn strong by themselves. Anything less than strong waits for a
person. **An unlinked player's stats are stored and shown nowhere.**

## In answers (migration 061)

For a series only Liquipedia has, `fact_lan_player_maps` joins the page's stats to Liquipedia's record of the series:
result, map, mode, date and teams stay Liquipedia's, and the six stats and the role are the page's. A row exists only where
the match, the player and the map's name agree. `fact_player_maps` gains those rows with `stats_source = 'lan'` (FACEIT's say
`'faceit'`), so leaderboards, K/D, per-map averages and player pages read them like any other. Season-wide 2025 rankings
therefore include the World Finals maps of linked players. For a map whose five players a side are all linked, a player's map
record counts who actually played, not the declared line-up.

`check` tests all of it: `lan_player_stats` (five lines a side, a linked player is on Liquipedia's line-up, the maps are
the same), `fact_view_reconciliation` (counts from the sources) and `decisions_loaded` (the links file).

## Against Liquipedia

For the 2025 World Finals all 22 series scores and all 72 maps and map winners agree. Bans differed on four maps:

| match | map | LAN page | Liquipedia |
|---|---|---|---|
| Team CC 1-2 T1 | 3, New Junk City | Venture / Ramattra | Ramattra / Venture |
| Crazy Raccoon 3-0 Spacestation Gaming | 3, Route 66 | Echo / Lúcio | Lúcio / Echo |
| T1 0-3 Crazy Raccoon | 2, King's Row | Venture / Zarya | Zarya / Venture |
| Team Liquid 1-3 Team Falcons | 4, New Queen Street | D.Va / Kiriko | Zarya / Kiriko |

Three are the same two heroes with the teams swapped; one is a different hero, and there the
LAN page is right (owner, 2026-12-30): `scope/liquipedia_corrections.json` gives Team Liquid the D.Va ban. Start times differ on 21 matches, by up to an
hour. Everywhere else Liquipedia's bans stand (owner, 2026-12-30): answers use them, and the pages' bans
are stored and answer nothing.

For the other four events (69 matches, compared 2026-12-30) every series score and map winner agrees too. What differs:

- **One map, corrected.** 2026 Midseason, Weibo Gaming 3-1 Spacestation Gaming, map 4: Liquipedia says Suravasa. It was New
  Junk City (owner, 2026-12-30), so `scope/liquipedia_corrections.json` says so and `liquipedia reconcile` applies it while
  Liquipedia still has the other. The event's own recap agrees.
- **Two map scores.** 2026 World Finals: Crazy Raccoon v VARREL, map 2, 3-0 against Liquipedia's 3-1
  (3-1 is right: owner, 2026-12-30); Team Liquid v VARREL,
  map 1, 0-2 against 1-2 (1-2 is right: owner, 2026-12-30).
- **Bans on 20 maps,** 19 of them the same two heroes with the teams swapped (17 at the 2026 Champions Clash). The other is
  Dallas Fuel v TSM, map 1, at the 2026 World Finals: Doctrine against Bastion.

Liquipedia calls one team All Gamers at some events and All Gamers Global at others: a match is paired under any name decided
to be the same org. The pages can also hold two records of one person (Checkmate, 87 and 181): both link to one page, and `links
load` refuses two that ever played in the same match.

## 2026 Stage 3 NA and EMEA (migration 062)

FACEIT ran no 2026 Stage 3 room to a result after its first weekend, so both regions' Stage 3 is Liquipedia-only:
results and maps, no player stats ([liquipedia.md](liquipedia.md#2026-stage-3-faceit-rooms-with-no-result-2026-10-23)).
The same match pages hold both stages, regular season and playoffs, with the same six stats, so they load the same way.
Two things differ from a LAN, and `scope/lan_events.json` says both:

- **`event_type: "online"`.** `lan_events` and `lan_matches` carry it (062 lets them say `lan` or `online`).
- **`phases`.** One page holds two championships: the regular season is the FACEIT competition
  `scope/liquipedia_map.json` pairs with Liquipedia's `/Regular_Season` page (S10 NA and EMEA OWCS Central - Regular
  Season), the playoffs are the `lp:` stage event. Each match is filed under its phase's championship
  (`lan_matches.championship_id`, NULL where it is the event's own), and is paired with Liquipedia's record under that
  championship. A phase the file does not name stops the load before anything is written.

A championship whose player stats all come from these pages (`page_stats_only` in the question validator) is treated like
a Liquipedia-only one: it answers the six stats and K/D, and a question about any other stat says that part is missing.

Against Liquipedia (its stage pages, read 2026-12-31): all 42 series scores agree, and every map but one. 2026 EMEA Stage 3
week 3, 1234 0-3 Team Peps, map 1: the page says Busan, Liquipedia Ilios. The page's stat rows name a Disguised player
(Ryan) whom Liquipedia's Stage 3 roster does not list, and an NTMR player (Virtual) whose Liquipedia page is not decided
yet; neither is linked, so their stats are stored and in no answer.

Load it with the **Load match-page stats** workflow (Actions, on `main`): it fetches the pages from `OWCS_LAN_SITE_URL`
(an Actions secret), runs `lan load` for the events named, `refresh`, `lan crosscheck`, `lan links propose` and `check`,
and keeps their output as the run's artifact. The raw pages never leave the runner.
