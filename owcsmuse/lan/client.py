"""Fetch LAN pages: robots.txt first, one request every 3 to 5 seconds, each page once.

A page is written to the cache as it arrived and read from there ever after; only `refresh=True` asks the site again.
Every request waits a random 3 to 5 seconds after the last one. robots.txt is read before the first page of a run (it is
the one file never served from the cache) and a path it disallows is never requested. A 404 there means no rules; any
other failure to read it stops the run, because "could not read the rules" is not "there are none". A 429 or 403 on a
page stops the run too: nothing here retries.
"""

from __future__ import annotations

import logging
import random
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.robotparser import RobotFileParser

import httpx

from ..log import get_logger, log_event

log = get_logger("owcsmuse.lan")

USER_AGENT = "OWCSMuse/0.1 (https://github.com/L4wson/OWCSMuse; Overwatch stats warehouse)"
ROBOTS_NAME = "OWCSMuse"
DEFAULT_CACHE = Path("data") / "lan"          # data/ is gitignored: raw pages are never committed
MIN_INTERVAL, MAX_INTERVAL = 3.0, 5.0
_PATH = re.compile(r"/(?:matches|tournaments)/[a-z0-9]+(?:-[a-z0-9]+)*\Z")


class LanError(RuntimeError):
    """A page could not be fetched, or may not be."""


class LanClient:
    def __init__(self, cache_dir: str | Path = DEFAULT_CACHE, *, site: Optional[str] = None, offline: bool = False,
                 transport: Optional[httpx.BaseTransport] = None, sleep: Callable[[float], Any] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, timeout: float = 30.0) -> None:
        self.cache_dir = Path(cache_dir)
        self.offline = offline
        self.site = (site or "").rstrip("/")
        self.requests = 0
        self._sleep, self._clock = sleep, clock
        self._last: Optional[float] = None
        self._robots: Optional[RobotFileParser] = None
        self._http = httpx.Client(base_url=self.site, transport=transport, timeout=timeout, follow_redirects=False,
                                  headers={"User-Agent": USER_AGENT})

    def __enter__(self) -> "LanClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self._http.close()

    def cache_path(self, path: str) -> Path:
        if not _PATH.match(path):                # it becomes a file name, and nothing else on the site is collected
            raise LanError(f"not a LAN match or tournament path: {path!r}")
        return self.cache_dir / (path.strip("/").replace("/", "__") + ".html")

    def page(self, path: str, refresh: bool = False) -> str:
        """The page's HTML: the cached copy when there is one, else one request, cached."""
        file = self.cache_path(path)
        if file.exists() and not refresh:
            return file.read_text(encoding="utf-8")
        if self.offline:
            raise LanError(f"{path} is not in the cache ({file}), and this run sends no requests")
        if not self.site:
            raise LanError("no site to fetch from: set OWCS_LAN_SITE_URL (it is kept out of the repository)")
        if not self._rules().can_fetch(ROBOTS_NAME, self.site + path):
            raise LanError(f"robots.txt disallows {path}")
        r = self._get(path)
        if r.status_code != 200:
            raise LanError(f"{path} answered HTTP {r.status_code}; stopping")
        file.parent.mkdir(parents=True, exist_ok=True)
        part = file.with_suffix(".part")          # an interrupted write never leaves half a page to be read as whole
        part.write_text(r.text, encoding="utf-8")
        part.replace(file)
        return r.text

    def _rules(self) -> RobotFileParser:
        if self._robots is None:
            r = self._get("/robots.txt")
            rules = RobotFileParser()
            if r.status_code == 200:
                rules.parse(r.text.splitlines())
            elif r.status_code == 404:
                rules.parse([])                   # no robots.txt: no restrictions
            else:
                raise LanError(f"robots.txt answered HTTP {r.status_code}: its rules are unknown, so nothing is fetched")
            self._robots = rules
        return self._robots

    def _get(self, path: str) -> httpx.Response:
        if self._last is not None:
            wait = random.uniform(MIN_INTERVAL, MAX_INTERVAL) - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
        try:
            r = self._http.get(path)
        except httpx.HTTPError as exc:
            raise LanError(f"{path}: {exc}") from exc
        finally:
            self._last = self._clock()
            self.requests += 1
        log_event(log, logging.INFO, "lan_request", path=path, status=r.status_code)
        return r
