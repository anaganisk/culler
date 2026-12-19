"""The README demo pipeline (scripts/make_demo.py): pure parts only.

No network, no ffmpeg, no browser and no `culler` process, so these run everywhere in CI.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import itertools
import json
import shutil
import tempfile
from collections import Counter
from collections.abc import Callable
from datetime import datetime, time
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
import pytest
from PIL import Image
from PIL.ExifTags import IFD, Base

from scripts.demo import app, fetch, frames, library, manifest, verify
from scripts.demo.manifest import Hero, Manifest, Photo


def _jpeg(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (90, 120, 150)).save(buf, "JPEG", quality=80)
    return buf.getvalue()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _photo(pid: int = 101, sha: str | None = None) -> Photo:
    return Photo(
        id=pid,
        page=f"https://www.pexels.com/photo/test-{pid}/",
        url=f"https://images.pexels.com/photos/{pid}/pexels-photo-{pid}.jpeg?w=3000",
        photographer="Someone",
        photographer_url="https://www.pexels.com/@someone/",
        sha256=sha,
        alt="A test photo",
        folder="2026-06 Lisbon",
        role="keeper",
    )


def _opener(data: bytes, calls: list[str] | None = None) -> Callable[[str], BinaryIO]:
    def open_(url: str) -> BinaryIO:
        if calls is not None:
            calls.append(url)
        return io.BytesIO(data)

    return open_


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temp cache in place of .cache/demo/pexels, and no pause between files."""
    root = tmp_path / "pexels"
    monkeypatch.setattr(fetch, "CACHE", root)
    monkeypatch.setattr(fetch, "PAUSE", 0.0)
    return root


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


# --- the manifest ------------------------------------------------------------------------------


def test_manifest_is_valid() -> None:
    m = manifest.load()
    assert manifest.problems(m) == []
    assert len(m.photos) == 30


def test_manifest_problems() -> None:
    m = manifest.load()
    photos = list(m.photos)
    # 5 bursts: the 6th burst photo becomes a keeper.
    sixth = next(p for p in photos if p.burst == 6)
    photos[photos.index(sixth)] = dataclasses.replace(
        sixth, role="keeper", burst=None, frames=None, soft_frame=None
    )
    # A duplicate id, and a URL that isn't on images.pexels.com.
    keepers = [i for i, p in enumerate(photos) if p.role == "keeper"]
    photos[keepers[0]] = dataclasses.replace(photos[keepers[0]], id=photos[keepers[1]].id)
    photos[keepers[2]] = dataclasses.replace(
        photos[keepers[2]], url="https://example.com/photo.jpeg"
    )
    # 15 hero tiles (a pile of 2) and a pick that isn't in a pile.
    piles = (m.hero.piles[0], m.hero.piles[1], m.hero.piles[2][:2])
    hero = dataclasses.replace(m.hero, piles=piles, pick=m.hero.loose[0])
    found = manifest.problems(dataclasses.replace(m, photos=tuple(photos), hero=hero))
    text = "\n".join(found)
    assert "5 burst" in text
    assert f"duplicate id {photos[keepers[1]].id}" in text
    assert "images.pexels.com" in text
    assert "15 hero tiles" in text
    assert "pick" in text


# --- fetch -------------------------------------------------------------------------------------


def test_fetch_refuses_html(cache: Path) -> None:
    photo = _photo()
    html = b"<!DOCTYPE html><html><body>Just a moment...</body></html>"
    problems, shas = fetch.fetch([photo], record=False, opener=_opener(html))
    assert len(problems) == 1
    assert str(photo.id) in problems[0]
    assert photo.page in problems[0]
    assert shas == {}
    assert _files(cache) == []


def test_fetch_refuses_wrong_sha(cache: Path) -> None:
    photo = _photo(sha="0" * 64)
    problems, shas = fetch.fetch([photo], record=False, opener=_opener(_jpeg(3000, 2000)))
    assert len(problems) == 1
    assert "sha256" in problems[0]
    assert str(photo.id) in problems[0] and photo.page in problems[0]
    assert shas == {}
    assert _files(cache) == []


