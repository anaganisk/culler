"""Starting and stopping the server: the port, the CLI, and a real child process."""

from __future__ import annotations

import asyncio
import builtins
import http.client
import json
import logging
import os
import queue
import re
import select
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from typing import Any

import pytest

from culler import instance
from culler.catalog.db import Catalog, CatalogTooNewError
from culler.cli import main
from culler.paths import catalog_path
from culler.safety import move
from culler.safety.checks import HOLDING_DIR
from culler.safety.plan import make_plan
from culler.scan.scanner import add_library, scan_library
from culler.server import errors, routes_jobs, run
from culler.server.context import ServerContext
from culler.server.jobs import JobControl
from culler.server.run import bind, serve
from tests.fixtures import assert_in_temp
from tests.fixtures.images import encode_jpeg, fake_raw, scene

if sys.platform != "win32":
    import pty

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


def _everywhere(family: socket.AddressFamily) -> socket.socket:
    """Another program listening on every address, not just 127.0.0.1."""
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)  # answers IPv4 too
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", 0))
        sock.listen()
    except BaseException:
        sock.close()
        raise
    return sock


@pytest.mark.skipif(sys.platform == "win32", reason="Windows takes the port exclusively")
@pytest.mark.parametrize("family", [socket.AF_INET, socket.AF_INET6])
def test_a_program_listening_everywhere_makes_the_port_busy(
    monkeypatch: pytest.MonkeyPatch, family: socket.AddressFamily
) -> None:
    try:
        other = _everywhere(family)
    except OSError:
        if family == socket.AF_INET6:
            pytest.skip("no IPv6 here")
        raise
    with other:
        port = other.getsockname()[1]
        with pytest.raises(OSError) as info:
            bind(port)
        assert str(info.value) == f"Port {port} is already in use. Try another with --port."
        monkeypatch.setattr(run, "DEFAULT_PORT", port)
        with bind(None) as sock:
            assert sock.getsockname()[1] != port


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


