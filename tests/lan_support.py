"""Saved LAN pages (tests/fixtures/lan), gzipped: the embedded data the parser reads, and nothing else of the page."""

from __future__ import annotations

import gzip
from pathlib import Path

from owcsmuse.lan import parser

PAGES = Path(__file__).parent / "fixtures" / "lan"
WF, MIDSEASON = "owcs-2025-world-finals", "midseason-championship-owcs-2025"
CLASH26 = "champions-clash-owcs-2026"
FINAL = f"{WF}-finals-alq-vs-tm-2"                    # Al Qadsiah 1-4 Twisted Minds, the grand final
LIQUID_FALCONS = f"{WF}-finals-tl-vs-flc"             # a map 4 ban differs from Liquipedia's
WEIBO_VP = f"{MIDSEASON}-groups-day-2-wei-vs-vp"      # maps numbered 1, 2, 3, 3, 4; no player stats
WEIBO_TM = f"{CLASH26}-playoffs-wei-vs-tm"            # a drawn map 2: five maps in a 1-3
WEIBO_VP26 = f"{CLASH26}-playoffs-wei-vs-vp"          # MAKA has no mitigation on map 2
STAGE3_NA = "na-stage-3-owcs-2026"                    # an online stage: regular season and playoffs on one page
NA_WEEK3 = f"{STAGE3_NA}-regular-season-week-3-tl-vs-ntmr"   # Team Liquid 3-0 NTMR
NA_FINAL = f"{STAGE3_NA}-playoffs-dal-vs-tl"                 # Dallas Fuel 4-0 Team Liquid, the grand final


def html(name: str) -> str:
    return gzip.decompress((PAGES / f"{name}.html.gz").read_bytes()).decode("utf-8")


def event(slug: str = WF) -> parser.Event:
    return parser.parse_event(html(f"tournaments__{slug}"))


def match(slug: str = FINAL, of: str = WF) -> parser.Match:
    return parser.parse_match(html(f"matches__{slug}"), slug, event(of))
