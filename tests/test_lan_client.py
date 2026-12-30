"""The LAN page client's manners: robots.txt first, 3-5 s between requests, each page fetched once, no retries."""

from __future__ import annotations

import httpx
import pytest

from owcsmuse.lan.client import MAX_INTERVAL, MIN_INTERVAL, LanClient, LanError

A, B = "/matches/one-vs-two", "/tournaments/an-event"


class Site:
    """A stand-in for the site and for the clock: sleeping is what moves time."""

    def __init__(self, robots: httpx.Response | None = None, status: int = 200) -> None:
        self.robots, self.status = robots or httpx.Response(404), status
        self.now, self.slept, self.asked = 0.0, [], []

    def client(self, tmp_path, **kw) -> LanClient:
        return LanClient(tmp_path, site="https://site.test/", transport=httpx.MockTransport(self.handle), sleep=self.sleep, clock=lambda: self.now, **kw)

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        return self.robots if request.url.path == "/robots.txt" else httpx.Response(self.status, text=f"page {request.url.path}")

    @property
    def paths(self) -> list[str]:
        return [r.url.path for r in self.asked]


def test_robots_first_then_paced_and_named(tmp_path):
    site = Site()
    with site.client(tmp_path) as c:
        assert c.page(A) == f"page {A}"
        c.page(B)
    assert site.paths == ["/robots.txt", A, B]
    assert len(site.slept) == 2 and all(MIN_INTERVAL <= s <= MAX_INTERVAL for s in site.slept)
    assert (MIN_INTERVAL, MAX_INTERVAL) == (3.0, 5.0)
    assert all("OWCSMuse" in r.headers["user-agent"] and "github.com/L4wson/OWCSMuse" in r.headers["user-agent"] for r in site.asked)


def test_a_cached_page_is_never_asked_for_again(tmp_path):
    first, second = Site(), Site()
    with first.client(tmp_path) as c:
        c.page(A)
    with second.client(tmp_path) as c:
        assert c.page(A) == f"page {A}"
    assert second.asked == []


def test_offline_sends_nothing(tmp_path):
    site = Site()
    with site.client(tmp_path, offline=True) as c, pytest.raises(LanError, match="not in the cache"):
        c.page(A)
    assert site.asked == []


def test_a_disallowed_path_is_not_requested(tmp_path):
    site = Site(httpx.Response(200, text="User-agent: *\nDisallow: /matches/\n"))
    with site.client(tmp_path) as c:
        with pytest.raises(LanError, match="robots.txt disallows"):
            c.page(A)
        c.page(B)
    assert site.paths == ["/robots.txt", B]


def test_unreadable_rules_stop_the_run(tmp_path):
    site = Site(httpx.Response(503))
    with site.client(tmp_path) as c, pytest.raises(LanError, match="rules are unknown"):
        c.page(A)
    assert site.paths == ["/robots.txt"]


@pytest.mark.parametrize("status", [403, 404, 429, 500])
def test_a_refusal_stops_without_a_retry_and_caches_nothing(tmp_path, status):
    site = Site(status=status)
    with site.client(tmp_path) as c, pytest.raises(LanError, match=str(status)):
        c.page(A)
    assert site.paths == ["/robots.txt", A] and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("path", ["/admin", "/matches/../../etc", "/api/matches", "https://elsewhere.test/matches/a"])
def test_only_match_and_tournament_pages(tmp_path, path):
    site = Site()
    with site.client(tmp_path) as c, pytest.raises(LanError, match="not a LAN match"):
        c.page(path)
    assert site.asked == []


def test_with_no_site_configured_nothing_is_asked_for(tmp_path):
    site = Site()
    with LanClient(tmp_path, transport=httpx.MockTransport(site.handle)) as c, pytest.raises(LanError, match="OWCS_LAN_SITE_URL"):
        c.page(A)
    assert site.asked == []