def test_cli_damaged_catalog(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home.mkdir()
    damaged = b"this is not a catalog" * 500
    catalog_path().write_bytes(damaged)
    assert main(["--no-browser", "--port", str(_free_port())]) == 1
    assert capsys.readouterr().err.strip() == f"Culler can't read its catalog: {catalog_path()}"
    assert catalog_path().read_bytes() == damaged  # left for the user to deal with
    assert not instance.is_held(home)


def _interrupt(*args: object, **kwargs: object) -> None:
    raise KeyboardInterrupt


@pytest.mark.parametrize("where", ["bind", "Catalog", "create_app"])
def test_ctrl_c_while_starting_is_quiet(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    monkeypatch.setattr(run, where, _interrupt)
    assert serve(_free_port(), open_browser=False) == 0
    assert main(["--no-browser", "--port", str(_free_port())]) == 0
    assert capsys.readouterr() == ("", "")
    assert not instance.is_held(home)


def test_ctrl_c_while_loading_the_web_code_is_quiet(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "culler.server.run":
            raise KeyboardInterrupt
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert main(["--no-browser"]) == 0
    assert capsys.readouterr() == ("", "")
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

    monkeypatch.setenv("WEB_CONCURRENCY", "auto")  # meant for other servers, not for us
    before = [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)]
    monkeypatch.setattr("webbrowser.open", fake_open)
    assert serve(port, open_browser=True) == 0
    assert seen == [f"http://127.0.0.1:{port}", 200]
    assert capsys.readouterr().out == (
        f"Culler is running at http://127.0.0.1:{port}. Press Ctrl+C to quit.\n"
    )
    assert [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)] == before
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


def test_each_launch_has_its_own_token_and_run_id(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens: list[str] = []
    runs: list[str] = []

    def stop_here(ctx: ServerContext) -> None:
        tokens.append(ctx.token)
        runs.append(ctx.run)
        raise RuntimeError("stop here")

    monkeypatch.setattr(run, "create_app", stop_here)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="stop here"):
            serve(_free_port(), open_browser=False)
        assert not instance.is_held(home)  # whatever goes wrong, the catalog is closed
    assert tokens[0] != tokens[1]
    assert min(len(t) for t in tokens) >= 43  # 32 random bytes
    assert runs[0] != runs[1]
    assert min(len(r) for r in runs) >= 16
    # The run id is no secret, so it must say nothing about the token.
    assert not any(r in t or t in r for r in runs for t in tokens)


# --- A real `culler` ------------------------------------------------------------------


def _env(home: Path) -> dict[str, str]:
    return {**os.environ, "CULLER_HOME": str(home), "PYTHONIOENCODING": "utf-8"}


def _culler(*args: str) -> list[str]:
    return [sys.executable, "-m", "culler.cli", "--no-browser", *args]


# `culler` with two routes the real app doesn't have.
WITH_PROBES = """
import sys
from fastapi import Body
from culler.cli import main
from culler.server import run

real = run.create_app

def create_app(ctx):
    app = real(ctx)

    @app.post("/api/body")
    def body(body: dict = Body()):
        return body

    @app.get("/api/boom")
    def boom():
        raise ValueError("boom")

    return app

run.create_app = create_app
raise SystemExit(main(["--no-browser", "--port", sys.argv[1]]))
"""


@contextmanager
def _running(
    home: Path, port: int, script: str | None = None, *more: str
) -> Iterator[subprocess.Popen[str]]:
    """A real `culler`, once it says it is running. Always stopped at the end."""
    command = [sys.executable, "-c", script, str(port), *more] if script else None
    proc = subprocess.Popen(
        command or _culler("--port", str(port)),
        cwd=REPO,
        env=_env(home),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,  # its own process group, so its workers can be stopped too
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
            if sys.platform == "win32":
                proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=30)
        if proc.stdout:
            proc.stdout.close()


def _token(port: int) -> str:
    match = re.search(r'<meta name="culler-token" content="([\w-]+)">', _get(port)[1])
    assert match is not None
    return match[1]


def test_real_process_serves_and_refuses_a_second(home: Path) -> None:
    port = _free_port()
    with _running(home, port):
        assert _get(port)[0] == 200
        assert len(_token(port)) >= 43  # 32 random bytes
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


@pytest.mark.skipif(sys.platform == "win32", reason="signals to a child are POSIX only")
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_a_stalled_request_does_not_hold_up_quitting(home: Path, sig: signal.Signals) -> None:
    port = _free_port()
    with _running(home, port, WITH_PROBES) as proc:
        token = _token(port)
        with socket.create_connection(("127.0.0.1", port), timeout=10) as stalled:
            stalled.sendall(
                f"POST /api/body HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                f"X-Culler-Token: {token}\r\nContent-Type: application/json\r\n"
                "Content-Length: 100\r\nExpect: 100-continue\r\n\r\n".encode()
            )
            # Sent when the app starts waiting for the body, which never comes.
            assert stalled.recv(1000).startswith(b"HTTP/1.1 100")
            start = time.monotonic()
            proc.send_signal(sig)
            assert proc.wait(timeout=30) == 0
            assert time.monotonic() - start < 10
        assert proc.stdout is not None
        assert "Traceback" not in proc.stdout.read()
    instance.release(instance.acquire(home))


# `culler` whose decoder takes 4 seconds and says when it starts.
WITH_SLOW_PICTURES = """
import sys, time
from culler.analyze import preview
from culler.cli import main

real = preview.decode

def decode(*args):
    print("decoding", flush=True)
    time.sleep(4)
    return real(*args)

preview.decode = decode
raise SystemExit(main(["--no-browser", "--port", sys.argv[1]]))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="signals to a child are POSIX only")
def test_quitting_drops_the_previews_that_wait(home: Path, tmp_path: Path) -> None:
    root = tmp_path / "Photos"
    root.mkdir()
    for i in range(12):
        (root / f"{i}.jpg").write_bytes(encode_jpeg(scene(i + 1, 160, 128)))
    with closing(Catalog(catalog_path())) as catalog:
        scan_library(catalog, add_library(catalog, root))
        photos = [int(r[0]) for r in catalog.conn.execute("SELECT id FROM photos")]
    port = _free_port()
    with _running(home, port, WITH_SLOW_PICTURES) as proc:
        assert proc.stdout is not None
        for photo in photos:  # asked for, and the page is gone before the answer
            with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
                sock.sendall(
                    f"GET /api/photos/{photo}/preview HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{port}\r\n\r\n".encode()
                )
        assert [proc.stdout.readline() for _ in range(2)] == ["decoding\n"] * 2
        assert _get(port, "/api/status")[0] == 200
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=60) == 0
        rest = proc.stdout.read()
    assert "decoding" not in rest
    assert "Traceback" not in rest
    instance.release(instance.acquire(home))


@pytest.mark.skipif(sys.platform == "win32", reason="signals to a child are POSIX only")
def test_what_the_terminal_shows(home: Path) -> None:
    """One traceback per unexpected error, and uvicorn's own warnings still show."""
    port = _free_port()
    with _running(home, port, WITH_PROBES) as proc:
        assert _get(port, "/api/boom")[0] == 500
        with socket.create_connection(("127.0.0.1", port), timeout=10) as broken:
            broken.sendall(b"not http at all\r\n\r\n")
            assert broken.recv(1000).startswith(b"HTTP/1.1 400")
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=30) == 0
        assert proc.stdout is not None
        shown = proc.stdout.read()
    assert shown.count("Traceback") == 1
    assert shown.count("ValueError: boom") == 1
    assert "GET /api/boom failed" in shown
    assert "Invalid HTTP request received." in shown


