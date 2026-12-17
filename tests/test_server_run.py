"""Starting and stopping the server: the port, the CLI, and a real child process."""

from __future__ import annotations

import http.client
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest

from culler import instance
from culler.catalog.db import CatalogTooNewError
from culler.cli import main
from culler.paths import catalog_path
from culler.server import run
from culler.server.context import ServerContext
from culler.server.run import bind, serve

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No test opens a real browser. Returns the addresses that would have been opened."""
    urls: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url: urls.append(url))
    return urls


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "culler home"
    monkeypatch.setenv("CULLER_HOME", str(folder))
    return folder


@contextmanager
def _busy() -> Iterator[int]:
    """A port that something else is listening on."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock.getsockname()[1]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# --- bind ----------------------------------------------------------------------------


def test_default_port() -> None:
    assert run.DEFAULT_PORT == 4680


def test_bind_is_local_only() -> None:
    port = _free_port()
    with bind(port) as sock:
        assert sock.getsockname() == ("127.0.0.1", port)


def test_bind_falls_back_when_the_default_port_is_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    with _busy() as port:
        monkeypatch.setattr(run, "DEFAULT_PORT", port)
        with bind(None) as sock:
            host, got = sock.getsockname()
            assert host == "127.0.0.1"
            assert got not in (0, port)


def test_bind_uses_the_default_port_when_free(monkeypatch: pytest.MonkeyPatch) -> None:
    port = _free_port()
    monkeypatch.setattr(run, "DEFAULT_PORT", port)
    with bind(None) as sock:
        assert sock.getsockname() == ("127.0.0.1", port)


def test_bind_to_a_busy_port_says_so() -> None:
    with _busy() as port, pytest.raises(OSError) as info:
        bind(port)
    assert str(info.value) == f"Port {port} is already in use. Try another with --port."


def test_two_binds_never_share_a_port() -> None:
    with bind(_free_port()) as sock, pytest.raises(OSError, match="already in use"):
        bind(sock.getsockname()[1])


