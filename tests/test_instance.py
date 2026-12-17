"""One Culler per data folder, enforced by an OS file lock."""

from __future__ import annotations

import errno
import os
import queue
import subprocess
import sys
import threading
import time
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
    """A child process holding the lock. Waits (at most 30 s) for it to say it's ready."""
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(folder)],
        cwd=REPO,
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        out = proc.stdout
        assert out is not None
        lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=lambda: lines.put(out.readline()), daemon=True).start()
        try:
            line = lines.get(timeout=30)
        except queue.Empty:
            raise AssertionError("the holding process never said it was ready") from None
        assert line.strip() == "ready"
    except BaseException:
        _stop(proc)
        raise
    return proc


def _stop(proc: subprocess.Popen[str]) -> None:
    proc.kill()
    proc.wait(timeout=30)
    if proc.stdout:
        proc.stdout.close()


def _after_kill(folder: Path) -> instance.Handle:
    """Acquire right after killing the holder. Windows may drop a dead process's lock a
    little late, so it retries there for up to about 2 s."""
    deadline = time.monotonic() + (2.0 if sys.platform == "win32" else 0.0)
    while True:
        try:
            return instance.acquire(folder)
        except AlreadyRunning:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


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
    handle = _after_kill(tmp_path)
    assert instance.is_held(tmp_path)
    instance.release(handle)
    assert not instance.is_held(tmp_path)


def test_reentrant_in_one_process(tmp_path: Path) -> None:
    first = instance.acquire(tmp_path)
    second = instance.acquire(tmp_path)
    instance.release(second)
    assert instance.is_held(tmp_path)
    assert _run(TRY, tmp_path).returncode == 3
    instance.release(first)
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
    if sys.platform == "win32":  # the dead holder's lock may linger a moment
        instance.release(_after_kill(home))
    monkeypatch.setattr("culler.server.run.serve", lambda port, *, open_browser: 0)
    assert main([]) == 0
    assert not instance.is_held(home)


def test_cli_data_folder_it_cant_use(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "a file"
    home.write_bytes(b"not a folder")
    monkeypatch.setenv("CULLER_HOME", str(home))
    assert main([]) == 1
    err = capsys.readouterr().err
    assert "Culler can't write to its data folder" in err
    assert "Traceback" not in err


def test_already_running_is_not_an_os_error() -> None:
    assert issubclass(AlreadyRunning, RuntimeError)
    assert not issubclass(AlreadyRunning, OSError)


# --- Holds keyed by the lock file itself ---------------------------------------------


def _case_insensitive(folder: Path) -> bool:
    probe = folder / "CaseProbe"
    probe.write_bytes(b"")
    try:
        return (folder / "caseprobe").exists()
    finally:
        probe.unlink()


def test_case_variant_path_is_the_same_hold(tmp_path: Path) -> None:
    folder = tmp_path / "Data"
    folder.mkdir()
    if not _case_insensitive(tmp_path):
        pytest.skip("this file system tells upper and lower case apart")
    first = instance.acquire(folder)
    try:
        second = instance.acquire(tmp_path / "DATA")  # same folder: re-entrant, not refused
        assert instance.is_held(tmp_path / "data")
        instance.release(second)
        assert instance.is_held(folder)
    finally:
        instance.release(first)
    assert not instance.is_held(folder)


def test_relative_path_then_chdir_still_releases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cat = Catalog(Path("data") / "catalog.sqlite")
    monkeypatch.chdir(tmp_path / "data")  # a relative path now points somewhere else
    cat.close()
    assert not instance.is_held(tmp_path / "data")
    assert _run(TRY, tmp_path / "data").returncode == 0


# --- A closed catalog refuses use ----------------------------------------------------


def test_closed_catalog_refuses_conn(tmp_path: Path) -> None:
    cat = Catalog(tmp_path / "catalog.sqlite")
    cat.close()
    with pytest.raises(RuntimeError, match=r"This catalog is closed\."):
        _ = cat.conn
    assert not instance.is_held(tmp_path)  # it didn't reopen anything


def test_closed_catalog_refuses_write(tmp_path: Path) -> None:
    cat = Catalog(tmp_path / "catalog.sqlite")
    cat.close()
    with pytest.raises(RuntimeError, match=r"This catalog is closed\."), cat.write():
        pass


# --- Lock errors ---------------------------------------------------------------------


@pytest.mark.parametrize("code", [errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)])
def test_windows_contention_is_already_running(tmp_path: Path, code: int) -> None:
    err = instance._lock_error(OSError(code, "locked"), tmp_path, windows=True)
    assert isinstance(err, AlreadyRunning)


@pytest.mark.parametrize("code", [errno.EIO, errno.ENOSPC, errno.EBADF])
def test_windows_other_errors_are_data_folder_errors(tmp_path: Path, code: int) -> None:
    err = instance._lock_error(OSError(code, "boom"), tmp_path, windows=True)
    assert not isinstance(err, AlreadyRunning)
    assert str(err) == f"Culler can't write to its data folder: {tmp_path}"


def test_posix_error_mapping(tmp_path: Path) -> None:
    def err(exc: OSError) -> BaseException:
        return instance._lock_error(exc, tmp_path, windows=False)

    assert isinstance(err(BlockingIOError(errno.EWOULDBLOCK, "busy")), AlreadyRunning)
    assert isinstance(err(OSError(errno.EAGAIN, "busy")), AlreadyRunning)
    for code in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOLCK):
        got = err(OSError(code, "no locks"))
        assert not isinstance(got, AlreadyRunning)
        assert str(got) == (
            f"Culler can't lock its data folder (the drive may not support it): {tmp_path}"
        )
    other = err(OSError(errno.EIO, "io"))
    assert str(other) == f"Culler can't write to its data folder: {tmp_path}"