def test_only_errors_already_shown_are_dropped() -> None:
    def record(exc: BaseException | None) -> logging.LogRecord:
        info = None if exc is None else (type(exc), exc, None)
        return logging.LogRecord("uvicorn.error", logging.ERROR, "", 0, "x", None, info)

    shown = ValueError("shown")
    setattr(shown, errors.LOGGED, True)
    assert not run.quiet(record(shown))
    assert not run.quiet(record(asyncio.CancelledError()))
    assert run.quiet(record(ValueError("new")))
    assert run.quiet(record(None))


def test_serve_works_outside_the_main_thread(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    servers: list[run._Server] = []
    real = run._Server.startup

    async def startup(self: run._Server, sockets: list[socket.socket] | None = None) -> None:
        servers.append(self)
        await real(self, sockets)
        self.should_exit = True

    monkeypatch.setattr(run._Server, "startup", startup)
    codes: list[int] = []
    thread = threading.Thread(
        target=lambda: codes.append(serve(_free_port(), open_browser=False)), daemon=True
    )
    thread.start()
    thread.join(timeout=30)
    assert codes == [0]
    assert len(servers) == 1
    assert not instance.is_held(home)


# --- Quitting while a route is still working --------------------------------------------

FINISHING = "Culler is finishing up. It will close in a moment."

# `culler` with routes that write to the catalog for longer than uvicorn's 3 seconds.
WITH_SLOW_WRITES = """
import sys, time
from culler.cli import main
from culler.paths import data_dir
from culler.server import run

real = run.create_app

def create_app(ctx):
    app = real(ctx)
    with ctx.catalog.write() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS probe (note TEXT)")

    def note(text):
        with ctx.catalog.write() as conn:
            conn.execute("INSERT INTO probe VALUES (?)", (text,))

    @app.get("/api/two-writes")
    def two_writes():
        note("first")
        (data_dir() / "started").touch()
        time.sleep(4.5)
        note("last")
        (data_dir() / "ended").touch()

    @app.get("/api/many-writes")
    def many_writes():
        (data_dir() / "started").touch()
        end = time.monotonic() + 3.8
        while time.monotonic() < end:
            note("one of many")
        note("last")
        (data_dir() / "ended").touch()

    return app

run.create_app = create_app
raise SystemExit(main(["--no-browser", "--port", sys.argv[1]]))
"""


@contextmanager
def _working(home: Path, path: str) -> Iterator[subprocess.Popen[str]]:
    """A real `culler` whose route at `path` has started and is still working."""
    port = _free_port()
    with (
        _running(home, port, WITH_SLOW_WRITES) as proc,
        socket.create_connection(("127.0.0.1", port), timeout=10) as request,
    ):
        request.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
        deadline = time.monotonic() + 30
        while not (home / "started").exists():
            assert time.monotonic() < deadline, "the route never started"
            time.sleep(0.01)
        yield proc


def _notes(home: Path) -> list[str]:
    """The last few notes the route wrote."""
    with closing(sqlite3.connect(home / "catalog.sqlite")) as conn:
        rows = conn.execute("SELECT note FROM probe ORDER BY rowid DESC LIMIT 3").fetchall()
    return [row[0] for row in reversed(rows)]


@pytest.mark.skipif(sys.platform == "win32", reason="signals to a child are POSIX only")
@pytest.mark.parametrize(
    "more", [[], [signal.SIGINT, signal.SIGTERM, signal.SIGINT]], ids=["once", "impatient"]
)
def test_a_working_route_finishes_before_the_catalog_closes(
    home: Path, more: list[signal.Signals]
) -> None:
    with _working(home, "/api/two-writes") as proc:
        proc.send_signal(signal.SIGINT)
        signalled = time.monotonic()
        while proc.poll() is None:
            assert time.monotonic() - signalled < 30
            if more and time.monotonic() - signalled > 0.5 * (4 - len(more)):
                proc.send_signal(more.pop(0))
            try:
                instance.release(instance.acquire(home))
            except instance.AlreadyRunning:
                pass
            else:  # free: only once the route is done
                assert (home / "ended").exists()
            time.sleep(0.02)
        assert more == []
        assert proc.returncode == 0
        assert proc.stdout is not None
        shown = proc.stdout.read()
    assert _notes(home) == ["first", "last"]
    assert shown.count(FINISHING) == 1
    assert "Traceback" not in shown


@pytest.mark.skipif(sys.platform == "win32", reason="signals to a child are POSIX only")
def test_quitting_during_many_writes_never_crashes(tmp_path: Path) -> None:
    def quit_once(number: int) -> tuple[int, str, str]:
        home = tmp_path / f"home {number}"
        with _working(home, "/api/many-writes") as proc:
            proc.send_signal(signal.SIGINT)
            code = proc.wait(timeout=60)
            assert proc.stdout is not None
            shown = proc.stdout.read()
        return code, _notes(home)[-1], "Traceback" if "Traceback" in shown else ""

    count = 16
    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(quit_once, range(count))) == [(0, "last", "")] * count


