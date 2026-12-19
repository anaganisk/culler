"""The benchmark limit scales by CULLER_BENCH_SLACK (CI runners are slower); a bad value fails."""

from __future__ import annotations

import importlib

import pytest

from tests import bench


def _reload(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("CULLER_BENCH_SLACK", raising=False)
    else:
        monkeypatch.setenv("CULLER_BENCH_SLACK", value)
    importlib.reload(bench)


def test_the_limit_is_unchanged_without_slack(monkeypatch: pytest.MonkeyPatch) -> None:
    _reload(monkeypatch, None)
    assert bench.limit(2.0) == 2.0


def test_the_limit_grows_with_slack(monkeypatch: pytest.MonkeyPatch) -> None:
    _reload(monkeypatch, "3")
    assert bench.limit(2.0) == 6.0


@pytest.mark.parametrize("bad", ["abc", "0", "-1", "nan", "inf"])
def test_a_bad_slack_fails_loudly(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    with pytest.raises(ValueError, match="CULLER_BENCH_SLACK"):
        _reload(monkeypatch, bad)


def test_the_module_is_left_as_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    _reload(monkeypatch, None)
    assert bench.SLACK == 1.0