@pytest.mark.skipif(sys.platform == "win32", reason="flock is POSIX only")
@pytest.mark.parametrize("code", [errno.ENOTSUP, errno.ENOLCK])
def test_drive_without_locks_gives_a_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    import fcntl

    def no_locks(fd: int, op: int) -> None:
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(fcntl, "flock", no_locks)
    with pytest.raises(OSError, match=r"the drive may not support it") as info:
        instance.acquire(tmp_path)
    assert not isinstance(info.value, AlreadyRunning)
    assert not instance.is_held(tmp_path)


# --- A forked child must lock for itself ---------------------------------------------


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork on this OS")
def test_forked_child_must_lock_for_itself(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("no fork on Windows")
    handle = instance.acquire(tmp_path)
    try:
        read_end, write_end = os.pipe()
        pid = os.fork()
        if pid == 0:  # the child: report and leave at once, whatever happens
            code = 1
            try:
                os.close(read_end)
                held = instance.is_held(tmp_path)
                try:
                    instance.acquire(tmp_path)
                    got = "acquired"
                except AlreadyRunning:
                    got = "already running"
                os.write(write_end, f"{held}|{got}".encode())
                code = 0
            finally:
                os._exit(code)
        os.close(write_end)
        with os.fdopen(read_end, "rb") as r:
            report = r.read().decode()
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0
        assert report == "False|already running"
        assert instance.is_held(tmp_path)  # the child closing its copies freed nothing
        assert _run(TRY, tmp_path).returncode == 3
    finally:
        instance.release(handle)
    assert _run(TRY, tmp_path).returncode == 0


# --- Deleting the lock file must not let a second Culler in (POSIX) ------------------


@pytest.mark.skipif(sys.platform == "win32", reason="an open file can't be deleted on Windows")
def test_deleting_the_lock_file_does_not_let_a_second_process_in(tmp_path: Path) -> None:
    proc = _hold(tmp_path)
    try:
        (tmp_path / instance.LOCK_NAME).unlink()
        with pytest.raises(AlreadyRunning):
            instance.acquire(tmp_path)
        assert _run(TRY, tmp_path).returncode == 3
    finally:
        _stop(proc)


@pytest.mark.skipif(sys.platform == "win32", reason="an open file can't be deleted on Windows")
def test_same_process_reacquires_after_the_lock_file_is_deleted(tmp_path: Path) -> None:
    first = instance.acquire(tmp_path)
    (tmp_path / instance.LOCK_NAME).unlink()
    second = instance.acquire(tmp_path)
    instance.release(second)
    assert instance.is_held(tmp_path)
    assert _run(TRY, tmp_path).returncode == 3
    instance.release(first)
    assert not instance.is_held(tmp_path)
    assert _run(TRY, tmp_path).returncode == 0


@pytest.mark.skipif(sys.platform == "win32", reason="flock is POSIX only")
@pytest.mark.parametrize("code", [errno.ENOTSUP, errno.ENOLCK, errno.EISDIR, errno.EINVAL])
def test_folder_that_cannot_be_locked_falls_back_to_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    if sys.platform == "win32":
        pytest.skip("flock is POSIX only")
    import fcntl
    import stat

    real = fcntl.flock

    def flock(fd: int, op: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(code, os.strerror(code))
        real(fd, op)

    monkeypatch.setattr(fcntl, "flock", flock)
    handle = instance.acquire(tmp_path)
    try:
        assert instance.is_held(tmp_path)
        assert _run(TRY, tmp_path).returncode == 3
    finally:
        instance.release(handle)
    assert _run(TRY, tmp_path).returncode == 0


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user",
)
def test_folder_that_cannot_be_opened_falls_back_to_the_file(tmp_path: Path) -> None:
    folder = tmp_path / "wx"
    folder.mkdir()
    folder.chmod(0o300)  # can create files in it, can't open it for reading
    try:
        handle = instance.acquire(folder)
        try:
            assert instance.is_held(folder)
            assert _run(TRY, folder).returncode == 3
        finally:
            instance.release(handle)
        assert _run(TRY, folder).returncode == 0
    finally:
        folder.chmod(0o700)


@pytest.mark.skipif(sys.platform == "win32", reason="flock is POSIX only")
def test_file_refused_after_folder_locked_leaves_nothing_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":
        pytest.skip("flock is POSIX only")
    import fcntl
    import stat

    real = fcntl.flock

    def flock(fd: int, op: int) -> None:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            raise BlockingIOError(errno.EWOULDBLOCK, "busy")
        real(fd, op)

    with monkeypatch.context() as m:
        m.setattr(fcntl, "flock", flock)
        with pytest.raises(AlreadyRunning):
            instance.acquire(tmp_path)
    assert not instance.is_held(tmp_path)
    assert _run(TRY, tmp_path).returncode == 0
    instance.release(instance.acquire(tmp_path))


@pytest.mark.skipif(sys.platform == "win32", reason="flock is POSIX only")
def test_release_frees_every_descriptor_even_if_a_close_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handle = instance.acquire(tmp_path)
    real_close = os.close
    failed: list[int] = []

    def close(fd: int) -> None:
        real_close(fd)
        if not failed:
            failed.append(fd)
            raise OSError(errno.EIO, "close failed")

    with monkeypatch.context() as m:
        m.setattr(os, "close", close)
        instance.release(handle)
    assert failed
    assert not instance.is_held(tmp_path)
    assert _run(TRY, tmp_path).returncode == 0
    instance.release(instance.acquire(tmp_path))
