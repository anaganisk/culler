"""The `unplug` helper: a drive pulled out, simulated by moving its folder (G3)."""

from __future__ import annotations

import errno
import os
import time
from pathlib import Path

import pytest

from tests.fixtures import assert_in_temp
from tests.fixtures.drive import unplug


def _drive(tmp_path: Path) -> tuple[Path, Path]:
    root, away = tmp_path / "Photos drive", tmp_path / "unplugged"
    assert_in_temp(root)
    root.mkdir()
    (root / "a b.jpg").write_bytes(b"x")
    return root, away


def _locked(times: int | None, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Path.rename refuses `times` times (None: always), like Windows with a file open."""
    real = Path.rename
    tries: list[Path] = []

    def fake(self: Path, target: str | os.PathLike[str]) -> Path:
        tries.append(self)
        if times is None or len(tries) <= times:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return real(self, target)

    monkeypatch.setattr(Path, "rename", fake)
    return tries


def test_unplug_moves_the_folder(tmp_path: Path) -> None:
    root, away = _drive(tmp_path)
    unplug(root, away)
    assert not root.exists() and (away / "a b.jpg").read_bytes() == b"x"


def test_unplug_waits_for_a_file_to_close(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, away = _drive(tmp_path)
    tries = _locked(2, monkeypatch)
    unplug(root, away, retry=True)
    assert len(tries) == 3
    assert not root.exists() and (away / "a b.jpg").read_bytes() == b"x"


def test_unplug_gives_up_loudly_after_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, away = _drive(tmp_path)
    tries = _locked(None, monkeypatch)
    start = time.monotonic()
    with pytest.raises(PermissionError):
        unplug(root, away, retry=True, deadline=0.1)
    assert time.monotonic() - start >= 0.1 and len(tries) > 1
    assert root.is_dir() and not away.exists()


def test_unplug_only_retries_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, away = _drive(tmp_path)
    tries = _locked(1, monkeypatch)
    if os.name == "nt":
        unplug(root, away)
        assert len(tries) == 2
    else:
        with pytest.raises(PermissionError):
            unplug(root, away)
        assert len(tries) == 1