def test_fetch_record_returns_shas(cache: Path) -> None:
    data = _jpeg(3000, 2000)
    photos = [_photo(101), _photo(102, sha="0" * 64)]
    problems, shas = fetch.fetch(photos, record=True, opener=_opener(data))
    assert problems == []
    assert shas == {101: _sha(data), 102: _sha(data)}
    assert fetch.photo_path(photos[0], cache).read_bytes() == data
    assert [p.name for p in _files(cache)] == ["101.jpg", "102.jpg"]


def test_fetch_skips_a_good_file(cache: Path) -> None:
    data = _jpeg(3000, 2000)
    photo = _photo(sha=_sha(data))
    path = fetch.photo_path(photo, cache)
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    calls: list[str] = []
    problems, shas = fetch.fetch([photo], record=False, opener=_opener(b"", calls))
    assert problems == []
    assert calls == []
    assert shas == {photo.id: _sha(data)}


def test_fetch_refuses_small(cache: Path) -> None:
    photo = _photo()
    problems, _ = fetch.fetch([photo], record=True, opener=_opener(_jpeg(2000, 1333)))
    assert len(problems) == 1
    assert "under 2400 px" in problems[0]
    assert str(photo.id) in problems[0]
    assert _files(cache) == []


def test_save_sha(tmp_path: Path) -> None:
    path = tmp_path / "pexels.json"
    raw = {"source": "s", "note": "n", "photos": [{"id": 1, "sha256": None}], "hero": {}}
    path.write_text(json.dumps(raw), encoding="utf-8")
    manifest.save_sha(path, {1: "ab" * 32})
    assert json.loads(path.read_text(encoding="utf-8"))["photos"][0]["sha256"] == "ab" * 32


def test_hero_counts_sixteen_tiles() -> None:
    hero = manifest.load().hero
    assert isinstance(hero, Hero)
    assert isinstance(manifest.load(), Manifest)
    assert manifest.hero_tiles(hero) == 16


# --- frames (D7, D8) ---------------------------------------------------------------------------


def _marker(width: int = 3000, height: int = 2000) -> Image.Image:
    """Grey, with a white square at the centre to find again."""
    img = Image.new("RGB", (width, height), (100, 100, 100))
    cx, cy = width // 2, height // 2
    img.paste((255, 255, 255), (cx - 20, cy - 20, cx + 20, cy + 20))
    return img


def _centre_of_white(img: Image.Image) -> tuple[float, float]:
    arr = np.asarray(img.convert("L"), dtype=np.float32)
    ys, xs = np.nonzero(arr > 200)
    return float(xs.mean()), float(ys.mean())


def test_fit_long_edge_never_upscales() -> None:
    small = Image.new("RGB", (2665, 1777))
    assert frames.fit_long_edge(small).size == (2665, 1777)
    big = Image.new("RGB", (4000, 6000))
    assert frames.fit_long_edge(big).size == (2000, 3000)
    assert frames.fit_long_edge(Image.new("RGB", (3000, 2000))).size == (3000, 2000)


def test_burst_frame_zero_is_identity() -> None:
    img = _marker(600, 400)
    out = frames.burst_frame(img, 0, seed=7)
    assert out.size == img.size
    assert np.array_equal(np.asarray(out), np.asarray(img))


def test_burst_frame_shift_is_1_to_3_percent() -> None:
    img = _marker()
    x0, _ = _centre_of_white(img)
    signs = []
    for index in range(1, 5):
        out = frames.burst_frame(img, index, seed=11208194)
        assert out.size == (3000, 2000)
        x, _ = _centre_of_white(out)
        assert 30 <= abs(x - x0) <= 90, (index, x - x0)
        signs.append(x > x0)
    assert signs == [signs[0], not signs[0], signs[0], not signs[0]]  # alternating


def test_exposure_within_3_percent() -> None:
    img = Image.new("RGB", (600, 400), (128, 128, 128))
    base = float(np.asarray(img).mean())
    for index in range(1, 5):
        mean = float(np.asarray(frames.burst_frame(img, index, seed=5)).mean())
        assert 0.97 * base - 0.5 <= mean <= 1.03 * base + 0.5


