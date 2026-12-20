from __future__ import annotations

import errno
import hashlib
import shutil
import socket
import threading
from collections import namedtuple
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from culler import __version__
from culler.ai import download as dl
from culler.ai.download import check_url, download
from culler.ai.models import (
    DINOV2_SMALL,
    ChecksumMismatch,
    DiskFull,
    DownloadError,
    DownloadStopped,
    ModelSpec,
    Offline,
    model_path,
    part_path,
    status,
)
from tests.model_server import ModelServer, serve_bytes, serve_garbage

PAYLOAD = np.random.default_rng(2).bytes(3 * 1024 * 1024)
CHUNK = 64 * 1024


def spec_for(server: ModelServer, payload: bytes = PAYLOAD, **changes: Any) -> ModelSpec:
    fields: dict[str, Any] = {
        "url": server.url,
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    fields.update(changes)
    return replace(DINOV2_SMALL, **fields)


@pytest.fixture(autouse=True)
def direct_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """The local server is reached directly, whatever proxy the machine is set up with."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


def fetch(spec: ModelSpec, home: Path, **kwargs: Any) -> Path:
    kwargs.setdefault("stop", threading.Event())
    kwargs.setdefault("progress", lambda done, total: None)
    kwargs.setdefault("chunk", CHUNK)
    return download(spec, home, **kwargs)


def test_download_writes_verifies_and_replaces(home: Path) -> None:
    calls: list[tuple[int, int]] = []
    with serve_bytes(PAYLOAD) as server:
        spec = spec_for(server)
        path = fetch(spec, home, progress=lambda d, t: calls.append((d, t)))
    assert path == model_path(home, spec)
    assert path.read_bytes() == PAYLOAD
    assert not part_path(home, spec).exists()
    assert calls[-1] == (spec.size, spec.size)
    assert status(home, spec).state == "ready"
    assert server.requests[0]["User-Agent"] == f"culler/{__version__}"


def test_download_into_a_unicode_home(tmp_path: Path) -> None:
    home = tmp_path / "Culler Höme"
    with serve_bytes(PAYLOAD) as server:
        spec = spec_for(server)
        path = fetch(spec, home)
    assert path.read_bytes() == PAYLOAD
    assert path.parent == home / "models"


def test_dropped_connection_keeps_the_part_then_resumes(home: Path) -> None:
    with serve_bytes(PAYLOAD, cut_after=1_000_000) as server:
        spec = spec_for(server)
        with pytest.raises(DownloadError, match="connection dropped"):
            fetch(spec, home)
        partial = part_path(home, spec).stat().st_size
        assert partial >= 1_000_000 - CHUNK
        path = fetch(spec, home)
    assert path.read_bytes() == PAYLOAD
    assert server.requests[-1]["Range"] == f"bytes={partial}-"
    assert not part_path(home, spec).exists()


def test_server_without_range_restarts_from_zero(home: Path) -> None:
    with serve_bytes(PAYLOAD, ranges=False) as server:
        spec = spec_for(server)
        part = part_path(home, spec)
        part.parent.mkdir(parents=True)
        part.write_bytes(PAYLOAD[:1_000_000])
        path = fetch(spec, home)
    assert path.read_bytes() == PAYLOAD
    assert path.stat().st_size == len(PAYLOAD)


def test_resume_follows_a_redirect_with_range(home: Path) -> None:
    with serve_bytes(PAYLOAD, redirect=True) as server:
        spec = spec_for(server)
        part = part_path(home, spec)
        part.parent.mkdir(parents=True)
        part.write_bytes(PAYLOAD[:1_000_000])
        path = fetch(spec, home)
    assert path.read_bytes() == PAYLOAD
    assert [r[":path"] for r in server.requests] == ["/start", "/file"]
    assert server.requests[1]["Range"] == "bytes=1000000-"


def test_wrong_sha_deletes_the_part(home: Path) -> None:
    with serve_bytes(PAYLOAD) as server:
        spec = spec_for(server, sha256="0" * 64)
        with pytest.raises(ChecksumMismatch, match="checksum doesn't match"):
            fetch(spec, home)
    assert not part_path(home, spec).exists()
    assert not model_path(home, spec).exists()


def test_wrong_total_is_refused(home: Path) -> None:
    with serve_bytes(PAYLOAD) as server:
        spec = spec_for(server, size=len(PAYLOAD) + 1)
        with pytest.raises(DownloadError) as info:
            fetch(spec, home)
    assert str(len(PAYLOAD)) in str(info.value)
    assert str(len(PAYLOAD) + 1) in str(info.value)
    assert not part_path(home, spec).exists()


def test_416_restarts_once(home: Path) -> None:
    with serve_bytes(PAYLOAD, status=416) as server:
        spec = spec_for(server)
        part = part_path(home, spec)
        part.parent.mkdir(parents=True)
        part.write_bytes(b"\x07" * (len(PAYLOAD) - 1))
        path = fetch(spec, home)
    assert path.read_bytes() == PAYLOAD
    assert len(server.requests) == 2
    assert "Range" in server.requests[0]
    assert "Range" not in server.requests[1]


def test_stop_mid_way_keeps_the_part(home: Path) -> None:
    stop = threading.Event()

    def progress(done: int, total: int) -> None:
        if done >= 512 * 1024:
            stop.set()

    with serve_bytes(PAYLOAD, delay=0.01) as server:
        spec = spec_for(server)
        with pytest.raises(
            DownloadStopped, match=r"Stopped\. Download again to go on from 0\.\d MB"
        ):
            fetch(spec, home, stop=stop, progress=progress)
    assert 512 * 1024 <= part_path(home, spec).stat().st_size < len(PAYLOAD)
    assert not model_path(home, spec).exists()


def test_offline_is_plain_words(home: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    spec = replace(DINOV2_SMALL, url=f"http://127.0.0.1:{port}/x")
    with pytest.raises(Offline) as info:
        fetch(spec, home)
    assert str(info.value) == (
        "Culler couldn't reach Hugging Face. Check the connection and try again."
    )


def test_http_error_is_plain_words(home: Path) -> None:
    with serve_bytes(PAYLOAD, status=503) as server:
        spec = spec_for(server)
        with pytest.raises(DownloadError) as info:
            fetch(spec, home)
    assert str(info.value) == "Hugging Face answered 503. Try again later."


def test_disk_full_keeps_the_part(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = namedtuple("usage", "total used free")
    with monkeypatch.context() as mp:
        mp.setattr(shutil, "disk_usage", lambda _p: usage(10**9, 10**9 - 10**6, 10**6))
        with serve_bytes(PAYLOAD) as server:
            spec = spec_for(server)
            with pytest.raises(DiskFull):
                fetch(spec, home)
            assert server.requests == []

    class FullDisk:
        """Wraps the real .part file and fails like a full disk after 1 MB."""

        def __init__(self, inner: Any) -> None:
            self.inner = inner
            self.written = 0

        def write(self, data: bytes) -> int:
            if self.written >= 1_000_000:
                raise OSError(errno.ENOSPC, "No space left on device")
            self.written += len(data)
            return int(self.inner.write(data))

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        def __enter__(self) -> FullDisk:
            return self

        def __exit__(self, *exc: object) -> None:
            self.inner.close()

    real_open = dl._open_part
    monkeypatch.setattr(dl, "_open_part", lambda path, mode: FullDisk(real_open(path, mode)))
    with serve_bytes(PAYLOAD) as server:
        spec = spec_for(server)
        with pytest.raises(DiskFull):
            fetch(spec, home)
    assert part_path(home, spec).stat().st_size >= 1_000_000
    assert not model_path(home, spec).exists()


def test_url_policy(home: Path) -> None:
    for bad in ("http://example.com/x", "ftp://example.com/x", "file:///etc/passwd"):
        with pytest.raises(DownloadError, match="refused a redirect to"):
            check_url(bad)
    check_url("https://huggingface.co/x")
    check_url("http://127.0.0.1:1/x")
    check_url("http://localhost:1/x")
    check_url("http://[::1]:1/x")

    with serve_bytes(PAYLOAD, redirect_to="http://192.0.2.1/") as server:
        spec = spec_for(server)
        with pytest.raises(DownloadError, match=r"refused a redirect to http://192\.0\.2\.1"):
            fetch(spec, home)
    assert [r[":path"] for r in server.requests] == ["/start"]


def test_already_ready_makes_no_request(home: Path) -> None:
    with serve_bytes(PAYLOAD) as server:
        spec = spec_for(server)
        fetch(spec, home)
        count = len(server.requests)
        again = fetch(spec, home)
    assert again == model_path(home, spec)
    assert len(server.requests) == count


def test_garbage_reply_is_plain_words(home: Path) -> None:
    with serve_garbage() as url:
        spec = replace(DINOV2_SMALL, url=url)
        with pytest.raises(Offline):
            fetch(spec, home)