# --- A move cut short, or a closed terminal ------------------------------------------------

# `culler` that says which file it has just moved, then waits for "go on" in its data folder.
# `sys.argv[2]` is the file it waits after. It also says when Culler tells of a recovery.
WITH_A_SLOW_MOVE = """
import os, signal, sys, time
from culler.cli import main
from culler.paths import data_dir
from culler.safety import move

if "nohup" in sys.argv:
    signal.signal(signal.SIGHUP, signal.SIG_IGN)

if "terminal" in sys.argv:  # one of our own: closing it sends SIGHUP, and printing fails
    import fcntl, termios
    tty = os.open(os.environ["TEST_TTY"], os.O_RDWR)
    fcntl.ioctl(tty, termios.TIOCSCTTY, 0)
    sys.stdout.flush()
    for fd in (0, 1, 2):
        os.dup2(tty, fd)
    os.close(tty)

real, count = move.move_no_clobber, 0

def rename(src, dst):
    global count
    real(src, dst)
    count += 1
    if count == int(sys.argv[2]):
        (data_dir() / "moved").touch()
        end = time.monotonic() + 60
        while not (data_dir() / "go on").exists() and time.monotonic() < end:
            time.sleep(0.01)

move.move_no_clobber = rename
raise SystemExit(main(["--no-browser", "--port", sys.argv[1]]))
"""