def test_motion_and_gaussian_soften() -> None:
    img = _marker(600, 400)  # white square x 280..319, y 180..219
    assert frames.motion_blur(img, 0).tobytes() == img.tobytes()
    assert frames.gaussian(img, 0.0).tobytes() == img.tobytes()
    moved = np.asarray(frames.motion_blur(img, 9), dtype=np.int16)[..., 0]
    assert moved.shape == (400, 600)
    assert 100 < moved[200, 321] < 255  # the edge spread sideways
    assert 100 < moved[200, 318] < 255
    assert moved[200, 300] == 255  # the middle of the square is untouched
    assert moved[178, 300] == 100  # and nothing spread up or down
    soft = np.asarray(frames.gaussian(img, 6), dtype=np.int16)[..., 0]
    assert 100 < soft[176, 300] < 255


def test_exif_has_subseconds_and_camera() -> None:
    taken = datetime(2026, 7, 19, 14, 3, 7, 340000)
    buf = io.BytesIO()
    Image.new("RGB", (60, 40)).save(buf, "JPEG", exif=frames.exif_bytes(taken))
    with Image.open(io.BytesIO(buf.getvalue())) as img:
        exif = img.getexif()
        sub = exif.get_ifd(IFD.Exif)
    assert exif[Base.Make] == "Culler Demo"
    assert exif[Base.Model] == "Camera"
    assert sub[Base.DateTimeOriginal] == "2026:07:19 14:03:07"
    assert sub[0x9291] == "340"  # SubSecTimeOriginal
    assert sub[0x9011] == "+01:00"  # OffsetTimeOriginal


# --- the library plan (D6) ---------------------------------------------------------------------


def test_plan_counts() -> None:
    m = manifest.load()
    plan = library.plan_library(m)
    kinds = Counter(p.kind for p in plan)
    bursts = [p for p in m.photos if p.role == "burst"]
    assert kinds["frame"] == sum(p.frames or 0 for p in bursts)
    assert kinds["soft"] == 4
    assert kinds["keeper"] == 19
    backup = [p for p in plan if p.rel.startswith("Backup/")]
    assert len(backup) == 3
    for copy in backup:
        original = [p for p in plan if p.source == copy.source and p is not copy]
        assert len(original) == 1
        assert original[0].rel.rsplit("/", 1)[1] == copy.rel.rsplit("/", 1)[1]
        assert original[0].taken == copy.taken
    for p in bursts:
        mine = [q for q in plan if q.source == p.id]
        assert len(mine) == (p.frames or 0) + (1 if p.soft_frame else 0)
        assert sorted(q.index for q in mine) == list(range(len(mine)))
    names = [p.rel for p in plan if not p.rel.startswith("Backup/")]
    assert len(set(names)) == len(names)
    numbers = sorted(int(rel.rsplit("DSC_", 1)[1].split(".")[0]) for rel in names)
    assert numbers == list(range(4182, 4182 + len(names)))
    assert all(rel.endswith(".JPG") for rel in names)


def test_plan_burst_gaps() -> None:
    m = manifest.load()
    plan = library.plan_library(m)
    days = {"2026-06 Lisbon": (2026, 6, 14), "2026-07 Coast": (2026, 7, 19)}
    days["2026-08 Garden"] = (2026, 8, 9)
    for p in plan:
        folder = p.rel.split("/", 1)[0]
        if folder != "Backup":
            assert (p.taken.year, p.taken.month, p.taken.day) == days[folder]
        assert time(13, 0) <= p.taken.time() <= time(17, 30)
    for photo in m.photos:
        if photo.role != "burst":
            continue
        shots = sorted((q for q in plan if q.source == photo.id), key=lambda q: q.index)
        for a, b in itertools.pairwise(shots):
            assert 0.2 <= (b.taken - a.taken).total_seconds() <= 0.5
    # Everything else is far apart: only planned frames can be linked as a burst.
    order = sorted((p for p in plan if not p.rel.startswith("Backup/")), key=lambda p: p.taken)
    for a, b in itertools.pairwise(order):
        if a.source != b.source:
            assert (b.taken - a.taken).total_seconds() > 60


def test_plan_is_deterministic() -> None:
    m = manifest.load()
    assert library.plan_library(m) == library.plan_library(m)


