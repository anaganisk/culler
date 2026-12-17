"""End to end: a real `culler` process driven over HTTP, from an empty catalog to files put back.

The stand-in for the Trash doesn't reach child processes, so nothing here may ever empty the
Holding area. `Page.ask` refuses to.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import signal
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest

from culler import instance
from culler.safety.checks import HOLDING_DIR
from culler.server.guard import OLD_PAGE, TOKEN_HEADER
from tests.fixtures import assert_in_temp
from tests.fixtures.images import Exif, encode_jpeg, fake_raw, gaussian_blur, scene, shift
from tests.fixtures.xmp import xmp_sidecar
from tests.test_server_run import _free_port, _running, _token

PICK = "IMG_0002.JPG"
MARKS = {"IMG_0001.JPG": "set_aside", PICK: "keep", "IMG_0003.JPG": "set_aside", "Zoë.jpg": "none"}
LEAVING = {
    "trip one/IMG_0001.JPG",
    "trip one/IMG_0001.CR3",
    "trip one/IMG_0001.xmp",
    "trip one/IMG_0003.JPG",
    "trip one/IMG_0003.CR3",
}

Files = dict[str, tuple[int, int, bytes]]  # path -> size, modified time, hash


def _build(root: Path) -> None:
    """A burst of three RAW+JPEG photos whose second frame is the sharp one, and a photo of
    something else."""
    assert_in_temp(root)
    trip = root / "trip one"
    trip.mkdir(parents=True)
    for n in (1, 2, 3):
        taken = Exif("Canon", "EOS R6", f"2024:06:01 10:00:0{n}")
        frame = shift(scene(7), n, 0)
        image = frame if n == 2 else gaussian_blur(frame, 2)
        (trip / f"IMG_000{n}.JPG").write_bytes(encode_jpeg(image, exif=taken))
        (trip / f"IMG_000{n}.CR3").write_bytes(fake_raw("cr3", seed=n))
    (trip / "IMG_0001.xmp").write_text(xmp_sidecar(rating=2), encoding="utf-8")
    (root / "Zoë.jpg").write_bytes(encode_jpeg(scene(99)))


def _files(root: Path) -> Files:
    """Every file under `root`, the Holding area's included."""
    return {
        p.relative_to(root).as_posix(): (
            p.stat().st_size,
            p.stat().st_mtime_ns,
            hashlib.blake2b(p.read_bytes()).digest(),
        )
        for p in root.rglob("*")
        if p.is_file()
    }


def _empties(path: str) -> bool:
    """Whether the server would take this for the empty route, however it is written."""
    return "empty" in unquote(urlsplit(path).path).casefold().split("/")


@pytest.mark.parametrize("end", ["empty", "empty/", "empty?x=1", "empty#x", "%65mpty", "empty/?"])
def test_the_guard_for_the_trash(end: str) -> None:
    assert _empties(f"/api/batches/1/{end}")
    assert not _empties("/api/batches/1/put-back?then=/empty")


