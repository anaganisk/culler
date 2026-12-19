"""Making previews: what is shown, who waits, and what happens when Culler can't."""

from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from culler.analyze.cache import cache_dir
from culler.analyze.decode import Decoded, decode
from culler.analyze.full import full_source
from culler.server.context import ServerContext
from culler.server.previews import PreviewQueue
from tests import test_safety_plan as tsp
from tests.fixtures import assert_in_temp
from tests.server_client import client, make_ctx
from tests.test_safety_move import symlink_or_skip
from tests.test_safety_plan import Lib

prepared = tsp.prepared
lib = tsp.lib

BUSY = "Culler is still preparing pictures. Try again in a moment."
NO_ACCESS = "Culler isn't allowed to read a file."
NO_PICTURE = "Culler has no picture of this photo."
CACHE_FULL = "Culler can't save pictures in its data folder. Check that the disk isn't full."


def _until(ready: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 30
    while not ready():
        assert time.monotonic() < deadline, f"gave up waiting for {what}"
        time.sleep(0.005)


class Decoder:
    """Stands in for the decoder: notes each photo, and waits for `go` before doing it."""

    def __init__(self) -> None:
        self.go = threading.Event()
        self.paths: list[Path] = []

    def __call__(self, path: Path, role: str, edge: int, **options: bool) -> Decoded:
        self.paths.append(path)
        assert self.go.wait(60)
        return decode(path, role, edge, **options)


@pytest.fixture
def decoder(monkeypatch: pytest.MonkeyPatch) -> Iterator[Decoder]:
    fake = Decoder()
    monkeypatch.setattr("culler.analyze.preview.decode", fake)
    yield fake
    fake.go.set()


@pytest.fixture
def full_decoder(monkeypatch: pytest.MonkeyPatch) -> Iterator[Decoder]:
    """The same, for full-size pictures."""
    fake = Decoder()
    monkeypatch.setattr("culler.analyze.full.decode", fake)
    yield fake
    fake.go.set()


@contextmanager
def _asking(decoder: Decoder, threads: int) -> Iterator[ThreadPoolExecutor]:
    """Threads to ask with. If the test fails, the decoder goes on, so that they can end."""
    with ThreadPoolExecutor(threads) as pool:
        try:
            yield pool
        finally:
            decoder.go.set()


@pytest.fixture
def ctx(lib: Lib, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ServerContext:
    """Its own library, and a cache with nothing in it."""
    assert_in_temp(lib.root)
    monkeypatch.setenv("CULLER_HOME", str(tmp_path / "culler home"))
    ctx = make_ctx(lib.cat)
    ctx.previews = PreviewQueue(patience=60)  # no test hurries because a machine is slow
    return ctx


def _refused(response: Any, status: int, code: str, message: str | None = None) -> None:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == code
    assert message in (None, error["message"])


def _url(lib: Lib, rel: str) -> str:
    return f"/api/photos/{lib.photo_of(rel)}/preview"


_JPEG = "paths/with spaces/My Photo 01.jpg"  # passed on as it is, never queued


def _full_url(lib: Lib, rel: str) -> str:
    return f"/api/photos/{lib.photo_of(rel)}/full"


def _frames(lib: Lib) -> list[str]:
    return [frame for burst in lib.m.bursts for frame in burst.frames]


# --- Waiting (R14) -------------------------------------------------------------------------


def test_many_previews_never_hold_up_the_rest(
    ctx: ServerContext, lib: Lib, decoder: Decoder
) -> None:
    urls = [_url(lib, rel) for rel in _frames(lib)]
    cached = urls.pop()
    decoder.go.set()
    with client(ctx) as http, _asking(decoder, 60) as pool:  # `with`: one set of threads
        assert http.get(cached).status_code == 200
        decoder.go.clear()
        decoder.paths.clear()
        asked = [pool.submit(http.get, urls[i % len(urls)]) for i in range(50)]
        for path in ("/api/status", "/api/libraries", cached):
            assert pool.submit(http.get, path).result(timeout=20).status_code == 200
        _until(lambda: sum(f.done() for f in asked) == 44, "44 refusals")
        assert len(decoder.paths) == 2
        decoder.go.set()
        answers = [f.result(timeout=60) for f in asked]
    assert Counter(a.status_code for a in answers) == {200: 6, 503: 44}
    _refused(next(a for a in answers if a.status_code == 503), 503, "busy_pictures", BUSY)


def test_a_preview_waits_only_so_long(ctx: ServerContext, lib: Lib, decoder: Decoder) -> None:
    assert PreviewQueue().patience == 5
    ctx.previews = PreviewQueue(patience=0.1)
    http = client(ctx)
    first, second, third = (_url(lib, rel) for rel in _frames(lib)[:3])
    with _asking(decoder, 2) as pool:
        working = [pool.submit(http.get, url) for url in (first, second)]
        _until(lambda: len(decoder.paths) == 2, "both to decode")
        _refused(http.get(third), 503, "busy_pictures", BUSY)
        decoder.go.set()
        assert [f.result(timeout=30).status_code for f in working] == [200, 200]
    assert http.get(third).status_code == 200


def test_quitting_sends_the_queue_away(ctx: ServerContext, lib: Lib, decoder: Decoder) -> None:
    http = client(ctx)
    urls = [_url(lib, rel) for rel in _frames(lib)[:7]]
    with _asking(decoder, 6) as pool:
        asked: list[Future[Any]] = [pool.submit(http.get, url) for url in urls[:6]]
        _until(lambda: len(decoder.paths) == 2, "both to decode")
        _until(lambda: ctx.previews.waiting == 4, "the rest to wait")
        ctx.previews.close()
        _until(lambda: sum(f.done() for f in asked) == 4, "the queue to leave")
        _refused(http.get(urls[6]), 503, "busy_pictures", BUSY)
        decoder.go.set()
        assert Counter(f.result(timeout=30).status_code for f in asked) == {200: 2, 503: 4}
    assert len(decoder.paths) == 2


def _made(lib: Lib, count: int) -> list[str]:
    """Addresses of full-size pictures that must be made (RAWs without a JPEG), `count` of
    them, the same photo more than once if need be: each request takes its own turn."""
    rels = lib.m.raw_only
    return [_full_url(lib, rels[i % len(rels)]) for i in range(count)]


def _passed_on(http: Any, lib: Lib) -> None:
    answer = http.get(_full_url(lib, _JPEG))
    assert answer.status_code == 200, answer.text
    assert answer.content == lib.path(_JPEG).read_bytes()


def test_full_waits_its_turn(ctx: ServerContext, lib: Lib, full_decoder: Decoder) -> None:
    http = client(ctx)
    urls = _made(lib, 7)
    with _asking(full_decoder, 6) as pool:
        asked = [pool.submit(http.get, url) for url in urls[:6]]
        _until(lambda: len(full_decoder.paths) == 2, "two to decode")
        _until(lambda: ctx.previews.waiting == 4, "four to wait")
        _refused(http.get(urls[6]), 503, "busy_pictures", BUSY)
        _passed_on(http, lib)  # never held up by the queue
        assert len(full_decoder.paths) == 2
        full_decoder.go.set()
        answers = [f.result(timeout=60) for f in asked]
    assert [a.status_code for a in answers] == [200] * 6
    assert all(a.headers["content-type"] == "image/jpeg" for a in answers)


def test_a_full_picture_cant_be_saved(
    ctx: ServerContext, lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = _full_url(lib, lib.m.raw_only[0])
    cache_dir().parent.mkdir(parents=True)
    cache_dir().write_bytes(b"a file where the folder should be")
    _refused(client(ctx).get(url), 503, "cache_full", CACHE_FULL)
    cache_dir().unlink()

    def full(*args: object, **options: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr("culler.analyze.full.write_jpeg", full)
        _refused(client(ctx).get(url), 503, "cache_full", CACHE_FULL)
    assert client(ctx).get(url).status_code == 200


def test_quitting_sends_full_pictures_away(
    ctx: ServerContext, lib: Lib, full_decoder: Decoder
) -> None:
    http = client(ctx)
    urls = _made(lib, 7)
    with _asking(full_decoder, 6) as pool:
        asked: list[Future[Any]] = [pool.submit(http.get, url) for url in urls[:6]]
        _until(lambda: len(full_decoder.paths) == 2, "both to decode")
        _until(lambda: ctx.previews.waiting == 4, "the rest to wait")
        ctx.previews.close()
        _until(lambda: sum(f.done() for f in asked) == 4, "the queue to leave")
        _refused(http.get(urls[6]), 503, "busy_pictures", BUSY)
        full_decoder.go.set()
        assert Counter(f.result(timeout=30).status_code for f in asked) == {200: 2, 503: 4}
    assert len(full_decoder.paths) == 2


# --- Only the photo itself is shown --------------------------------------------------------


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("what", ["file", "folder"])
def test_a_link_is_never_followed(
    ctx: ServerContext, lib: Lib, tmp_path: Path, what: str, cached: bool
) -> None:
    """Also when the file behind the link is the very same one, so its preview is cached."""
    rel = "paths/with spaces/My Photo 01.jpg"
    url, path = _url(lib, rel), lib.path(rel)
    http = client(ctx)
    if cached:
        assert http.get(url).status_code == 200
    moved = path if what == "file" else path.parent
    outside = tmp_path / "outside" / moved.name
    outside.parent.mkdir()
    moved.rename(outside)
    symlink_or_skip(moved, outside, is_dir=what == "folder")
    assert path.read_bytes()
    _refused(http.get(url), 404, "no_picture")


def test_a_jpeg_replaced_after_its_check(
    ctx: ServerContext, lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Swapped between the check and the open (on Windows nothing else catches a link put
    there): 404, and the new file is never sent."""
    path = lib.path(_JPEG)

    def then_replaced(*args: Any) -> Any:
        found = full_source(*args)
        other = path.with_name("other.jpg")
        shutil.copy2(lib.path(lib.m.rotated[0]), other)
        other.replace(path)
        return found

    monkeypatch.setattr("culler.server.routes_read.full_source", then_replaced)
    _refused(client(ctx).get(_full_url(lib, _JPEG)), 404, "no_picture", NO_PICTURE)


def test_a_pipe_is_never_opened(ctx: ServerContext, lib: Lib) -> None:
    """Opening one waits for a writer, for ever."""
    if sys.platform == "win32":
        pytest.skip("no named pipes in folders here")
    rel = _frames(lib)[0]
    lib.path(rel).unlink()
    os.mkfifo(lib.path(rel))
    http = client(ctx)
    with ThreadPoolExecutor(1) as pool:
        asked = pool.submit(http.get, _url(lib, rel))
        try:
            _refused(asked.result(timeout=10), 404, "no_picture")
        finally:
            if not asked.done():  # let the stuck thread go
                os.close(os.open(lib.path(rel), os.O_RDWR | os.O_NONBLOCK))


def test_a_photo_held_while_its_preview_waits(
    ctx: ServerContext, lib: Lib, decoder: Decoder
) -> None:
    http = client(ctx)
    *busy, rel = _frames(lib)[:3]
    with _asking(decoder, 3) as pool:
        working = [pool.submit(http.get, _url(lib, r)) for r in busy]
        _until(lambda: len(decoder.paths) == 2, "both to decode")
        asked = pool.submit(http.get, _url(lib, rel))
        _until(lambda: ctx.previews.waiting == 1, "the third to wait")
        lib.hold(lib.photo_of(rel))  # and something else is at its old place by now
        shutil.copy2(lib.path(lib.m.rotated[0]), lib.path(rel))
        decoder.go.set()
        _refused(asked.result(timeout=30), 404, "no_picture")
        assert [f.result(timeout=30).status_code for f in working] == [200, 200]
    assert len(decoder.paths) == 2


# --- What can go wrong ---------------------------------------------------------------------


def test_missing_and_off_limits_are_told_apart(ctx: ServerContext, lib: Lib) -> None:
    http = client(ctx)
    gone, locked, inside = _frames(lib)[0], lib.m.rotated[0], lib.m.no_exif[0]
    lib.path(gone).unlink()
    _refused(http.get(_url(lib, gone)), 404, "no_picture")
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("nothing is off limits here")
    lib.path(locked).chmod(0)
    _refused(http.get(_url(lib, locked)), 422, "unreadable", NO_ACCESS)
    folder = lib.path(inside).parent
    folder.chmod(0)
    try:
        _refused(http.get(_url(lib, inside)), 422, "unreadable", NO_ACCESS)
    finally:
        folder.chmod(0o700)


def test_a_drive_that_fails_to_read(
    ctx: ServerContext, lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(path: Path) -> bytes:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr("culler.analyze.preview.quick_hash", fails)
    _refused(client(ctx).get(_url(lib, _frames(lib)[0])), 422, "unreadable")


def test_a_cache_that_cant_be_written(
    ctx: ServerContext, lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = _url(lib, _frames(lib)[0])
    cache_dir().parent.mkdir(parents=True)
    cache_dir().write_bytes(b"a file where the folder should be")
    _refused(client(ctx).get(url), 503, "cache_full", CACHE_FULL)
    cache_dir().unlink()

    def full(*args: object, **options: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr("culler.analyze.preview.write_jpeg", full)
        _refused(client(ctx).get(url), 503, "cache_full", CACHE_FULL)
    assert client(ctx).get(url).status_code == 200


def test_the_same_preview_twice_at_once(
    ctx: ServerContext, lib: Lib, decoder: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses to replace a file that is open. So a preview is written only once."""
    real = Path.replace
    written: list[Path] = []

    def replace(self: Path, target: Path) -> Path:
        written.append(Path(target))
        if len(written) > 1:
            raise PermissionError(13, "Access is denied")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    http = client(ctx)
    url = _url(lib, _frames(lib)[0])
    with _asking(decoder, 2) as pool:
        asked = [pool.submit(http.get, url) for _ in range(2)]
        _until(lambda: len(decoder.paths) == 2, "both to decode")
        decoder.go.set()
        answers = [f.result(timeout=30) for f in asked]
    assert [a.status_code for a in answers] == [200, 200]
    assert answers[0].content == answers[1].content