def test_plan_blurs() -> None:
    m = manifest.load()
    plan = library.plan_library(m)
    for p in plan:
        if p.kind == "frame":
            if p.index == 0:
                assert p.blur == frames.Blur()
            else:
                assert p.blur == frames.Blur(motion=9 if p.index == 1 else 0, gaussian=1.5)
        elif p.kind == "soft":
            assert p.blur == frames.Blur(gaussian=6.0 if p.index else 8.0)
        else:
            assert p.blur == frames.Blur()


def test_stronger_changes_only_that_burst() -> None:
    m = manifest.load()
    burst = next(p for p in m.photos if p.role == "burst" and p.burst == 3)
    plain = library.plan_library(m)
    strong = library.plan_library(m, stronger=frozenset({burst.id}))
    assert len(plain) == len(strong)
    changed = [b for a, b in zip(plain, strong, strict=True) if a != b]
    assert changed and all(p.source == burst.id for p in changed)
    for p in changed:
        if p.index == 1:
            assert p.blur == frames.Blur(motion=9, gaussian=2.5)
        else:
            assert p.blur == frames.Blur(gaussian=2.5)


def test_write_library_in_temp(tmp_path: Path) -> None:
    src = tmp_path / "cache"
    src.mkdir()
    photo = _photo(101)
    _marker(1200, 800).save(src / "101.jpg", quality=90)
    plan = [
        library.Planned("A/DSC_4182.JPG", 101, "frame", 0, datetime(2026, 6, 14, 13), photo.page),
        library.Planned(
            "A/DSC_4183.JPG",
            101,
            "frame",
            1,
            datetime(2026, 6, 14, 13, 0, 0, 300000),
            photo.page,
            frames.Blur(motion=9),
        ),
        library.Planned("A/DSC_4184.JPG", 101, "copy", 0, datetime(2026, 6, 14, 14), photo.page),
        library.Planned(
            "Backup/DSC_4184.JPG", 101, "copy", 0, datetime(2026, 6, 14, 14), photo.page
        ),
    ]
    root = tmp_path / "library"
    library.write_library(plan, root, cache=src)
    assert (root / "A" / "DSC_4184.JPG").read_bytes() == (
        root / "Backup" / "DSC_4184.JPG"
    ).read_bytes()
    with Image.open(root / "A" / "DSC_4183.JPG") as img:
        assert img.size == (1200, 800)  # never upscaled
        assert img.getexif()[Base.Make] == "Culler Demo"


def test_write_library_refuses_outside_temp() -> None:
    with pytest.raises(app.NotTemp):
        library.write_library([], Path.home() / "Pictures" / "demo")


# --- the check against Culler's answers (D9) ---------------------------------------------------


def _answers(plan: list[library.Planned]) -> tuple[list[Any], list[Any], list[Any]]:
    """What /piles, /copies and /soft would say if Culler found exactly the plan."""
    ids = {p.rel: i for i, p in enumerate(plan, start=1)}

    def card(p: library.Planned) -> dict[str, Any]:
        folder, _, name = p.rel.rpartition("/")
        return {"id": ids[p.rel], "name": name, "folder": folder, "pile_id": None}

    piles: list[Any] = []
    for source in dict.fromkeys(p.source for p in plan if p.kind == "frame"):
        shots = sorted((p for p in plan if p.source == source), key=lambda p: p.index)
        piles.append(
            {
                "id": len(piles) + 1,
                "kind": "burst",
                "pick_photo_id": ids[shots[0].rel],
                "photos": [card(p) for p in shots],
            }
        )
    copies: list[Any] = []
    for source in dict.fromkeys(p.source for p in plan if p.kind == "copy"):
        both = [p for p in plan if p.source == source and p.kind == "copy"]
        original = next(p for p in both if not p.rel.startswith("Backup/"))
        copies.append(
            {
                "id": len(copies) + 1,
                "keeper_photo_id": ids[original.rel],
                "photos": [card(p) for p in both],
            }
        )
    soft = [card(p) for p in plan if p.kind == "soft"]
    return piles, copies, soft


def test_check_passes_on_the_plan() -> None:
    plan = library.plan_library(manifest.load())
    assert verify.check(plan, *_answers(plan)) == []


