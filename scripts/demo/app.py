"""A real `culler` for the demo, kept away from the user's photos and data (Ruling D9).

Everything it touches is in fresh folders under the temp dir: the library, `CULLER_HOME`, and
the child's `HOME`/`USERPROFILE`. An inherited `CULLER_HOME` is ignored. `assert_temp` is
checked before anything is written or started.
"""

from __future__ import annotations

import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from scripts.demo import DemoError
from scripts.demo.manifest import ROOT

CULLER_HOME = "culler home"
CHILD_HOME = "home"
TOKEN_HEADER = "X-Culler-Token"
START_S = 60
SCAN_S = 30 * 60
_RUNNING = re.compile(r"Culler is running at (http://127\.0\.0\.1:\d+)\. Press Ctrl\+C to quit\.")
_TOKEN = re.compile(r'<meta name="culler-token" content="([\w-]+)">')


class NotTemp(DemoError):
    """A path the demo would write to, or hand to `culler`, isn't a folder in the temp dir."""


def _temp() -> Path:
    return Path(tempfile.gettempdir()).resolve()


_EXTRA_TEMPS: list[Path] = []


@contextmanager
def also_temp(path: Path) -> Iterator[None]:
    """For the length of the block, `path` (/tmp or /private/tmp, or the system temp dir) is a
    temp dir the guard accepts beside the real one. Nothing else, and nothing near home."""
    if not path.is_absolute():
        raise NotTemp(f"{path} is not an absolute path")
    resolved = path.resolve()
    allowed = {Path("/tmp").resolve(), Path("/private/tmp").resolve(), _temp()}
    if resolved not in allowed:
        raise NotTemp(f"{path} is not a temp folder (only /tmp and the system temp dir)")
    home = Path.home().resolve()
    if home == resolved or home.is_relative_to(resolved) or resolved.is_relative_to(home):
        raise NotTemp(f"{path} is the home folder, holds it or is inside it")
    _EXTRA_TEMPS.append(resolved)
    try:
        yield
    finally:
        _EXTRA_TEMPS.remove(resolved)


def assert_temp(path: Path) -> None:
    """Refuse anything but a folder inside the temp dir (not the temp dir itself), and refuse
    everything when the temp dir holds the home folder (a `TMPDIR` pointing somewhere odd)."""
    temp = _temp()
    if not path.is_absolute():
        raise NotTemp(f"{path} is not an absolute path")
    resolved = path.resolve()
    home = Path.home().resolve()
    if home == temp or home.is_relative_to(temp):
        raise NotTemp(f"the temp dir {temp} holds the home folder; set TMPDIR to a temp folder")
    for root in (temp, *_EXTRA_TEMPS):
        if resolved != root and resolved.is_relative_to(root):
            return
    raise NotTemp(f"{path} is not a folder inside the temp dir {temp}")


def child_env(home: Path) -> dict[str, str]:
    """The environment for the child `culler`: `home` is a fresh work folder in the temp dir;
    `CULLER_HOME` is its "culler home", and every home or app-data variable its "home"."""
    assert_temp(home)
    data = home / CULLER_HOME
    user = home / CHILD_HOME
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("CULLER_")}
    env.update(
        {
            "CULLER_HOME": str(data),
            "HOME": str(user),
            "USERPROFILE": str(user),
            "APPDATA": str(user / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(user / "AppData" / "Local"),
            "XDG_DATA_HOME": str(user / ".local" / "share"),
            "XDG_CACHE_HOME": str(user / ".cache"),
            "XDG_CONFIG_HOME": str(user / ".config"),
            "PYTHONIOENCODING": "utf-8",
        }
    )
    return env


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stop(proc: subprocess.Popen[str]) -> None:
    with suppress(OSError):
        if sys.platform == "win32":
            proc.terminate()
        else:
            os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        with suppress(OSError):
            if sys.platform == "win32":
                proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=30)


@contextmanager
def running_culler(work: Path) -> Iterator[str]:
    """A real `culler` with its data in `work` (a fresh temp folder); yields its address once it
    says it is running. Always stopped at the end."""
    env = child_env(work)
    for key in ("CULLER_HOME", "HOME"):
        Path(env[key]).mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "culler.cli", "--no-browser", "--port", str(_free_port())]
    proc = subprocess.Popen(
        command,
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        start_new_session=sys.platform != "win32",  # its workers are stopped with it
    )
    lines: queue.Queue[str] = queue.Queue()
    log: list[str] = []

    def drain() -> None:  # keep reading, or a full pipe would stall culler
        assert proc.stdout is not None
        for line in proc.stdout:
            log.append(line)
            lines.put(line)

    threading.Thread(target=drain, daemon=True).start()
    try:
        deadline = time.monotonic() + START_S
        address = None
        while address is None:
            try:
                line = lines.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                raise RuntimeError("culler never said it was running:\n" + "".join(log)) from None
            if (found := _RUNNING.search(line)) is not None:
                address = found[1]
        yield address
    finally:
        _stop(proc)


def _call(address: str, method: str, path: str, token: str | None = None, body: Any = None) -> Any:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(address + path, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if token is not None:
        request.add_header(TOKEN_HEADER, token)
    with urllib.request.urlopen(request, timeout=60) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw) if raw.lstrip().startswith(("{", "[")) else raw


def get(address: str, path: str) -> Any:
    return _call(address, "GET", path)


def _token(address: str) -> str:
    found = _TOKEN.search(str(get(address, "/")))
    if found is None:
        raise RuntimeError("culler's page has no token")
    return found[1]


def post(address: str, path: str, body: Any) -> Any:
    """A POST with the page's token, as the page sends it (marks, for the stills)."""
    return _call(address, "POST", path, _token(address), body)


def scan(address: str, library: Path) -> int:
    """Add `library` and scan it; returns the library id once the job has ended well."""
    assert_temp(library)
    token = _token(address)
    library_id = int(_call(address, "POST", "/api/libraries", token, {"path": str(library)})["id"])
    try:
        job = _call(address, "POST", f"/api/libraries/{library_id}/update", token, {})
    except urllib.error.HTTPError as exc:
        if exc.code != 409:
            raise
        job = get(address, "/api/job")["job"]  # one had started already
    job_id = int(job["id"])
    deadline = time.monotonic() + SCAN_S
    while True:
        now = get(address, "/api/job")["job"]
        if (
            now is not None
            and int(now["id"]) == job_id
            and now["state"]
            not in (
                "running",
                "stopping",
            )
        ):
            if now["state"] != "done":
                raise RuntimeError(f"the scan ended {now['state']}: {now.get('error')}")
            return library_id
        if time.monotonic() > deadline:
            raise RuntimeError(f"the scan took longer than {SCAN_S} s")
        time.sleep(0.5)


def pages(address: str, path: str, key: str) -> list[Any]:
    """Every item of a paged list (`/piles`, `/copies`, `/soft`)."""
    items: list[Any] = []
    after: int | None = None
    while True:
        query = "?limit=100" + ("" if after is None else f"&after={after}")
        page = get(address, path + query)
        items += page[key]
        after = page.get("next")
        if after is None:
            return items