class Removal:
    """Four RAW+JPEG photos, and a plan for three of them that a real `culler` will confirm."""

    def __init__(self, home: Path, root: Path) -> None:
        assert_in_temp(home)
        assert_in_temp(root)
        self.home, self.root = home, root
        (root / "trip").mkdir(parents=True)
        for n in range(4):
            (root / "trip" / f"{n}.jpg").write_bytes(encode_jpeg(scene(n + 1, 160, 128)))
            (root / "trip" / f"{n}.cr3").write_bytes(fake_raw("cr3", seed=n))
        with closing(Catalog(catalog_path())) as catalog:
            self.library = add_library(catalog, root)
            scan_library(catalog, self.library)
            self.photos = [int(r[0]) for r in catalog.conn.execute("SELECT id FROM photos")]
            self.plan = make_plan(catalog, self.library, sorted(self.photos)[:3]).id
        self.before = self.files()

    def files(self) -> dict[str, tuple[int, int, bytes]]:
        """Every file, wherever it is now, by its original path."""
        out: dict[str, tuple[int, int, bytes]] = {}
        for p in self.root.rglob("*"):
            if p.is_file():
                parts = p.relative_to(self.root).parts
                rel = "/".join(parts[2:] if parts[0] == HOLDING_DIR else parts)
                assert rel not in out, f"{rel} is in two places"
                out[rel] = (p.stat().st_size, p.stat().st_mtime_ns, p.read_bytes())
        return out

    def in_holding(self) -> int:
        return sum(p.is_file() for p in (self.root / HOLDING_DIR).rglob("*"))

    def confirm(self, port: int) -> None:
        """Confirm the plan, and wait until the move has got as far as it goes for now."""
        token = _token(port)
        _api(port, f"/api/plans/{self.plan}/confirm", {"typed_count": 3}, token)
        self.until((self.home / "moved").exists, "the move to get going")

    def until(self, done: Callable[[], object], what: str) -> None:
        deadline = time.monotonic() + 60
        while not done():
            assert time.monotonic() < deadline, f"gave up waiting for {what}"
            time.sleep(0.01)

    def whole(self, port: int) -> set[int]:
        """Every photo is in one list, with all its files in one place. Returns those held."""
        assert self.files() == self.before
        here = f"/api/libraries/{self.library}"
        listed = [p["id"] for p in _api(port, f"{here}/photos")["photos"]]
        held: list[int] = []
        for batch in _api(port, f"{here}/holding")["batches"]:
            assert batch["state"] == "held"
            held += [p["id"] for p in _api(port, f"/api/batches/{batch['id']}/photos")["photos"]]
        assert sorted(listed + held) == sorted(self.photos)
        for photo in self.photos:
            for file in _api(port, f"/api/photos/{photo}")["files"]:
                assert self.root.joinpath(file["rel_path"]).exists() is (photo in listed)
        assert self.in_holding() == 2 * len(held)
        return set(held)


def _api(port: int, path: str, body: object = None, token: str = "") -> Any:
    assert "empty" not in path, "this process would use the real Trash"
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as conn:
        if body is None:
            conn.request("GET", path)
        else:
            headers = {"X-Culler-Token": token, "Content-Type": "application/json"}
            conn.request("POST", path, json.dumps(body), headers)
        answer = conn.getresponse()
        data = json.loads(answer.read())
        assert answer.status < 300, data
        return data


def _recovered(port: int) -> Any:
    """The job Culler started by itself, once it has ended."""
    deadline = time.monotonic() + 60
    while (job := _api(port, "/api/job")["job"])["state"] == "running":
        assert time.monotonic() < deadline, "the recovery never ended"
        time.sleep(0.01)
    assert (job["kind"], job["stoppable"], job["library_id"]) == ("recover", False, None)
    return job


@pytest.fixture
def removal(home: Path, tmp_path: Path) -> Removal:
    return Removal(home, tmp_path / "My Phötos")


