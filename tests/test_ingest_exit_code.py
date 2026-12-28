"""What `detail` and `backfill` tell the shell: a match that could not be fetched must not end in exit 0."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from owcsmuse import cli
from owcsmuse.collector import DetailRunStats, ListRunStats


@pytest.mark.parametrize("command", ["detail", "backfill"])
@pytest.mark.parametrize("failed, code", [(0, 0), (1, cli.MATCHES_FAILED)])
def test_a_run_that_left_matches_failed_does_not_exit_zero(monkeypatch, capsys, command, failed, code):
    """Audit finding 1: a 403 on a match marked it failed and the nightly stayed green."""
    class FakeCollector:
        def __init__(self, *_a):
            pass

        def run_list(self, *_a):
            return ListRunStats()

        def run_detail(self, *_a):
            return DetailRunStats(selected=2, complete=2 - failed, failed=failed)

    monkeypatch.setattr(cli, "connect", lambda *_a, **_k: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(cli, "_client", lambda *_a: nullcontext())
    monkeypatch.setattr(cli, "Collector", FakeCollector)
    args = cli.build_parser().parse_args([command])
    assert args.func(args, SimpleNamespace(database_url="x", db_schema="public")) == code
    assert f'"failed": {failed}' in capsys.readouterr().out
