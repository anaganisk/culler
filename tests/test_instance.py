"""One Culler per data folder, enforced by an OS file lock."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from culler import instance
from culler.catalog.db import Catalog
from culler.cli import main
from culler.instance import AlreadyRunning

MESSAGE = "Culler is already running. Use the window that's open, or quit it first."
REPO = Path(__file__).resolve().parent.parent

TRY = (
    "import sys\n"
    "from pathlib import Path\n"
    "from culler.instance import AlreadyRunning, acquire\n"
    "try:\n"
    "    acquire(Path(sys.argv[1]))\n"
    "except AlreadyRunning as e:\n"
    "    print(e)\n"
    "    raise SystemExit(3)\n"
    "print('ok')\n"
)
HOLD = (
    "import sys, time\n"
    "from pathlib import Path\n"
    "from culler.instance import acquire\n"
    "acquire(Path(sys.argv[1]))\n"
    "print('ready', flush=True)\n"
    "time.sleep(120)\n"
)


def _run(script: str, folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", script, str(folder)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _hold(folder: Path, env: dict[str, str] | None = None) -> subprocess.Popen[str]:
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(folder)],
        cwd=REPO,
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "ready"
    return proc


def _stop(proc: subprocess.Popen[str]) -> None:
    proc.kill()
    proc.wait(timeout=30)
    if proc.stdout:
        proc.stdout.close()


def test_second_process_is_refused(tmp_path: Path) -> None:
    with instance.held(tmp_path):
        result = _run(TRY, tmp_path)
    assert result.returncode == 3
    assert result.stdout.strip() == MESSAGE
    assert _run(TRY, tmp_path).returncode == 0  # free again once released


def test_lock_is_freed_when_the_holder_dies(tmp_path: Path) -> None:
    proc = _hold(tmp_path)
    try:
        assert _run(TRY, tmp_path).returncode == 3
    finally:
        _stop(proc)
    with instance.held(tmp_path):
        assert instance.is_held(tmp_path)


def test_reentrant_in_one_process(tmp_path: Path) -> None:
    instance.acquire(tmp_path)
    instance.acquire(tmp_path)
    instance.release(tmp_path)
    assert instance.is_held(tmp_path)
    assert _run(TRY, tmp_path).returncode == 3
    instance.release(tmp_path)
    assert not instance.is_held(tmp_path)
    assert _run(TRY, tmp_path).returncode == 0


def test_two_catalogs_same_folder_one_process(tmp_path: Path) -> None:
    path = tmp_path / "catalog.sqlite"
    a = Catalog(path)
    b = Catalog(path)
    a.close()
    assert _run(TRY, tmp_path).returncode == 3
    b.close()
    assert _run(TRY, tmp_path).returncode == 0


def test_catalog_refused_when_another_process_holds_it(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    proc = _hold(folder)
    try:
        with pytest.raises(AlreadyRunning, match="already running"):
            Catalog(folder / "catalog.sqlite")
    finally:
        _stop(proc)
    assert not (folder / "catalog.sqlite").exists()
    assert not (folder / "catalog.sqlite-wal").exists()


def test_catalog_close_releases(tmp_path: Path) -> None:
    cat = Catalog(tmp_path / "catalog.sqlite")
    assert instance.is_held(tmp_path)
    cat.close()
    assert not instance.is_held(tmp_path)
    cat.close()  # a second close must not release anyone else's hold
    other = Catalog(tmp_path / "catalog.sqlite")
    cat.close()
    assert instance.is_held(tmp_path)
    other.close()
    assert not instance.is_held(tmp_path)


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user",
)
def test_unwritable_data_folder_gives_a_clear_error(tmp_path: Path) -> None:
    folder = tmp_path / "ro"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        with pytest.raises(OSError, match="Culler can't write to its data folder") as info:
            instance.acquire(folder)
        assert not isinstance(info.value, AlreadyRunning)
    finally:
        folder.chmod(0o700)


def test_cli_refuses_a_second_instance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CULLER_HOME", str(home))
    proc = _hold(home)
    try:
        assert main([]) == 3
    finally:
        _stop(proc)
    assert MESSAGE in capsys.readouterr().err
    assert main([]) == 0
    assert not instance.is_held(home)