def test_check_names_each_problem() -> None:
    m = manifest.load()
    plan = library.plan_library(m)
    page = {p.id: p.page for p in m.photos}

    def named(found: list[str], source: int) -> bool:
        return any(str(source) in f and page[source] in f for f in found)

    # A missing burst: its frames came back as loose photos.
    piles, copies, soft = _answers(plan)
    gone = piles.pop(2)
    source = next(p.source for p in plan if p.rel.endswith(gone["photos"][0]["name"]))
    found = verify.check(plan, piles, copies, soft)
    assert len(found) == 1 and named(found, source)

    # Our pick on frame 1.
    piles, copies, soft = _answers(plan)
    piles[0]["pick_photo_id"] = piles[0]["photos"][1]["id"]
    source = next(p.source for p in plan if p.rel.endswith(piles[0]["photos"][0]["name"]))
    found = verify.check(plan, piles, copies, soft)
    assert len(found) == 1 and named(found, source) and "pick" in found[0]

    # A fifth soft photo: a keeper with a soft background.
    piles, copies, soft = _answers(plan)
    keeper = next(p for p in plan if p.kind == "keeper")
    folder, _, name = keeper.rel.rpartition("/")
    soft.append({"id": 999, "name": name, "folder": folder, "pile_id": None})
    found = verify.check(plan, piles, copies, soft)
    assert len(found) == 1 and named(found, keeper.source) and "soft" in found[0]

    # A copy set as its own lookalikes pile is Culler's design: no problem.
    piles, copies, soft = _answers(plan)
    piles.append(
        {"id": 99, "kind": "lookalikes", "pick_photo_id": 1, "photos": copies[0]["photos"]}
    )
    assert verify.check(plan, piles, copies, soft) == []

    # But a copy set inside a bigger pile (here with a keeper) is a problem.
    keeper = next(p for p in plan if p.kind == "keeper")
    folder, _, name = keeper.rel.rpartition("/")
    piles[-1]["photos"] = [*copies[0]["photos"], {"id": 998, "name": name, "folder": folder}]
    copy = next(p for p in plan if p.kind == "copy")
    found = verify.check(plan, piles, copies, soft)
    assert named(found, copy.source) and named(found, keeper.source)


def test_burst_problem_sources() -> None:
    plan = library.plan_library(manifest.load())
    piles, copies, soft = _answers(plan)
    piles[0]["pick_photo_id"] = piles[0]["photos"][1]["id"]
    source = next(p.source for p in plan if p.rel.endswith(piles[0]["photos"][0]["name"]))
    alone = next(p for p in plan if p.kind == "soft" and p.index == 0)
    soft = [c for c in soft if not alone.rel.endswith("/" + c["name"])]
    found = verify.problems(plan, piles, copies, soft)
    assert {f.source for f in found if f.burst} == {source}
    assert any(not f.burst for f in found)


# --- the child culler's environment ------------------------------------------------------------


def test_child_env_is_all_temp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CULLER_HOME", "/Users/x")
    monkeypatch.setenv("HOME", "/Users/x")
    monkeypatch.setenv("USERPROFILE", "C:\\Users\\x")
    work = Path(tempfile.mkdtemp(prefix="culler-demo-test-"))
    try:
        env = app.child_env(work)
        temp = Path(tempfile.gettempdir()).resolve()
        for key in ("CULLER_HOME", "HOME", "USERPROFILE"):
            assert Path(env[key]).resolve().is_relative_to(temp), key
            assert Path(env[key]).resolve().is_relative_to(work.resolve()), key
        assert env["CULLER_HOME"] != env["HOME"]
        assert "/Users/x" not in env.values()
    finally:
        shutil.rmtree(work)


def test_guard_refuses_outside_temp(tmp_path: Path) -> None:
    temp = Path(tempfile.gettempdir())
    for bad in (
        Path.home(),
        Path.home() / "Pictures",
        temp,
        temp / ".." / "elsewhere",
        Path("relative"),
    ):
        with pytest.raises(app.NotTemp):
            app.assert_temp(bad)
    with pytest.raises(app.NotTemp):
        app.child_env(Path.home() / "culler-demo")
    app.assert_temp(tmp_path)  # allowed: pytest's own temp folder
