"""LAN match pages: player stats for the events FACEIT has no room for.

    client.py      plain HTTP, robots.txt first, 3-5 s between requests, every page cached on disk and fetched once
    parser.py      the match data out of a page's embedded payload: matches, maps, bans, per-map player stats
    store.py       parsed pages -> lan_* tables, every row marked source = 'lan' and event_type = 'lan'
    links.py       a page's player / team -> an identity Muse already has: proposed with evidence, decided by a person
    crosscheck.py  the same series on Liquipedia and on the pages: every value on which they differ

The site is configured (OWCS_LAN_SITE_URL), never named: not in code, data, tests or commits. See docs/lan-stats.md.
"""

SOURCE = "lan"
EVENT_TYPE = "lan"

# FACEIT's key for each stat a LAN page records on a map: all it has. K/D Ratio is not a seventh stat but the quotient of
# two of them, as it is on FACEIT.
STAT_KEYS = {"eliminations": "Eliminations", "assists": "Assists", "deaths": "Deaths", "damage_dealt": "Damage Dealt",
             "healing_done": "Healing Done", "damage_mitigated": "Damage Mitigated"}
RATIO_KEY = "K/D Ratio"