@pytest.mark.parametrize("files", [1, 2, 3, 6])
def test_a_killed_move_is_made_whole_at_the_next_start(removal: Removal, files: int) -> None:
    """Killed in the first photo, between two photos, in the second, and after the last."""
    port = _free_port()
    with _running(removal.home, port, WITH_A_SLOW_MOVE, str(files)) as proc:
        removal.confirm(port)
        proc.kill()  # SIGKILL: nothing of it runs any more
        proc.wait(timeout=30)
    assert removal.in_holding() == files
    port = _free_port()
    with _running(removal.home, port):  # and no browser opens
        job = _recovered(port)
        assert (job["state"], job["result"]) == ("done", {"unsettled": []})
        assert len(removal.whole(port)) == files // 2
        assert _api(port, f"/api/libraries/{removal.library}/notices")["notices"] == []


def test_a_start_with_nothing_to_recover_has_no_job(removal: Removal) -> None:
    port = _free_port()
    with _running(removal.home, port):
        assert _api(port, "/api/job")["job"] is None


def _cut_short(removal: Removal, files: int) -> None:
    """As `test_a_killed_move...`, in this process."""

    class Killed(BaseException):
        pass

    real, count = move.move_no_clobber, 0

    def rename(src: Path, dst: Path) -> None:
        nonlocal count
        real(src, dst)
        count += 1
        if count == files:
            raise Killed

    with (
        pytest.MonkeyPatch.context() as patch,
        closing(Catalog(catalog_path())) as catalog,
        pytest.raises(Killed),
    ):
        patch.setattr(move, "move_no_clobber", rename)
        move.confirm_and_move(catalog, removal.plan, 3)


def test_a_move_that_cannot_be_settled_is_shown(removal: Removal) -> None:
    _cut_short(removal, 1)
    for path in (*removal.root.rglob("0.jpg"), *removal.root.rglob("0.cr3")):
        path.unlink()  # by hand: now nobody can tell what to do
    port = _free_port()
    with _running(removal.home, port):
        job = _recovered(port)
        assert (job["state"], job["result"]) == ("done", {"unsettled": removal.photos[:1]})
        [notice] = _api(port, f"/api/libraries/{removal.library}/notices")["notices"]
        assert (notice["kind"], notice["photo_ids"]) == ("waiting", removal.photos[:1])


def test_recovery_waits_for_an_unplugged_drive(removal: Removal) -> None:
    _cut_short(removal, 3)
    away = removal.root.with_name("unplugged")
    removal.root.rename(away)
    port = _free_port()
    with _running(removal.home, port):
        assert _recovered(port)["state"] == "done"
        [notice] = _api(port, f"/api/libraries/{removal.library}/notices")["notices"]
        assert notice["kind"] == "waiting"
    away.rename(removal.root)
    port = _free_port()
    with _running(removal.home, port):
        assert _recovered(port)["result"] == {"unsettled": []}
        assert len(removal.whole(port)) == 1