def test_bind_to_a_port_it_may_not_use(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(self: socket.socket, address: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(socket.socket, "bind", denied)
    with pytest.raises(OSError) as info:
        bind(80)
    assert str(info.value) == "Culler can't use port 80. Try another with --port."


# --- The command line ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "port", "open_browser"),
    [
        ([], None, True),
        (["--no-browser"], None, False),
        (["--port", "5001"], 5001, True),
    ],
)
def test_cli_options(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    port: int | None,
    open_browser: bool,
) -> None:
    calls: list[tuple[int | None, bool, bool]] = []

    def fake(port: int | None, *, open_browser: bool) -> int:
        calls.append((port, open_browser, instance.is_held(home)))
        return 0

    monkeypatch.setattr(run, "serve", fake)
    assert main(argv) == 0
    assert calls == [(port, open_browser, True)]  # the lock is held all the while
    assert not instance.is_held(home)


@pytest.mark.parametrize("port", ["0", "-1", "65536", "abc"])
def test_cli_refuses_a_port_that_cannot_be(
    home: Path, capsys: pytest.CaptureFixture[str], port: str
) -> None:
    with pytest.raises(SystemExit) as info:
        main(["--port", port])
    assert info.value.code == 2
    assert "a port is a number from 1 to 65535" in capsys.readouterr().err


def test_cli_busy_port(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with _busy() as port:
        assert main(["--no-browser", "--port", str(port)]) == 1
    err = capsys.readouterr().err
    assert err.strip() == f"Port {port} is already in use. Try another with --port."
    assert not instance.is_held(home)


def test_cli_catalog_from_a_newer_culler(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def too_new(path: Path) -> None:
        raise CatalogTooNewError("Update Culler to open it.")

    monkeypatch.setattr(run, "Catalog", too_new)
    assert main(["--no-browser", "--port", str(_free_port())]) == 1
    assert capsys.readouterr().err.strip() == "Update Culler to open it."
    assert not instance.is_held(home)


def test_cli_loads_no_web_code_until_it_serves() -> None:
    code = "import sys, culler.cli; raise SystemExit('fastapi' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], cwd=REPO, timeout=60).returncode == 0


# --- serve, in this process ----------------------------------------------------------


def _get(port: int, path: str = "/") -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.read().decode()
    finally:
        conn.close()


def test_serve_opens_the_browser_once_it_answers(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    port = _free_port()
    seen: list[object] = []

    def fake_open(url: str) -> bool:
        try:
            seen.append(url)
            seen.append(_get(port)[0])
        finally:
            signal.raise_signal(signal.SIGINT)  # what Ctrl+C does
        return True

    before = signal.getsignal(signal.SIGINT)
    monkeypatch.setattr("webbrowser.open", fake_open)
    assert serve(port, open_browser=True) == 0
    assert seen == [f"http://127.0.0.1:{port}", 200]
    assert capsys.readouterr().out == (
        f"Culler is running at http://127.0.0.1:{port}. Press Ctrl+C to quit.\n"
    )
    assert signal.getsignal(signal.SIGINT) is before
    assert not instance.is_held(home)  # the catalog is closed
    with bind(port):  # and so is the port
        pass


def test_serve_frees_the_port_when_the_catalog_will_not_open(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(path: Path) -> None:
        raise OSError("no catalog")

    port = _free_port()
    monkeypatch.setattr(run, "Catalog", broken)
    with pytest.raises(OSError, match="no catalog"):
        serve(port, open_browser=False)
    with bind(port):
        pass


def test_each_launch_has_its_own_token(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tokens: list[str] = []

    def stop_here(ctx: ServerContext) -> None:
        tokens.append(ctx.token)
        raise RuntimeError("stop here")

    monkeypatch.setattr(run, "create_app", stop_here)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="stop here"):
            serve(_free_port(), open_browser=False)
        assert not instance.is_held(home)  # whatever goes wrong, the catalog is closed
    assert tokens[0] != tokens[1]
    assert min(len(t) for t in tokens) >= 43  # 32 random bytes


# --- A real `culler` ------------------------------------------------------------------


def _env(home: Path) -> dict[str, str]:
    return {**os.environ, "CULLER_HOME": str(home), "PYTHONIOENCODING": "utf-8"}


def _culler(*args: str) -> list[str]:
    return [sys.executable, "-m", "culler.cli", "--no-browser", *args]


@contextmanager
def _running(home: Path, port: int) -> Iterator[subprocess.Popen[str]]:
    """A real `culler`, once it says it is running. Always stopped at the end."""
    proc = subprocess.Popen(
        _culler("--port", str(port)),
        cwd=REPO,
        env=_env(home),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        out = proc.stdout
        assert out is not None
        lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=lambda: lines.put(out.readline()), daemon=True).start()
        try:
            line = lines.get(timeout=30)
        except queue.Empty:
            raise AssertionError("culler never said it was running") from None
        assert line == f"Culler is running at http://127.0.0.1:{port}. Press Ctrl+C to quit.\n"
        yield proc
    finally:
        with suppress(OSError):
            proc.kill()
        proc.wait(timeout=30)
        if proc.stdout:
            proc.stdout.close()


def test_real_process_serves_and_refuses_a_second(home: Path) -> None:
    port = _free_port()
    with _running(home, port):
        status, page = _get(port)
        assert status == 200
        token = re.search(r'<meta name="culler-token" content="([\w-]+)">', page)
        assert token is not None
        assert len(token[1]) >= 43  # 32 random bytes
        second = subprocess.run(
            _culler("--port", str(_free_port())),
            cwd=REPO,
            env=_env(home),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert second.returncode == 3
        assert second.stderr.strip() == instance.MESSAGE
        assert _get(port)[0] == 200  # the first one is untouched


@pytest.mark.skipif(sys.platform == "win32", reason="signals to a child are POSIX only")
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_stopping_a_real_process_exits_cleanly(home: Path, sig: signal.Signals) -> None:
    port = _free_port()
    with _running(home, port) as proc:
        # A tab left open keeps its connection alive; that must not hold up quitting.
        tab = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        tab.request("GET", "/")
        tab.getresponse().read()
        proc.send_signal(sig)
        assert proc.wait(timeout=30) == 0
        tab.close()
        assert proc.stdout is not None
        assert proc.stdout.read() == ""  # no traceback
    instance.release(instance.acquire(home))  # free again
    assert catalog_path().exists()
    assert not catalog_path().with_name("catalog.sqlite-wal").exists()  # closed properly
