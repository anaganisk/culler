"""The read API: libraries, folders, photos, piles, copies, soft photos, the Holding area and
notices."""

from __future__ import annotations

import dataclasses
import functools
import getpass
import inspect
import io
import os
import re
import shutil
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import iter_route_contexts
from PIL import Image
from starlette.testclient import TestClient

from culler import __version__
from culler.analyze import runner
from culler.analyze.cache import cache_dir
from culler.analyze.decode import DecodeError
from culler.analyze.full import full_path
from culler.analyze.preview import preview_path
from culler.catalog import marks
from culler.catalog.db import Catalog
from culler.catalog.marks import KEEP, SET_ASIDE, set_flag
from culler.paths import data_dir
from culler.safety.holding import put_back
from culler.safety.move import MOVE_LOCK, confirm_and_move
from culler.safety.notices import notices
from culler.safety.plan import make_plan
from culler.scan.scanner import add_library
from culler.scan.walk import walk
from culler.server import folders
from culler.server.app import create_app
from culler.server.jobs import JobControl
from tests import test_safety_plan as tsp
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest
from tests.server_client import BASE_URL, RUN, client, make_ctx
from tests.test_safety_move import symlink_or_skip
from tests.test_safety_plan import Lib
from tests.test_safety_read_only import snapshot

prepared = tsp.prepared
lib = tsp.lib

NOT_A_FOLDER = "Culler can't find that folder."
NOT_ALLOWED = "Culler keeps its own files there. Choose another folder."
OTHER_APP = "That folder belongs to another app. Choose another folder."
NO_DRIVES = "Culler can't list the drives of this computer. Try again."
NO_ACCESS = "Culler isn't allowed to open that folder."

PHOTO_KEYS = {
    "id", "name", "folder", "mark", "taken_at", "camera", "width", "height", "has_raw",
    "has_thumb", "pile_id", "copy_set_id", "error", "rating",
}  # fmt: skip
PILE_PHOTO_KEYS = {"score", "sharpness", "highlights", "shadows", "note", "line"}
SOFT_KEYS = {"place", "left", "why", "line", "pile_kind", "sharpest"}


class Api:
    """The API of one library, with the checks every answer must pass."""

    def __init__(self, lib: Lib) -> None:
        self.lib = lib
        self.ctx = make_ctx(lib.cat)
        self.http = client(self.ctx)

    def get(self, path: str, **params: object) -> Any:
        response = self.http.get(path, params={k: str(v) for k, v in params.items()})
        assert response.status_code == 200, (path, response.text)
        return response.json()

    def all(self, path: str, items: str, **params: object) -> list[Any]:
        """Every item, a page at a time. Each comes once and the totals never change."""
        out: list[Any] = []
        total = None
        while True:
            page = self.get(f"/api/libraries/{self.lib.lib}/{path}", **params)
            assert total in (None, page["total"])
            total = page["total"]
            assert len(page[items]) <= int(str(params["limit"]))
            out += page[items]
            if page["next"] is None:
                break
            assert page["next"] == page[items][-1]["id"]
            params["after"] = page["next"]
        ids = [item["id"] for item in out]
        assert len(set(ids)) == len(ids) == total
        return out

    def photo(self, rel: str) -> Any:
        return self.get(f"/api/photos/{self.lib.photo_of(rel)}")