class Page:
    """Talks to a running Culler as its page does, with the token from `/`."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.token = _token(port)

    def ask(
        self, method: str, path: str, body: object = None, *, token: bool = True
    ) -> tuple[int, Any]:
        assert not _empties(path), "this process would use the real Trash"
        headers = {"Content-Type": "application/json"}
        if token:
            headers[TOKEN_HEADER] = self.token
        data = None if body is None else json.dumps(body)
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)) as conn:
            conn.request(method, path, data, headers)
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())

    def get(self, path: str) -> Any:
        status, answer = self.ask("GET", path)
        assert status == 200, answer
        return answer

    def job(self, path: str, body: object = None) -> Any:
        """Start a job and wait for it. Returns its result."""
        status, started = self.ask("POST", path, body)
        assert status == 202, started
        deadline = time.monotonic() + 120
        while (job := self.get("/api/job")["job"])["state"] == "running":
            assert time.monotonic() < deadline, f"gave up waiting for {job}"
            time.sleep(0.02)
        assert (job["id"], job["state"], job["error"]) == (started["id"], "done", None)
        return job["result"]

    def marks(self, library: int) -> dict[str, str]:
        photos = self.get(f"/api/libraries/{library}/photos")["photos"]
        return {p["name"]: p["mark"] for p in photos}


def _quit(proc: subprocess.Popen[str], home: Path) -> None:
    """Quit Culler, and wait until its data folder is free."""
    if sys.platform == "win32":  # no Ctrl+C for one child there, so it ends as in a crash
        proc.kill()
        proc.wait(timeout=30)
    else:
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=30) == 0
        assert proc.stdout is not None
        assert proc.stdout.read() == ""  # no traceback
    deadline = time.monotonic() + 30
    while True:
        try:
            instance.release(instance.acquire(home))
            return
        except instance.AlreadyRunning:
            assert time.monotonic() < deadline, "culler never let go of its data folder"
            time.sleep(0.02)


def test_from_a_new_library_to_put_back_and_a_restart(tmp_path: Path) -> None:
    home, root = tmp_path / "culler home", tmp_path / "My Phötos"
    assert_in_temp(home)
    _build(root)
    before = _files(root)
    assert before.keys() > LEAVING

    port = _free_port()
    with _running(home, port) as proc:
        page = Page(port)
        status, added = page.ask("POST", "/api/libraries", {"path": str(root)})
        assert status == 201, added
        library = added["id"]
        here = f"/api/libraries/{library}"

        updated = page.job(f"{here}/update")
        assert updated["scan"]["new"] == len(before)
        assert page.marks(library) == dict.fromkeys(MARKS, "none")

        [pile] = page.get(f"{here}/piles")["piles"]
        names = {p["id"]: p["name"] for p in pile["photos"]}
        pick = pile["pick_photo_id"]
        assert (pile["kind"], names[pick]) == ("burst", PICK)
        others = sorted(names.keys() - {pick})

        seen = {"pick_photo_id": pick, "photo_ids": list(names)}
        status, kept = page.ask("POST", f"/api/piles/{pile['id']}/keep-pick", seen)
        assert (status, kept["kept"], sorted(kept["set_aside"])) == (200, [pick], others)

        status, plan = page.ask("POST", f"{here}/plan", {"photo_ids": None})
        assert (status, plan["photo_count"], plan["blocked"]) == (200, 2, [])
        assert {f["rel_path"] for p in plan["photos"] for f in p["files"]} == LEAVING

        confirm, count = f"/api/plans/{plan['id']}/confirm", {"typed_count": 2}
        status, refused = page.ask("POST", confirm, count, token=False)
        assert (status, refused) == (403, {"error": {"code": "old_page", "message": OLD_PAGE}})
        assert page.get("/api/job")["job"]["kind"] == "update"  # no new job
        assert _files(root) == before  # neither looking, deciding nor planning moves anything

        moved = page.job(confirm, count)
        assert (sorted(moved["moved"]), moved["skipped"]) == (others, [])
        [batch] = page.get(f"{here}/holding")["batches"]
        assert (batch["id"], batch["photo_count"]) == (moved["batch_id"], 2)
        [folder] = (root / HOLDING_DIR).iterdir()
        held = f"{HOLDING_DIR}/{folder.name}/"
        assert _files(root) == {(held if r in LEAVING else "") + r: f for r, f in before.items()}

        back = page.job(f"/api/batches/{batch['id']}/put-back", {"photo_ids": None})
        assert (sorted(back["restored"]), back["not_restored"]) == (others, [])
        assert _files(root) == before
        assert page.get(f"{here}/holding") == {"batches": []}
        assert page.marks(library) == MARKS
        _quit(proc, home)

    port = _free_port()
    with _running(home, port):
        page = Page(port)
        [row] = page.get("/api/libraries")["libraries"]
        assert (row["id"], row["root"], row["held"]) == (library, str(root), 0)
        assert page.marks(library) == MARKS
    assert _files(root) == before