@pytest.mark.parametrize("fails", ["recover_interrupted", "_interrupted"])
def test_culler_starts_even_if_recovery_fails(
    removal: Removal, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fails: str
) -> None:
    _cut_short(removal, 1)

    def broken(*args: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(routes_jobs, fails, broken)
    port = _free_port()
    answers: list[object] = []

    def ask_and_quit(url: str) -> bool:
        try:
            answers.append(_get(port)[0])
        finally:
            signal.raise_signal(signal.SIGINT)
        return True

    monkeypatch.setattr("webbrowser.open", ask_and_quit)
    assert serve(port, open_browser=True) == 0
    assert answers == [200]
    assert "disk I/O error" in caplog.text


def test_one_library_that_fails_does_not_keep_the_others_waiting(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tried: list[int] = []

    def recover(catalog: Catalog, library_id: int) -> list[int]:
        tried.append(library_id)
        if library_id == 1:
            raise OSError("broken")
        return []

    monkeypatch.setattr(routes_jobs, "recover_interrupted", recover)
    with closing(Catalog(catalog_path())) as catalog:
        control = JobControl(lambda **changes: None)
        with pytest.raises(OSError, match="broken"):
            routes_jobs.recover_work(catalog, [1, 2])(control)
    assert tried == [1, 2]


if sys.platform != "win32":

    @pytest.mark.parametrize("again", [False, True], ids=["once", "and again"])
    def test_closing_the_terminal_lets_a_move_finish(removal: Removal, again: bool) -> None:
        port = _free_port()
        with _running(removal.home, port, WITH_A_SLOW_MOVE, "3") as proc:
            assert proc.stdout is not None
            removal.confirm(port)
            proc.send_signal(signal.SIGHUP)
            assert FINISHING in proc.stdout.readline()  # it waits for the move
            if again:
                for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGHUP):
                    proc.send_signal(sig)
                    time.sleep(0.2)
            with pytest.raises(instance.AlreadyRunning):
                instance.acquire(removal.home)
            (removal.home / "go on").touch()
            assert proc.wait(timeout=30) == 0
            assert proc.stdout.read() == ""  # no traceback
        _all_moved(removal)

    def _all_moved(removal: Removal) -> None:
        instance.release(instance.acquire(removal.home))  # the lock is free
        assert not catalog_path().with_name("catalog.sqlite-wal").exists()  # closed properly
        with closing(Catalog(catalog_path())) as catalog:
            [state] = [r[0] for r in catalog.conn.execute("SELECT state FROM batches")]
            held = "SELECT count(*) FROM photos WHERE held_batch_id IS NOT NULL"
            assert (state, catalog.conn.execute(held).fetchone()[0]) == ("held", 3)
        assert (removal.in_holding(), removal.files()) == (6, removal.before)

    def test_a_terminal_that_is_really_gone(removal: Removal) -> None:
        """The system sends SIGHUP, and from then on nothing can be printed."""
        screen, tty = pty.openpty()
        port = _free_port()
        env = {**_env(removal.home), "TEST_TTY": os.ttyname(tty)}
        proc = subprocess.Popen(
            [sys.executable, "-c", WITH_A_SLOW_MOVE, str(port), "3", "terminal"],
            cwd=REPO,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            shown = b""
            while b"Press Ctrl+C to quit." not in shown:
                assert select.select([screen], [], [], 30)[0], f"culler never started: {shown!r}"
                shown += os.read(screen, 1000)
            os.close(tty)
            removal.confirm(port)
            os.close(screen)
            screen = -1
            time.sleep(2)  # long enough for the line that says it is finishing
            assert proc.poll() is None
            (removal.home / "go on").touch()
            assert proc.wait(timeout=30) == 0
        finally:
            with suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=30)
            if screen >= 0:
                os.close(screen)
        _all_moved(removal)

    def test_with_nohup_closing_the_terminal_changes_nothing(removal: Removal) -> None:
        port = _free_port()
        with _running(removal.home, port, WITH_A_SLOW_MOVE, "3", "nohup") as proc:
            removal.confirm(port)
            for _ in range(3):
                proc.send_signal(signal.SIGHUP)
                time.sleep(0.3)
            assert proc.poll() is None
            (removal.home / "go on").touch()
            removal.until(
                lambda: _api(port, "/api/job")["job"]["state"] == "done", "the move to finish"
            )
            assert len(removal.whole(port)) == 3
            proc.send_signal(signal.SIGHUP)
            time.sleep(0.3)
            assert _get(port)[0] == 200
            proc.send_signal(signal.SIGTERM)  # this one still works
            assert proc.wait(timeout=30) == 0

    def test_sighup_while_starting_is_quiet(
        home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def closed(*args: object) -> None:
            signal.raise_signal(signal.SIGHUP)

        before = signal.getsignal(signal.SIGHUP)
        monkeypatch.setattr(run, "create_app", closed)
        assert serve(_free_port(), open_browser=False) == 0
        assert signal.getsignal(signal.SIGHUP) == before
        assert capsys.readouterr() == ("", "")
        assert not instance.is_held(home)