@pytest.fixture(scope="module")
def seen(
    prepared: tuple[Path, Path, int],
    synthetic_library: Manifest,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[Api]:
    """An updated copy of the synthetic library, shared: for tests that change nothing."""
    root, catalog, library = prepared
    home = tmp_path_factory.mktemp("read")
    shutil.copy2(catalog, home / "catalog.sqlite")
    cat = Catalog(home / "catalog.sqlite")
    root = root.resolve()
    yield Api(Lib(dataclasses.replace(synthetic_library, root=str(root)), cat, library, root))
    cat.close()


@pytest.fixture
def api(lib: Lib) -> Api:
    """The same on a copy of its own, for tests that change something."""
    assert_in_temp(lib.root)
    return Api(lib)


@pytest.fixture
def empty(catalog: Catalog) -> TestClient:
    return client(make_ctx(catalog))


def _refused(response: Any, status: int, code: str, message: str | None = None) -> None:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == code
    assert error["message"]
    if message is not None:
        assert error["message"] == message


def _until(ready: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 60
    while not ready():
        assert time.monotonic() < deadline, f"gave up waiting for {what}"
        time.sleep(0.005)


def _add(http: TestClient, path: object) -> Any:
    return http.post("/api/libraries", json={"path": str(path)})


# --- No async routes (R12) -----------------------------------------------------------------


def _async_calls(app: FastAPI) -> list[str]:
    """Every async endpoint or dependency of the app, at any depth."""
    found = []

    def look(path: str, call: Any) -> None:
        while isinstance(call, functools.partial):
            call = call.func
        call = inspect.unwrap(call)
        for f in (call, type(call).__call__):  # the second: an object used as a function
            if inspect.iscoroutinefunction(f) or inspect.isasyncgenfunction(f):
                found.append(f"{path}: {getattr(call, '__name__', type(call).__name__)}")
                return

    def walk_dependencies(path: str, dependant: Dependant | None) -> None:
        for d in dependant.dependencies if dependant else ():  # None: not a FastAPI route
            look(path, d.call)
            walk_dependencies(path, d)

    for route in iter_route_contexts(app.routes):
        path = str(route.path)
        look(path, route.endpoint)
        walk_dependencies(path, getattr(route, "dependant", None))
    return found


def test_no_route_or_dependency_is_async(seen: Api) -> None:
    """Quitting waits only for sync work (culler/server/work.py)."""
    app = create_app(seen.ctx)
    paths = {route.path for route in iter_route_contexts(app.routes)}
    assert {"/", "/api/status", "/api/job", "/api/photos/{photo_id}/preview"} <= paths
    assert _async_calls(app) == []


def test_async_routes_are_found() -> None:
    async def one() -> None: ...
    async def two() -> Any:
        yield

    def three(x: None = Depends(two)) -> None: ...

    class Four:
        async def __call__(self) -> None: ...

    app = FastAPI()
    router = APIRouter(prefix="/api", dependencies=[Depends(Four())])
    router.get("/sync")(three)
    router.get("/async")(one)
    app.include_router(router)
    found = [f for f in _async_calls(app) if f.startswith("/api")]
    assert sorted(found) == [
        "/api/async: Four",
        "/api/async: one",
        "/api/sync: Four",
        "/api/sync: two",
    ]


# --- Status and libraries ------------------------------------------------------------------


def test_status(catalog: Catalog) -> None:
    ctx = make_ctx(catalog)
    http = client(ctx)
    assert http.get("/api/status").json() == {"version": __version__, "run": RUN, "job": None}
    assert http.get("/api/job").json() == {"run": RUN, "job": None}
    ctx.jobs.start("update", 1, lambda control: {}, stoppable=False)
    ctx.jobs.shutdown()
    status = http.get("/api/status").json()
    assert status["job"] == http.get("/api/job").json()["job"]
    assert status["job"]["state"] == "done"


def _expected_photos(m: Manifest) -> dict[tuple[str, str], bool]:
    """(folder, main file name) -> has a RAW, for every photo a scan should find."""
    raws = {p.raw for p in m.pairs}
    with_raw = {p.jpeg for p in m.pairs} | set(m.raw_only)
    out = {}
    for rel, entry in m.files.items():
        skipped = any(rel.startswith(d + "/") for d in m.skip_dirs) or rel in m.skip_files
        if entry.kind == "xmp" or skipped or rel in raws:
            continue
        folder, _, name = rel.rpartition("/")
        out[folder, name] = rel in with_raw
    return out


def test_libraries(seen: Api) -> None:
    [row] = seen.get("/api/libraries")["libraries"]
    last_scan = row.pop("last_scan")
    assert abs(last_scan - time.time()) < 3600
    kinds = Counter(r[0] for r in seen.lib.cat.conn.execute("SELECT kind FROM stacks"))
    assert kinds["burst"] >= len(seen.lib.m.bursts)
    # The damaged ones, and the RAWs that are only made-up bytes but have no JPEG.
    kinds_of_trouble = len(seen.lib.m.corrupt)
    assert row == {
        "id": seen.lib.lib,
        "root": str(seen.lib.root),
        "name": seen.lib.root.name,
        "reachable": True,
        "photos": len(_expected_photos(seen.lib.m)),
        "keep": 0,
        "set_aside": 0,
        "set_aside_bytes": 0,
        "held": 0,
        "bursts": kinds["burst"],
        "lookalikes": kinds["lookalikes"],
        "copy_sets": len(seen.lib.m.copy_sets),
        "waiting": 0,
        "sorted": True,
        "unopened": kinds_of_trouble,
        "heic": 0,
        "closed_folders": 0,
    }


def test_library_counts_follow_marks_and_removals(api: Api) -> None:
    photos = api.all("photos", "photos", limit=500)
    keep, aside, gone = photos[0]["id"], photos[1]["id"], photos[2]["id"]
    set_flag(api.lib.cat, [keep], KEEP)
    set_flag(api.lib.cat, [aside, gone], SET_ASIDE)
    api.lib.hold(gone)
    [row] = api.get("/api/libraries")["libraries"]
    counts = (row["photos"], row["keep"], row["set_aside"], row["held"])
    assert counts == (len(photos) - 1, 1, 1, 1)


def test_no_libraries(empty: TestClient) -> None:
    assert empty.get("/api/libraries").json() == {"libraries": []}


# --- Adding a library ----------------------------------------------------------------------


def test_add_a_library(empty: TestClient, tmp_path: Path) -> None:
    root = tmp_path / "Ma bibliothèque 写真"
    root.mkdir()
    first = _add(empty, root)
    assert first.status_code == 201
    library = first.json()["id"]
    assert first.json() == {"id": library}
    again = [root, f"{root}{os.sep}", root / ".." / root.name]
    for path in again:
        response = _add(empty, path)
        assert (response.status_code, response.json()) == (200, {"id": library})
    [row] = empty.get("/api/libraries").json()["libraries"]
    assert (row["root"], row["name"]) == (str(root.resolve()), root.name)
    assert (row["photos"], row["last_scan"]) == (0, None)
    assert list(root.iterdir()) == []


def test_add_needs_an_absolute_folder_that_exists(
    empty: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Photos").mkdir()
    file = tmp_path / "a.jpg"
    file.write_bytes(b"x")
    long = tmp_path / ("x" * 5000)
    for path in ("Photos", "", ".", "~", tmp_path / "nope", file, long, f"{tmp_path}\0x"):
        _refused(_add(empty, path), 422, "not_a_folder", NOT_A_FOLDER)
    body = b'{"path": "/\\ud800"}'
    response = empty.post(
        "/api/libraries", content=body, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert empty.get("/api/libraries").json() == {"libraries": []}


@pytest.mark.parametrize("body", [{}, {"path": 1}, {"path": None}, {"path": "/x", "y": 1}, []])
def test_add_is_strict(empty: TestClient, body: object) -> None:
    _refused(empty.post("/api/libraries", json=body), 422, "invalid")


def test_overlapping_libraries_are_refused(empty: TestClient, tmp_path: Path) -> None:
    root = tmp_path / "Photos"
    (root / "2024" / "June").mkdir(parents=True)
    for sibling in ("Photos2", "Phot", "Photos 2024"):
        (tmp_path / sibling).mkdir()
    assert _add(empty, root).status_code == 201
    message = f"That folder overlaps {root.resolve()}, which is already in Culler."
    for path in (tmp_path, root / "2024", root / "2024" / "June", f"{root / '2024'}{os.sep}"):
        _refused(_add(empty, path), 409, "overlaps", message)
    for sibling in ("Photos2", "Phot", "Photos 2024"):
        assert _add(empty, tmp_path / sibling).status_code == 201


def test_links_dont_hide_an_overlap(empty: TestClient, tmp_path: Path) -> None:
    root = tmp_path / "Photos"
    (root / "2024").mkdir(parents=True)
    library = _add(empty, root).json()["id"]
    links = tmp_path / "links"
    links.mkdir()
    symlink_or_skip(links / "same", root, is_dir=True)
    symlink_or_skip(links / "inside", root / "2024", is_dir=True)
    symlink_or_skip(links / "around", tmp_path, is_dir=True)
    same = _add(empty, links / "same")
    assert (same.status_code, same.json()) == (200, {"id": library})
    for path in (links / "inside", links / "around", links / "same" / "2024"):
        _refused(_add(empty, path), 409, "overlaps")


def test_a_library_replaced_by_a_link_still_overlaps(empty: TestClient, tmp_path: Path) -> None:
    root, moved = tmp_path / "Photos", tmp_path / "Drive" / "Photos"
    root.mkdir()
    (moved / "2024").mkdir(parents=True)
    assert _add(empty, root).status_code == 201
    root.rmdir()
    symlink_or_skip(root, moved, is_dir=True)
    for path in (moved / "2024", moved.parent):
        _refused(_add(empty, path), 409, "overlaps")


def test_case_doesnt_hide_an_overlap(empty: TestClient, tmp_path: Path) -> None:
    root = tmp_path / "Photos"
    (root / "Sub").mkdir(parents=True)
    if not (tmp_path / "pHOTOS").exists():
        pytest.skip("this disk tells upper and lower case apart")
    library = _add(empty, root).json()["id"]
    same = _add(empty, tmp_path / "pHOTOS")
    assert (same.status_code, same.json()) == (200, {"id": library})
    _refused(_add(empty, tmp_path / "pHOTOS" / "sUB"), 409, "overlaps")


def test_an_unreachable_library_still_overlaps(empty: TestClient, tmp_path: Path) -> None:
    root = tmp_path / "Drive" / "Photos"
    root.mkdir(parents=True)
    assert _add(empty, root).status_code == 201
    root.rename(tmp_path / "elsewhere")
    _refused(_add(empty, tmp_path / "Drive"), 409, "overlaps")


def test_cullers_own_folders_are_refused(empty: TestClient, tmp_path: Path) -> None:
    holding = tmp_path / "Photos" / ".culler-holding"
    batch = holding / "20240601-000000-aaaaaa"
    batch.mkdir(parents=True)
    shouting = tmp_path / "Other" / ".Culler-Holding"
    shouting.mkdir(parents=True)
    inside = data_dir() / "cache" / "thumbs"
    inside.mkdir(parents=True, exist_ok=True)
    own = [holding, batch, shouting, data_dir(), inside, data_dir().parent]
    for path in own:
        _refused(_add(empty, path), 409, "not_allowed", NOT_ALLOWED)
    assert _add(empty, tmp_path / "Photos").status_code == 201


mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="only macOS has this folder")
MAC_DATA = Path("/System/Volumes/Data")  # looked at, never scanned


@mac_only
def test_the_second_name_of_the_mac_disk(
    empty: TestClient, tmp_path: Path, catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = (tmp_path / "Photos").resolve()
    root.mkdir()
    twin = MAC_DATA / root.relative_to("/")
    for path in (MAC_DATA, "/system/volumes/DATA", "/"):  # Culler's own data folder is in it
        _refused(_add(empty, path), 409, "not_allowed", NOT_ALLOWED)
    monkeypatch.setattr(folders, "data_dir", lambda: Path("/nowhere/at all"))
    for first, others in ((root, (twin.parent, MAC_DATA / "private")), (twin, (root.parent,))):
        library = _add(empty, first).json()["id"]
        for same in (root, twin):
            response = _add(empty, same)
            assert (response.status_code, response.json()) == (200, {"id": library})
        for path in others:
            _refused(_add(empty, path), 409, "overlaps")
        with catalog.write() as conn:
            conn.execute("DELETE FROM libraries")


@mac_only
@pytest.mark.parametrize("top", [Path("/"), MAC_DATA, MAC_DATA / "private", Path("/private")])
def test_the_whole_mac_disk_overlaps_both_ways(tmp_path: Path, top: Path) -> None:
    root = (tmp_path / "Photos").resolve()
    root.mkdir()
    for inner in (root, MAC_DATA / root.relative_to("/"), root / "not there"):
        assert folders.Place(top).overlaps(folders.Place(inner)), inner
        assert folders.Place(inner).overlaps(folders.Place(top)), inner
        assert not folders.Place(top).same(folders.Place(inner))


@mac_only
def test_folders_by_file_number_are_refused(empty: TestClient, tmp_path: Path) -> None:
    """/.vol/<disk>/<file number> names a folder without saying what it is in. `/.nofollow` and
    `/.resolve/<n>` are other ways to write any path, that one too."""
    inside = tmp_path / "Photos" / "2024"
    package = tmp_path / "Photos Library.photoslibrary" / "originals"
    for folder in (inside, package):
        folder.mkdir(parents=True)
    assert _add(empty, inside.parent).status_code == 201
    paths: list[str | Path] = []
    for folder in (inside, package):
        st = folder.stat()
        number = f"{st.st_dev}/{st.st_ino}"
        link = folder.with_name("link")
        link.symlink_to(f"/.vol/{number}")
        paths += [f"/.vol/{number}", f"/tmp/../../.vol/{number}", link]
        for other in ("/.nofollow", "/.resolve/1"):
            paths += [f"{other}/.vol/{number}", f"{other}{folder.resolve()}"]
            link = folder.with_name(f"link {other[2:5]}")
            link.symlink_to(f"{other}/.vol/{number}")
            paths.append(link)
    for path in paths:
        assert Path(path).resolve().is_dir(), path
        _refused(_add(empty, path), 422, "not_a_folder", NOT_A_FOLDER)
        response = empty.get("/api/folders", params={"path": str(path)})
        _refused(response, 422, "not_a_folder", NOT_A_FOLDER)
    assert len(empty.get("/api/libraries").json()["libraries"]) == 1


def test_other_apps_libraries_are_refused(empty: TestClient, tmp_path: Path) -> None:
    package = tmp_path / "Photos Library.photoslibrary"
    inside = package / "originals" / "A"
    inside.mkdir(parents=True)
    paths = [package, inside, f"{package}{os.sep}"]
    for name in ("Old.PhotoLibrary", "x.migratedphotolibrary", "Aperture.aplibrary", "c.lrdata"):
        (tmp_path / name).mkdir()
        paths.append(tmp_path / name)
    for path in paths:
        _refused(_add(empty, path), 409, "not_allowed", OTHER_APP)
    (tmp_path / "photoslibrary").mkdir()
    assert _add(empty, tmp_path / "photoslibrary").status_code == 201
    symlink_or_skip(tmp_path / "link", inside, is_dir=True)
    _refused(_add(empty, tmp_path / "link"), 409, "not_allowed", OTHER_APP)


def test_only_one_of_two_overlapping_adds_wins(
    empty: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    def slow(catalog: Catalog, root: Path) -> int:
        time.sleep(0.1)  # after the check, before the library is in the catalog
        return add_library(catalog, root)

    monkeypatch.setattr(folders, "add_library", slow)
    inner = tmp_path / "Photos" / "2024"
    inner.mkdir(parents=True)
    with ThreadPoolExecutor(4) as pool:
        paths = [inner, inner.parent, inner, inner.parent]
        codes = Counter(pool.map(lambda p: _add(empty, p).status_code, paths))
    assert codes == {201: 1, 200: 1, 409: 2}
    assert len(empty.get("/api/libraries").json()["libraries"]) == 1


# --- Folders -------------------------------------------------------------------------------


def test_folders(empty: TestClient, tmp_path: Path) -> None:
    for name in ("b", "A", "ç é", "a 2", ".hidden", "Photos Library.photoslibrary"):
        (tmp_path / name).mkdir()
    (tmp_path / "file.jpg").write_bytes(b"x")
    answer = empty.get("/api/folders", params={"path": f"{tmp_path}{os.sep}"}).json()
    here = tmp_path.resolve()
    assert answer == {
        "path": str(here),
        "parent": str(here.parent),
        "folders": [{"name": n, "path": str(here / n)} for n in ("A", "a 2", "b", "ç é")],
    }


def test_folders_leaves_links_out(empty: TestClient, tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    symlink_or_skip(tmp_path / "link", tmp_path / "real", is_dir=True)
    answer = empty.get("/api/folders", params={"path": str(tmp_path)}).json()
    assert [f["name"] for f in answer["folders"]] == ["real"]
    through = empty.get("/api/folders", params={"path": str(tmp_path / "link")}).json()
    assert through["path"] == str((tmp_path / "real").resolve())


def test_folders_starts_at_home_and_ends_at_the_top(
    empty: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / "Pictures").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    answer = empty.get("/api/folders").json()
    assert answer["path"] == str(home.resolve())
    assert [f["name"] for f in answer["folders"]] == ["Pictures"]
    top = empty.get("/api/folders", params={"path": tmp_path.anchor}).json()
    assert (top["path"], top["parent"]) == (tmp_path.anchor, None)


def test_folders_that_arent_there(empty: TestClient, tmp_path: Path) -> None:
    file = tmp_path / "a.jpg"
    file.write_bytes(b"x")
    for path in ("", "relative", tmp_path / "nope", file, tmp_path / ("x" * 5000), "/a\0b"):
        response = empty.get("/api/folders", params={"path": str(path)})
        _refused(response, 422, "not_a_folder", NOT_A_FOLDER)


def test_names_that_arent_text(
    empty: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux allows any bytes in a name. No answer, and no catalog, can hold such a name."""
    odd = tmp_path / "bad \udcff"
    real = Path.resolve

    def resolve(self: Path, strict: bool = False) -> Path:
        return odd if self.name == "link" else real(self, strict)

    (tmp_path / "link").mkdir()
    with monkeypatch.context() as patched:
        patched.setattr(Path, "resolve", resolve)
        _refused(_add(empty, tmp_path / "link"), 422, "not_a_folder", NOT_A_FOLDER)
        response = empty.get("/api/folders", params={"path": str(tmp_path / "link")})
        _refused(response, 422, "not_a_folder", NOT_A_FOLDER)
    try:
        odd.mkdir()
    except (OSError, UnicodeError):
        return  # this disk only takes text
    answer = empty.get("/api/folders", params={"path": str(tmp_path)}).json()
    assert [f["name"] for f in answer["folders"]] == ["link"]


def test_a_folder_culler_may_not_open(empty: TestClient, tmp_path: Path) -> None:
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("nothing is off limits here")
    locked = tmp_path / "locked"
    (locked / "in").mkdir(parents=True)
    locked.chmod(0)
    try:
        for path in (locked, locked / "in"):
            response = empty.get("/api/folders", params={"path": str(path)})
            _refused(response, 403, "no_access", NO_ACCESS)
    finally:
        locked.chmod(0o700)


# --- Drives --------------------------------------------------------------------------------


@pytest.fixture
def mounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder for a made-up computer. Whatever is called "disk ..." in it is a mounted disk."""
    real = os.path.ismount

    def is_mount(path: Any) -> bool:
        return Path(path).name.startswith("disk") or real(path)

    monkeypatch.setattr(os.path, "ismount", is_mount)
    return tmp_path.resolve()


def _found(http: TestClient) -> list[tuple[str, str]]:
    response = http.get("/api/drives")
    assert response.status_code == 200, response.text
    return [(d["name"], d["path"]) for d in response.json()["drives"]]


def test_the_drives_of_this_computer(empty: TestClient) -> None:
    found = _found(empty)
    if sys.platform == "win32":
        assert found == [(d, d) for d in os.listdrives()]
    else:
        assert found[0][1] == "/"
        assert all(name for name, _ in found)
    for _, path in found[:1]:
        assert empty.get("/api/folders", params={"path": path}).status_code == 200


def test_the_drives_of_a_mac(
    empty: TestClient, mounts: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(folders, "_MAC_VOLUMES", mounts)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert _found(empty) == [("Main disk", "/")]
    for name in ("disk B", "disk a", ".disk hidden", "com.apple.TimeMachine.localsnapshots"):
        (mounts / name).mkdir()
    (mounts / "left over").mkdir()  # from a disk that was pulled out
    if os.name == "nt":
        pytest.skip("macOS volume links can't point at / on Windows")
    symlink_or_skip(mounts / "Macintosh HD", Path("/"), is_dir=True)
    assert _found(empty) == [
        ("Macintosh HD", "/"),
        ("disk a", str(mounts / "disk a")),
        ("disk B", str(mounts / "disk B")),
    ]


def test_the_drives_of_linux(
    empty: TestClient, mounts: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(getpass, "getuser", lambda: "ana")
    tops = [mounts / "media", mounts / "run", mounts / "mnt"]
    monkeypatch.setattr(folders, "_LINUX_MEDIA", (tops[0], tops[1]))
    monkeypatch.setattr(folders, "_LINUX_MNT", tops[2])
    assert _found(empty) == [("Main disk", "/")]
    there = ["media/disk 1", "media/ana/disk 2", "run/ana/disk 3", "mnt/disk 4"]
    for name in (*there, "media/ana/left over", "media/ben/disk 5", "run/ben/disk 6"):
        (mounts / name).mkdir(parents=True)
    expected = [("Main disk", "/"), *((n.rpartition("/")[2], str(mounts / n)) for n in there)]
    assert _found(empty) == expected


def _linux_with_disks(mounts: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(getpass, "getuser", lambda: "ana")
    tops = [mounts / "media", mounts / "run", mounts / "mnt"]
    monkeypatch.setattr(folders, "_LINUX_MEDIA", (tops[0], tops[1]))
    monkeypatch.setattr(folders, "_LINUX_MNT", tops[2])
    there = ["media/disk 1", "media/ana/disk 2", "run/ana/disk 3", "mnt/disk 4"]
    for name in there:
        (mounts / name).mkdir(parents=True)
    return there


@pytest.mark.parametrize("closed", ["media/ana", "run/ana", "mnt"])
def test_a_linux_mount_folder_that_cant_be_read_is_left_out(
    empty: TestClient, mounts: Path, monkeypatch: pytest.MonkeyPatch, closed: str
) -> None:
    """The others are still listed (only if none can be read is that an error)."""
    there = _linux_with_disks(mounts, monkeypatch)
    real = os.scandir

    def refuse(path: Any) -> Any:
        if Path(path) == mounts / closed:
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(os, "scandir", refuse)
    expected = [
        ("Main disk", "/"),
        *((n.rpartition("/")[2], str(mounts / n)) for n in there if not n.startswith(closed)),
    ]
    assert _found(empty) == expected


@pytest.mark.parametrize("error", [KeyError("no such user"), OSError("no user")])
def test_linux_drives_without_a_user_name(
    empty: TestClient, mounts: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    there = _linux_with_disks(mounts, monkeypatch)

    def no_user() -> str:
        raise error

    monkeypatch.setattr(getpass, "getuser", no_user)
    shared = [n for n in there if n.count("/") == 1]  # not the ones under a user's folder
    assert _found(empty) == [
        ("Main disk", "/"),
        *((n.rpartition("/")[2], str(mounts / n)) for n in shared),
    ]


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_drives_that_cant_be_listed(
    empty: TestClient, mounts: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    """In words, and never as if there were none."""
    monkeypatch.setattr(sys, "platform", platform)
    for name in ("_MAC_VOLUMES", "_LINUX_MNT"):
        monkeypatch.setattr(folders, name, mounts / "gone")
    monkeypatch.setattr(folders, "_LINUX_MEDIA", (mounts / "gone",))
    if platform == "darwin":  # every Mac has that folder; a Linux may have none of these
        _refused(empty.get("/api/drives"), 503, "no_drives", NO_DRIVES)
    real = os.scandir

    def refuse(path: Any) -> Any:
        if "gone" in str(path):
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(os, "scandir", refuse)
    _refused(empty.get("/api/drives"), 503, "no_drives", NO_DRIVES)


# --- Photos --------------------------------------------------------------------------------


def test_photos_are_the_manifests_photos(seen: Api) -> None:
    photos = seen.all("photos", "photos", limit=7)
    assert {(p["folder"], p["name"]): p["has_raw"] for p in photos} == _expected_photos(seen.lib.m)
    assert all(set(p) == PHOTO_KEYS for p in photos)
    keys = [(p["taken_at"] is None, p["taken_at"] or "", p["id"]) for p in photos]
    assert keys == sorted(keys)
    assert {p["mark"] for p in photos} == {"none"}
    # As one page, by default and as large as it gets.
    path = f"/api/libraries/{seen.lib.lib}/photos"
    assert seen.get(path)["photos"] == seen.get(path, limit=500, show="all")["photos"] == photos


def test_a_photo_in_the_list(seen: Api) -> None:
    m = seen.lib.m
    photos = {f"{p['folder']}/{p['name']}": p for p in seen.all("photos", "photos", limit=500)}
    burst = m.bursts[0]
    frame = photos[burst.frames[1]]
    assert frame == {
        "id": seen.lib.photo_of(burst.frames[1]),
        "name": "DSCF1002.JPG",
        "folder": "bursts/fuji",
        "mark": "none",
        "taken_at": "2024-06-01 10:00:00.100",
        "camera": "FUJIFILM X-T5",
        "width": 600,
        "height": 400,
        "has_raw": True,
        "has_thumb": True,
        "pile_id": frame["pile_id"],
        "copy_set_id": None,
        "error": None,
        "rating": 0,
    }
    assert {photos[f]["pile_id"] for f in burst.frames} == {frame["pile_id"]}
    assert frame["pile_id"] is not None
    for copies in m.copy_sets:
        assert len({photos[f]["copy_set_id"] for f in copies.files} - {None}) == 1
    for rel in m.corrupt:
        assert photos[rel]["error"]
        assert not photos[rel]["has_thumb"]
    [rotated] = m.rotated
    assert photos[rotated]["height"] > photos[rotated]["width"]


def test_photos_by_mark(api: Api) -> None:
    photos = [p["id"] for p in api.all("photos", "photos", limit=500)]
    set_flag(api.lib.cat, photos[:5], KEEP)
    set_flag(api.lib.cat, photos[5:8], SET_ASIDE)
    api.lib.hold(photos[0])
    expected = {
        "keep": photos[1:5],
        "set_aside": photos[5:8],
        "none": photos[8:],
        "all": photos[1:],
    }
    for show, ids in expected.items():
        shown = api.all("photos", "photos", limit=2, show=show)
        assert [p["id"] for p in shown] == ids
        if show != "all":
            assert {p["mark"] for p in shown} == {show}


@pytest.mark.parametrize(
    "query",
    [
        "photos?limit=0",
        "photos?limit=501",
        "photos?limit=x",
        "photos?show=held",
        "photos?after=-1",
        "photos?after=99999999999999999999",
        "piles?limit=0",
        "piles?limit=101",
        "piles?kind=x",
        "copies?limit=0",
        "copies?limit=101",
        "copies?after=x",
    ],
)
def test_bad_queries(seen: Api, query: str) -> None:
    _refused(seen.http.get(f"/api/libraries/{seen.lib.lib}/{query}"), 422, "invalid")


def test_photo_details(seen: Api) -> None:
    [sidecar] = [s for s in seen.lib.m.sidecars if s.xmp == "sidecars/IMG_0010.xmp"]
    assert sidecar.photo is not None
    photo = seen.photo(sidecar.photo)
    assert set(photo) == PHOTO_KEYS | {
        "files", "sharpness", "highlights", "shadows", "noise", "sharp_tiles",
    }  # fmt: skip
    files = {f["rel_path"]: f for f in photo["files"]}
    assert {k: f["role"] for k, f in files.items()} == {
        "sidecars/IMG_0010.JPG": "jpeg",
        "sidecars/IMG_0010.CR3": "raw",
        "sidecars/IMG_0010.xmp": "xmp",
    }
    for rel, f in files.items():
        assert set(f) == {"rel_path", "role", "size"}
        assert f["size"] == seen.lib.path(rel).stat().st_size
    assert len(photo["sharp_tiles"]) == 24
    assert all(isinstance(t, float) for t in photo["sharp_tiles"])
    for key in ("sharpness", "highlights", "shadows", "noise"):
        assert isinstance(photo[key], float)


def test_details_of_awkward_photos(seen: Api) -> None:
    m = seen.lib.m
    for rel in (*m.unicode_nfc, *m.unicode_nfd, "paths/with spaces/My Photo 01.jpg", m.long_path):
        assert rel is not None
        photo = seen.photo(rel)
        assert f"{photo['folder']}/{photo['name']}" == rel
        assert [f["rel_path"] for f in photo["files"]] == [rel]
    broken = seen.photo(m.corrupt[1])
    assert broken["error"]
    assert (broken["sharp_tiles"], broken["sharpness"]) == (None, None)


def test_unknown_ids(seen: Api) -> None:
    libraries = ("photos", "piles", "copies", "holding", "notices")
    paths = [f"/api/libraries/999/{name}" for name in libraries]
    paths += ["/api/photos/999999", "/api/photos/999999/thumb", "/api/photos/999999/preview"]
    paths += ["/api/photos/999999/full"]
    paths += ["/api/batches/999/photos", f"/api/libraries/{seen.lib.lib}/photos?after=999999"]
    for path in paths:
        _refused(seen.http.get(path), 404, "not_found", "Culler can't find that.")


# --- Pictures ------------------------------------------------------------------------------


def _picture(response: Any) -> Image.Image:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "private, no-cache"
    image = Image.open(io.BytesIO(response.content))
    assert image.format == "JPEG"
    return image


def test_thumbnails_and_previews(seen: Api) -> None:
    m = seen.lib.m
    for rel in (m.bursts[0].frames[0], m.raw_only[0], m.heic[0], *m.unicode_nfd):
        photo = seen.lib.photo_of(rel)
        assert max(_picture(seen.http.get(f"/api/photos/{photo}/thumb")).size) <= 480
        preview = _picture(seen.http.get(f"/api/photos/{photo}/preview"))
        detail = seen.photo(rel)
        assert 480 < max(preview.size) <= 2560
        assert (preview.width > preview.height) == (detail["width"] > detail["height"])


def test_a_photo_that_cant_be_read(seen: Api) -> None:
    photo = seen.lib.photo_of("corrupt/not a photo.jpg")
    _refused(seen.http.get(f"/api/photos/{photo}/thumb"), 404, "no_picture")
    response = seen.http.get(f"/api/photos/{photo}/preview")
    _refused(response, 422, "unreadable")
    with pytest.raises(DecodeError) as info:
        preview_path(seen.lib.cat, photo)
    assert response.json()["error"]["message"] == str(info.value)


def test_a_deleted_thumbnail_cache(
    seen: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    photo = seen.lib.photo_of(seen.lib.m.bursts[0].frames[0])
    monkeypatch.setenv("CULLER_HOME", str(tmp_path / "no cache here"))
    _refused(seen.http.get(f"/api/photos/{photo}/thumb"), 404, "no_picture")
    _picture(seen.http.get(f"/api/photos/{photo}/preview"))  # made again


def test_only_files_in_the_cache_folder_are_served(api: Api, tmp_path: Path) -> None:
    photo = api.lib.photo_of(api.lib.m.bursts[0].frames[0])
    outside = tmp_path / "outside.jpg"
    Image.new("RGB", (8, 8)).save(outside)
    relative = os.path.relpath(outside.resolve(), cache_dir().resolve()).replace(os.sep, "/")
    assert cache_dir().resolve().joinpath(relative).exists()
    bad = [relative, str(outside), "", ".", "thumbs", "thumbs/\0.jpg"]
    link = cache_dir() / "thumbs" / f"link {time.time_ns()}.jpg"
    try:
        link.symlink_to(outside)
        bad.append(f"thumbs/{link.name}")
    except OSError:
        pass  # no links on this Windows
    for thumb in bad:
        with api.lib.cat.write() as conn:
            conn.execute("UPDATE analysis SET thumb = ?", (thumb,))
        _refused(api.http.get(f"/api/photos/{photo}/thumb"), 404, "no_picture")


_JPEG = "paths/with spaces/My Photo 01.jpg"  # a JPEG on its own: passed on as it is


def _full(api: Api, photo: int) -> Any:
    return api.http.get(f"/api/photos/{photo}/full")


def test_full_of_the_synthetic_library(seen: Api) -> None:
    response = _full(seen, seen.lib.photo_of(_JPEG))
    _picture(response)
    assert response.headers.get_list("cache-control") == ["private, no-cache"]
    assert response.content == seen.lib.path(_JPEG).read_bytes()
    for rel in seen.lib.m.raw_only:
        detail = seen.photo(rel)
        made = _full(seen, seen.lib.photo_of(rel))
        width, height = _picture(made).size
        if rel == "raw/no preview.DNG":  # demosaiced: the RAW's own size
            assert (width, height) == (detail["width"], detail["height"])
        else:  # the synthetic DNGs' embedded JPEG is bigger than the RAW, so it is used
            assert (width > height) == (detail["width"] > detail["height"]), rel
        assert made.headers.get_list("cache-control") == ["private, no-cache"]
        again = _full(seen, seen.lib.photo_of(rel))  # the saved one
        assert again.content == made.content


def test_full_refusals(api: Api) -> None:
    assert api.http.get("/api/photos/0/full").status_code == 422
    _refused(api.http.get("/api/photos/999999/full"), 404, "not_found")
    for rel in (_JPEG, api.lib.m.raw_only[0]):
        photo = api.lib.photo_of(rel)
        api.lib.hold(photo)
        _refused(_full(api, photo), 404, "no_picture", "Culler has no picture of this photo.")
    damaged = api.lib.m.raw_only[1]
    api.lib.path(damaged).write_bytes(b"This was a RAW once.\n" * 100)
    photo = api.lib.photo_of(damaged)
    response = _full(api, photo)
    _refused(response, 422, "unreadable")
    with pytest.raises(DecodeError) as info:
        full_path(api.lib.cat, photo)
    assert response.json()["error"]["message"] == str(info.value)


def test_full_refuses_a_foreign_host(seen: Api) -> None:
    """A GET needs no token, but the guard still checks its Host, as for `/preview`."""
    url = f"/api/photos/{seen.lib.photo_of(_JPEG)}/full"
    bare = TestClient(create_app(seen.ctx), base_url=BASE_URL, raise_server_exceptions=False)
    assert bare.get(url).status_code == 200
    for host in ("example.com", "localhost:80"):
        _refused(bare.get(url, headers={"Host": host}), 403, "forbidden")


# --- Piles and copies ----------------------------------------------------------------------


def test_piles(seen: Api) -> None:
    piles = seen.all("piles", "piles", limit=2)
    assert len(piles) == seen.lib.cat.conn.execute("SELECT count(*) FROM stacks").fetchone()[0]
    for pile in piles:
        assert set(pile) == {"id", "kind", "pick_photo_id", "left", "place", "photos"}
        assert pile["left"] is True
        assert all(set(p) == PHOTO_KEYS | PILE_PHOTO_KEYS for p in pile["photos"])
        assert {p["pile_id"] for p in pile["photos"]} == {pile["id"]}
        scores = [p["score"] for p in pile["photos"]]
        assert scores == sorted(scores, reverse=True)
        assert pile["pick_photo_id"] in [p["id"] for p in pile["photos"]]
    by_photos = {frozenset(p["id"] for p in pile["photos"]): pile for pile in piles}
    for burst in seen.lib.m.bursts:
        pile = by_photos[frozenset(map(seen.lib.photo_of, burst.frames))]
        assert (pile["kind"], pile["pick_photo_id"]) == ("burst", seen.lib.photo_of(burst.pick))
    for rels in seen.lib.m.lookalikes:
        assert by_photos[frozenset(map(seen.lib.photo_of, rels))]["kind"] == "lookalikes"
    bursts = seen.all("piles", "piles", limit=1, kind="burst")
    lookalikes = seen.all("piles", "piles", limit=100, kind="lookalikes")
    for kind, got in (("burst", bursts), ("lookalikes", lookalikes)):
        assert [p["id"] for p in got] == [p["id"] for p in piles if p["kind"] == kind]
        assert [p["place"] for p in got] == list(range(1, len(got) + 1))  # per kind
        assert [{**p, "place": 0} for p in got] == [
            {**p, "place": 0} for p in piles if p["kind"] == kind
        ]
    page = seen.get(f"/api/libraries/{seen.lib.lib}/piles", limit=1)
    assert page["left"] == page["total"] == len(piles)
    assert [p["place"] for p in piles] == list(range(1, len(piles) + 1))


def test_piles_left_only(api: Api) -> None:
    path = f"/api/libraries/{api.lib.lib}/piles"
    frames = [api.lib.photo_of(f) for f in api.lib.m.bursts[0].frames]
    every = api.get(path, limit=100)
    set_flag(api.lib.cat, frames, KEEP)
    left = api.get(path, limit=100, left_only="true")
    [gone] = [p["id"] for p in every["piles"] if p["photos"][0]["id"] in frames]
    assert [p["id"] for p in left["piles"]] == [p["id"] for p in every["piles"] if p["id"] != gone]
    assert (left["total"], left["left"]) == (every["total"], every["left"] - 1)
    assert api.get(path, limit=100)["piles"][0]["id"] == every["piles"][0]["id"]
    _refused(api.http.get(path, params={"left_only": "maybe"}), 422, "invalid")


def test_a_pile_is_left_until_every_photo_has_a_mark(api: Api) -> None:
    path = f"/api/libraries/{api.lib.lib}/piles"
    frames = [api.lib.photo_of(f) for f in api.lib.m.bursts[0].frames]
    before = api.get(path, kind="burst")
    set_flag(api.lib.cat, frames[:-1], KEEP)
    assert api.get(path, kind="burst")["left"] == before["left"]
    set_flag(api.lib.cat, frames[-1:], SET_ASIDE)
    after = api.get(path, kind="burst")
    assert (after["left"], after["total"]) == (before["left"] - 1, before["total"])
    [pile] = [p for p in after["piles"] if p["photos"][0]["id"] in frames]
    assert pile["left"] is False


def test_copies(seen: Api) -> None:
    sets = seen.all("copies", "sets", limit=1)
    by_photos = {frozenset(p["id"] for p in s["photos"]): s for s in sets}
    assert len(by_photos) == len(seen.lib.m.copy_sets)
    bytes_back = 0
    for copies in seen.lib.m.copy_sets:
        found = by_photos[frozenset(map(seen.lib.photo_of, copies.files))]
        assert set(found) == {"id", "keeper_photo_id", "place", "left", "why", "photos"}
        assert all(set(p) == PHOTO_KEYS | {"bytes"} for p in found["photos"])
        assert found["photos"][0]["id"] == found["keeper_photo_id"]
        assert found["why"].startswith("is our pick")
        if copies.keeper is not None:
            assert found["keeper_photo_id"] == seen.lib.photo_of(copies.keeper)
        for photo in found["photos"]:
            if photo["id"] != found["keeper_photo_id"]:
                files = seen.get(f"/api/photos/{photo['id']}")["files"]
                bytes_back += sum(seen.lib.path(f["rel_path"]).stat().st_size for f in files)
            assert photo["bytes"] == sum(
                seen.lib.path(f["rel_path"]).stat().st_size
                for f in seen.get(f"/api/photos/{photo['id']}")["files"]
            )
    assert [s["place"] for s in sets] == list(range(1, len(sets) + 1))
    page = seen.get(f"/api/libraries/{seen.lib.lib}/copies")
    assert (page["sets"], page["bytes_back"], page["next"]) == (sets, bytes_back, None)
    assert page["left"] == page["total"] == len(sets)
    assert bytes_back > 0


def test_copies_left_only(api: Api) -> None:
    path = f"/api/libraries/{api.lib.lib}/copies"
    every = api.get(path, limit=100)
    first = every["sets"][0]
    set_flag(api.lib.cat, [p["id"] for p in first["photos"]], KEEP)
    left = api.get(path, limit=100, left_only="true")
    assert [s["id"] for s in left["sets"]] == [s["id"] for s in every["sets"][1:]]
    assert (left["total"], left["left"]) == (every["total"], every["left"] - 1)
    assert api.get(path, limit=100)["sets"][0]["left"] is False
    for query in ({"left_only": "maybe"}, {"after": 0}):
        _refused(api.http.get(path, params=query), 422, "invalid")


def test_photos_filters(seen: Api) -> None:
    path = f"/api/libraries/{seen.lib.lib}/photos"
    every = seen.all("photos", "photos", limit=50)
    month = next(p["taken_at"][:7] for p in every if p["taken_at"])
    camera = next(p["camera"] for p in every if p["camera"])
    by_month = seen.all("photos", "photos", limit=7, month=month)
    assert by_month == [p for p in every if (p["taken_at"] or "")[:7] == month]
    by_camera = seen.all("photos", "photos", limit=7, camera=camera)
    assert by_camera == [p for p in every if p["camera"] == camera]
    both = seen.get(path, limit=500, month=month, camera=camera)
    assert [p["id"] for p in both["photos"]] == [p["id"] for p in by_month if p["camera"] == camera]
    assert both["total"] == len(both["photos"])
    assert [p["id"] for p in seen.get(path, limit=500, month="")["photos"]] == [
        p["id"] for p in every if not p["taken_at"]
    ]
    none = seen.get(path, limit=500, camera="")
    assert [p["id"] for p in none["photos"]] == [p["id"] for p in every if not p["camera"]]


@pytest.mark.parametrize("month", ["2024-13", "24-06", "2024-6", "2024-00", "2024-06-01", "x"])
def test_photos_bad_month(seen: Api, month: str) -> None:
    path = f"/api/libraries/{seen.lib.lib}/photos"
    _refused(seen.http.get(path, params={"month": month}), 422, "invalid")


def test_photo_filters(seen: Api) -> None:
    every = seen.all("photos", "photos", limit=50)
    got = seen.get(f"/api/libraries/{seen.lib.lib}/photo-filters")
    assert list(got) == ["months", "no_time", "cameras", "no_camera", "ratings"]
    assert all(list(m) == ["month", "count"] for m in got["months"])
    assert all(list(c) == ["camera", "count"] for c in got["cameras"])
    months = [m["month"] for m in got["months"]]
    assert months == sorted(set(months))
    assert sum(m["count"] for m in got["months"]) + got["no_time"] == len(every)
    assert got["no_time"] == sum(1 for p in every if not p["taken_at"])
    counts = [(-c["count"], c["camera"]) for c in got["cameras"]]
    assert counts == sorted(counts)
    assert sum(c["count"] for c in got["cameras"]) + got["no_camera"] == len(every)
    assert got["no_camera"] == sum(1 for p in every if not p["camera"])
    _refused(seen.http.get("/api/libraries/99999/photo-filters"), 404, "not_found")


def test_photo_filters_by_mark(api: Api) -> None:
    path = f"/api/libraries/{api.lib.lib}/photo-filters"
    photos = [p["id"] for p in api.all("photos", "photos", limit=500)]
    set_flag(api.lib.cat, photos[3:5], KEEP)
    set_flag(api.lib.cat, photos[5:6], SET_ASIDE)
    expected = {"keep": 2, "set_aside": 1, "none": len(photos) - 3, "all": len(photos)}
    for show, n in expected.items():
        got = api.get(path, show=show)
        assert sum(m["count"] for m in got["months"]) + got["no_time"] == n, show
        assert sum(c["count"] for c in got["cameras"]) + got["no_camera"] == n, show
    assert api.get(path) == api.get(path, show="all")
    _refused(api.http.get(path, params={"show": "x"}), 422, "invalid")


def test_filter_counts_of_kept_photos_without_month_or_camera(api: Api) -> None:
    every = api.all("photos", "photos", limit=500)
    bare = [p for p in every if not p["taken_at"] and not p["camera"]][:2]
    dated = next(p for p in every if p["taken_at"] and p["camera"])
    assert len(bare) == 2
    set_flag(api.lib.cat, [p["id"] for p in [*bare, dated]], KEEP)
    got = api.get(f"/api/libraries/{api.lib.lib}/photo-filters", show="keep")
    assert (got["no_time"], got["no_camera"]) == (2, 2)
    assert got["months"] == [{"month": dated["taken_at"][:7], "count": 1}]
    assert got["cameras"] == [{"camera": dated["camera"], "count": 1}]


# --- Stars ----------------------------------------------------------------------------------


def _all_photo_json(api: Api) -> list[Any]:
    """Every photo card the server gives for the library: pages, piles, copies, soft and the
    photo itself."""
    here = f"/api/libraries/{api.lib.lib}"
    found = api.all("photos", "photos", limit=500)
    found += [m for pile in api.get(f"{here}/piles", limit=100)["piles"] for m in pile["photos"]]
    found += [c for s in api.get(f"{here}/copies", limit=100)["sets"] for c in s["photos"]]
    for soft in api.get(f"{here}/soft", limit=100)["soft"]:
        found += [soft] + ([soft["sharpest"]] if soft["sharpest"] else [])
    found += [api.get(f"/api/photos/{p['id']}") for p in found[:20]]
    return found


def test_rating_in_every_photo(api: Api) -> None:
    every = _all_photo_json(api)
    assert {p["rating"] for p in every} == {0}
    ids = sorted({p["id"] for p in every})
    rated = {pid: 1 + i % 5 for i, pid in enumerate(ids)}
    for pid, rating in rated.items():
        marks.rate_photos(api.lib.cat, [pid], rating)
    again = _all_photo_json(api)
    assert len(again) == len(every)
    assert all(type(p["rating"]) is int and p["rating"] == rated[p["id"]] for p in again)
    held = api.lib.m.raw_only[0]
    batch = _move(api.lib, [held])
    [shown] = api.get(f"/api/batches/{batch}/photos")["photos"]
    assert shown["rating"] == rated[api.lib.photo_of(held)]


def test_stars_query(api: Api) -> None:
    path = f"/api/libraries/{api.lib.lib}/photos"
    photos = [p["id"] for p in api.all("photos", "photos", limit=500)]
    for i, pid in enumerate(photos):
        marks.rate_photos(api.lib.cat, [pid], i % 6)
    by = {s: [p for i, p in enumerate(photos) if i % 6 == s] for s in range(6)}
    assert [p["id"] for p in api.all("photos", "photos", limit=7, stars=0)] == by[0]
    for stars in range(1, 6):
        shown = api.all("photos", "photos", limit=7, stars=stars)
        assert [p["id"] for p in shown] == [p for i, p in enumerate(photos) if i % 6 >= stars]
        assert {p["rating"] for p in shown} == set(range(stars, 6))
    assert [p["id"] for p in api.all("photos", "photos", limit=7)] == photos
    set_flag(api.lib.cat, by[5][:2], KEEP)
    kept = api.get(path, show="keep", stars=4)
    assert [p["id"] for p in kept["photos"]] == by[5][:2]
    for bad in ("6", "-1", "x", "", "1.5", "true"):
        _refused(api.http.get(path, params={"stars": bad}), 422, "invalid")


def test_rating_counts_in_the_filters(api: Api) -> None:
    path = f"/api/libraries/{api.lib.lib}/photo-filters"
    photos = [p["id"] for p in api.all("photos", "photos", limit=500)]
    assert api.get(path)["ratings"] == [
        {"rating": n, "count": len(photos) if n == 0 else 0} for n in range(6)
    ]
    marks.rate_photos(api.lib.cat, photos[:3], 4)
    marks.rate_photos(api.lib.cat, photos[3:4], 1)
    set_flag(api.lib.cat, photos[2:4], KEEP)
    got = api.get(path)["ratings"]
    assert all(list(r) == ["rating", "count"] for r in got)
    assert [r["count"] for r in got] == [len(photos) - 4, 1, 0, 0, 3, 0]
    assert [r["count"] for r in api.get(path, show="keep")["ratings"]] == [0, 1, 0, 0, 1, 0]


# --- Soft ----------------------------------------------------------------------------------


def test_soft_photos_of_the_synthetic_library(seen: Api) -> None:
    path = f"/api/libraries/{seen.lib.lib}/soft"
    page = seen.get(path, limit=100)
    assert set(page) == {"soft", "next", "total", "left"}
    assert (page["next"], page["total"], page["left"]) == (None, len(page["soft"]), page["total"])
    for item in page["soft"]:
        assert set(item) == PHOTO_KEYS | SOFT_KEYS
        assert item["sharpest"] is None or set(item["sharpest"]) == PHOTO_KEYS
    assert [s["place"] for s in page["soft"]] == list(range(1, page["total"] + 1))
    by_id = {s["id"]: s for s in page["soft"]}
    for soft in seen.lib.m.soft:
        item = by_id[seen.lib.photo_of(soft.blurred)]
        assert (item["why"], item["line"], item["left"]) == (
            "pile",
            "is blurry, probably a miss.",
            True,
        )
        assert item["pile_kind"] in ("burst", "lookalikes")
        assert item["sharpest"]["id"] == seen.lib.photo_of(soft.sharp)
        assert seen.lib.photo_of(soft.sharp) not in by_id
    for burst in seen.lib.m.bursts:
        assert seen.lib.photo_of(burst.pick) not in by_id
    assert seen.lib.photo_of(seen.lib.m.crushed[0]) not in by_id
    assert seen.all("soft", "soft", limit=1) == page["soft"]


@pytest.mark.parametrize("query", ["after=0", "limit=0", "limit=101", "left_only=maybe"])
def test_soft_bad_queries(seen: Api, query: str) -> None:
    _refused(seen.http.get(f"/api/libraries/{seen.lib.lib}/soft?{query}"), 422, "invalid")


def test_soft_of_an_unknown_library(seen: Api) -> None:
    _refused(seen.http.get("/api/libraries/999/soft"), 404, "not_found")


def test_soft_left_only(api: Api) -> None:
    path = f"/api/libraries/{api.lib.lib}/soft"
    every = api.get(path, limit=100)
    first = every["soft"][0]["id"]
    set_flag(api.lib.cat, [first], KEEP)
    left = api.get(path, limit=100, left_only="true")
    assert [s["id"] for s in left["soft"]] == [s["id"] for s in every["soft"][1:]]
    assert [s["place"] for s in left["soft"]] == [s["place"] for s in every["soft"][1:]]
    assert (left["total"], left["left"]) == (every["total"], every["left"] - 1)
    after = api.get(path, limit=100)["soft"][0]
    assert (after["id"], after["mark"], after["left"]) == (first, "keep", False)


# --- The Holding area ----------------------------------------------------------------------


def _move(lib: Lib, rels: list[str]) -> int:
    """Really move these photos to the holding area. Returns the batch."""
    assert_in_temp(lib.root)
    plan = make_plan(lib.cat, lib.lib, [lib.photo_of(r) for r in rels])
    batch = confirm_and_move(lib.cat, plan.id, len(rels)).batch_id
    assert batch is not None
    return batch


def test_holding(api: Api) -> None:
    path = f"/api/libraries/{api.lib.lib}/holding"
    assert api.get(path) == {"batches": []}
    rels = [api.lib.m.bursts[0].frames[0], "sidecars/IMG_0010.JPG", api.lib.m.raw_only[0]]
    ids = [api.lib.photo_of(r) for r in rels]
    before = {p["id"]: p for p in api.all("photos", "photos", limit=500)}
    size = sum(f["size"] for i in ids for f in api.get(f"/api/photos/{i}")["files"])
    batch = _move(api.lib, rels)
    [row] = api.get(path)["batches"]
    assert abs(row.pop("created_at") - time.time()) < 3600
    contents = row.pop("contents")
    assert row == {"id": batch, "state": "held", "photo_count": 3, "total_bytes": size}
    page = api.get(f"/api/batches/{batch}/photos")
    held = page["photos"]
    assert page["contents"] == contents
    expected = [{**p, "pile_id": None} for p in before.values() if p["id"] in ids]
    assert held == expected
    assert not {p["id"] for p in api.all("photos", "photos", limit=500)} & set(ids)
    # A page at a time, for a batch of thousands.
    page = api.get(f"/api/batches/{batch}/photos", limit=2)
    assert (page["photos"], page["next"], page["total"]) == (held[:2], held[1]["id"], 3)
    assert page["contents"] == contents
    page = api.get(f"/api/batches/{batch}/photos", limit=2, after=page["next"])
    assert (page["photos"], page["next"], page["contents"]) == (held[2:], None, contents)
    for photo in ids:
        _picture(api.http.get(f"/api/photos/{photo}/thumb"))
        assert len(api.get(f"/api/photos/{photo}")["files"]) >= 1


def test_contents_tells_which_photos_a_batch_holds(api: Api) -> None:
    def contents() -> dict[int, str]:
        rows = api.get(f"/api/libraries/{api.lib.lib}/holding")["batches"]
        out = {int(b["id"]): str(b["contents"]) for b in rows}
        for batch, value in out.items():
            assert api.get(f"/api/batches/{batch}/photos", limit=1)["contents"] == value
        return out

    first = _move(api.lib, [api.lib.m.no_exif[0], "sidecars/IMG_0010.JPG"])
    second = _move(api.lib, [api.lib.m.raw_only[0]])
    before = contents()
    assert before == contents()
    assert len(set(before.values())) == 2
    assert all(re.fullmatch("[0-9a-f]{32}", c) for c in before.values())
    photo = api.lib.photo_of("sidecars/IMG_0010.JPG")
    put_back(api.lib.cat, first, [photo])
    after = contents()
    assert (after[first] != before[first], after[second]) == (True, before[second])
    assert "contents" not in api.get(f"/api/libraries/{api.lib.lib}/photos")


def test_a_held_photo_never_shows_a_newer_file(api: Api) -> None:
    """Something else now sits where it was. Its preview must not be that."""
    rel = api.lib.m.no_exif[0]
    photo = api.lib.photo_of(rel)
    _move(api.lib, [rel])
    shutil.copy2(api.lib.path(api.lib.m.rotated[0]), api.lib.path(rel))
    _refused(api.http.get(f"/api/photos/{photo}/preview"), 404, "no_picture")


# --- Notices -------------------------------------------------------------------------------


def test_notices(api: Api) -> None:
    path = f"/api/libraries/{api.lib.lib}/notices"
    assert api.get(path) == {"busy": False, "notices": []}
    rel = api.lib.m.no_exif[0]
    batch = _move(api.lib, [rel])
    api.lib.path(rel).write_bytes(b"in the way")
    [notice] = notices(api.lib.cat, api.lib.lib)
    assert api.get(path) == {
        "busy": False,
        "notices": [
            {
                "kind": "name_taken",
                "batch_id": batch,
                "photo_ids": [api.lib.photo_of(rel)],
                "message": notice.message,
            }
        ],
    }


@pytest.fixture
def removal(seen: Api) -> Iterator[Callable[[], None]]:
    """Starts a removal that holds the move lock until the test ends."""
    ctx = seen.ctx
    has_lock, leave = threading.Event(), threading.Event()

    def work(control: JobControl) -> dict[str, object]:
        with MOVE_LOCK:
            has_lock.set()
            assert leave.wait(30)
        return {}

    def start() -> None:
        ctx.jobs.start("move", seen.lib.lib, work, stoppable=False)
        assert has_lock.wait(30)

    yield start
    leave.set()
    _until(lambda: not ctx.jobs.removal_running(), "the removal to end")


BUSY = {"busy": True, "notices": []}


def test_notices_dont_wait_for_a_removal(seen: Api, removal: Callable[[], None]) -> None:
    removal()
    with ThreadPoolExecutor(1) as pool:
        path = f"/api/libraries/{seen.lib.lib}/notices"
        assert pool.submit(seen.get, path).result(timeout=10) == BUSY


def test_a_removal_that_starts_while_notices_are_asked_for(
    seen: Api, removal: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = seen.ctx.jobs.removal_running
    asked = 0

    def removal_running() -> bool:
        nonlocal asked
        asked += 1
        if asked == 1:  # nothing runs yet; then the removal is first to the lock
            removal()
            return False
        return real()

    monkeypatch.setattr(seen.ctx.jobs, "removal_running", removal_running)
    path = f"/api/libraries/{seen.lib.lib}/notices"
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(seen.get, path).result(timeout=10) == BUSY


def test_notices_wait_for_each_other(seen: Api) -> None:
    """Another page reading its notices holds the lock too. That isn't a removal."""
    path = f"/api/libraries/{seen.lib.lib}/notices"
    with ThreadPoolExecutor(1) as pool:
        with MOVE_LOCK:
            answer = pool.submit(seen.get, path)
            time.sleep(0.3)
            assert not answer.done()
        assert answer.result(timeout=30) == {"busy": False, "notices": []}


# --- A library that can't be reached, and what reading may change ----------------------------


def _every_get(api: Api) -> list[str]:
    library = f"/api/libraries/{api.lib.lib}"
    photo = api.lib.photo_of(api.lib.m.bursts[0].frames[0])
    names = ("photos", "photo-filters", "piles", "copies", "soft", "holding", "notices")
    paths = [f"{library}/{n}" for n in names]
    paths += [f"/api/photos/{photo}{end}" for end in ("", "/thumb", "/preview", "/full")]
    batches = api.lib.cat.conn.execute("SELECT id FROM batches")
    paths += [f"/api/batches/{r[0]}/photos" for r in batches]
    return [*paths, "/api/status", "/api/job", "/api/libraries", "/api/folders", "/api/drives"]


def test_an_unreachable_library(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "default_workers", lambda: 0)
    _move(api.lib, [api.lib.m.no_exif[0]])
    before = api.all("photos", "photos", limit=500)
    api.lib.root.rename(api.lib.root.with_name("unplugged"))
    assert api.http.post(f"/api/libraries/{api.lib.lib}/update").status_code == 202
    _until(lambda: api.get("/api/status")["job"]["state"] != "running", "the update to end")
    job = api.get("/api/status")["job"]
    unreachable = f"Culler can't reach {api.lib.root}. Connect the drive and try again."
    assert (job["state"], job["error"]) == ("failed", unreachable)
    [row] = api.get("/api/libraries")["libraries"]
    assert (row["reachable"], row["photos"]) == (False, len(before))
    assert api.all("photos", "photos", limit=500) == before
    _picture(api.http.get(f"/api/photos/{before[0]['id']}/thumb"))
    _refused(api.http.get(f"/api/photos/{before[0]['id']}/preview"), 404, "no_picture")
    for path in _every_get(api):
        assert api.http.get(path).status_code < 500, path


def test_reading_changes_nothing(api: Api) -> None:
    _move(api.lib, [api.lib.m.no_exif[0]])
    assert walk(api.lib.root).files
    files = snapshot(api.lib.root)
    rows = list(api.lib.cat.conn.iterdump())
    for path in _every_get(api):
        assert api.http.get(path).status_code == 200, path
    assert _add(api.http, api.lib.root).status_code == 200
    assert snapshot(api.lib.root) == files
    assert list(api.lib.cat.conn.iterdump()) == rows
