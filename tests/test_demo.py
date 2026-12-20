"""The README demo pipeline (scripts/make_demo.py): pure parts only.

No network, no ffmpeg, no browser and no `culler` process, so these run everywhere in CI.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import io
import itertools
import json
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable
from datetime import datetime, time
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
import pytest
from PIL import Image
from PIL.ExifTags import IFD, Base

from scripts import make_demo
from scripts.demo import (
    DemoError,
    app,
    clips,
    credits,
    encode,
    fetch,
    frames,
    library,
    logo,
    manifest,
    verify,
)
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


# --- the logo and CREDITS.md (D10, D11) --------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
TOKENS = ROOT / "culler" / "web" / "tokens.css"
FONT = ROOT / "culler" / "web" / "fonts" / "NunitoSans.woff2"
SVG = "{http://www.w3.org/2000/svg}"


def test_read_tokens() -> None:
    tokens = logo.read_tokens(TOKENS.read_text(encoding="utf-8"))
    assert set(tokens) == {"light", "dark"}
    assert tokens["light"]["--ink"] != tokens["dark"]["--ink"]
    assert tokens["light"]["--ink"].startswith("#")
    assert tokens["light"]["--sun"].startswith("#")
    assert tokens["dark"]["--sun"] == tokens["light"]["--sun"]


def test_read_tokens_ignores_comments() -> None:
    css = (
        ':root,\n[data-theme="light"] { --ink: #111111; /* x: y */ --sun: #222222; }\n'
        '[data-theme="dark"] { --ink: #eeeeee; --sun: #222222; }'
    )
    assert logo.read_tokens(css) == {
        "light": {"--ink": "#111111", "--sun": "#222222"},
        "dark": {"--ink": "#eeeeee", "--sun": "#222222"},
    }


def _logo() -> str:
    return logo.render_logo(TOKENS, FONT)


def test_logo_is_self_contained() -> None:
    svg = _logo()
    root = ET.fromstring(svg)
    assert root.tag == f"{SVG}svg"
    assert "data:font/woff2;base64," in svg
    # The font licence in <metadata> quotes web addresses as text; nothing else may.
    drawn = re.sub(r"<metadata>.*?</metadata>", "", svg, flags=re.S)
    assert "<metadata>" in svg and "<metadata>" not in drawn
    assert "http" not in drawn.replace("http://www.w3.org/2000/svg", "")
    assert "<image" not in svg
    assert "@import" not in svg
    assert "href" not in svg.replace("url(#", "")


def test_logo_embeds_the_bundled_font() -> None:
    svg = _logo()
    encoded = svg.split("data:font/woff2;base64,", 1)[1].split(")", 1)[0].strip("'\"")
    assert base64.b64decode(encoded) == FONT.read_bytes()


def test_logo_colours_come_from_tokens() -> None:
    svg = _logo()
    tokens = logo.read_tokens(TOKENS.read_text(encoding="utf-8"))
    style = "".join(e.text or "" for e in ET.fromstring(svg).iter(f"{SVG}style"))
    light, _, dark = style.partition("prefers-color-scheme: dark")
    assert dark, "no dark rule"
    assert f"fill: {tokens['light']['--ink']}" in light
    assert f"fill: {tokens['light']['--sun']}" in light
    assert f"fill: {tokens['dark']['--ink']}" in dark
    assert tokens["light"]["--ink"] not in dark
    hexes = set(re.findall(r"#[0-9a-fA-F]{3,8}\b", svg))
    allowed = {tokens["light"]["--ink"], tokens["dark"]["--ink"], tokens["light"]["--sun"]}
    assert hexes <= allowed


def test_logo_says_culler() -> None:
    root = ET.fromstring(_logo())
    texts = ["".join(t.itertext()).strip() for t in root.iter(f"{SVG}text")]
    assert texts == ["Culler"]
    assert root.get("aria-label") == "Culler"
    assert root.findtext(f"{SVG}title") == "Culler"


def test_logo_carries_the_font_licence() -> None:
    root = ET.fromstring(_logo())
    meta = "".join(root.find(f"{SVG}metadata").itertext())  # type: ignore[union-attr]
    licence = (FONT.parent / "OFL.txt").read_text(encoding="utf-8")
    assert licence.strip() in meta
    assert "Copyright 2016 The Nunito Sans Project Authors" in meta


def _credit_photo(pid: int, photographer: str, alt: str) -> Photo:
    return dataclasses.replace(
        _photo(pid),
        photographer=photographer,
        photographer_url=f"https://www.pexels.com/@{photographer.split()[0].lower()}/",
        alt=alt,
    )


def test_credits_lists_every_photographer() -> None:
    m = manifest.load()
    small = dataclasses.replace(
        m,
        photos=(
            _credit_photo(3, "Zoe Ray", "A gull over waves"),
            _credit_photo(1, "anna Bell", "A red door"),
            _credit_photo(2, "Ben Cole", "Lemons on a plate"),
        ),
    )
    text = credits.render_credits(small)
    lines = text.splitlines()
    assert lines[0] == "# Demo photos"
    photo_lines = [ln for ln in lines if "([on Pexels](" in ln]
    assert photo_lines == [
        "- A red door, by [anna Bell](https://www.pexels.com/@anna/)"
        " ([on Pexels](https://www.pexels.com/photo/test-1/))",
        "- Lemons on a plate, by [Ben Cole](https://www.pexels.com/@ben/)"
        " ([on Pexels](https://www.pexels.com/photo/test-2/))",
        "- A gull over waves, by [Zoe Ray](https://www.pexels.com/@zoe/)"
        " ([on Pexels](https://www.pexels.com/photo/test-3/))",
    ]
    flat = " ".join(lines)
    assert "Pexels licence" in flat
    assert "not made by" in flat and "not owned by" in flat
    assert "original photo files are not in this repository" in flat
    assert lines[-1].startswith("The logo and the hero use Nunito Sans")
    assert "SIL Open Font License" in lines[-1]
    assert "culler/web/fonts/OFL.txt" in lines[-1]
    assert text.endswith("\n")


def test_credits_cover_the_manifest() -> None:
    m = manifest.load()
    text = credits.render_credits(m)
    for p in m.photos:
        assert f"([on Pexels]({p.page}))" in text
    assert text.count("([on Pexels](") == len(m.photos)


# --- encode (Task 4, D15) --------------------------------------------------------------------

HERO_START = encode.GifSettings(fps=15, colours=256, width=1280)


def test_ladder_order() -> None:
    assert encode.ladder(HERO_START, 960) == [
        encode.GifSettings(15, 256, 1280),
        encode.GifSettings(12, 256, 1280),
        encode.GifSettings(12, 128, 1280),
        encode.GifSettings(12, 128, 960),
    ]


def test_ladder_exhausted_names_file(tmp_path: Path) -> None:
    out = tmp_path / "hero-light.gif"
    out.write_bytes(b"the old file")
    cap = 1000
    calls: list[list[str]] = []

    def too_big(args: list[str]) -> None:
        calls.append(args)
        Path(args[-1]).write_bytes(b"x" * (cap + 1))

    with pytest.raises(DemoError) as caught:
        encode.make_gif(tmp_path / "frames", out, cap, HERO_START, 960, frames=True, run=too_big)
    message = str(caught.value)
    assert str(out) in message
    assert str(cap + 1) in message and str(cap) in message
    assert len(calls) == 4  # every rung tried, in order
    assert out.read_bytes() == b"the old file"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hero-light.gif"]  # no .part left


def test_make_gif_stops_at_the_first_rung_that_fits(tmp_path: Path) -> None:
    out = tmp_path / "hero-dark.gif"
    cap = 1000
    sizes = iter([cap + 5, cap - 5])

    def shrinking(args: list[str]) -> None:
        Path(args[-1]).write_bytes(b"x" * next(sizes))

    used = encode.make_gif(tmp_path, out, cap, HERO_START, 960, frames=True, run=shrinking)
    assert used == encode.GifSettings(12, 256, 1280)
    assert out.stat().st_size == cap - 5
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hero-dark.gif"]


def test_gif_args_palette(tmp_path: Path) -> None:
    src = tmp_path / "hero-light"
    out = tmp_path / "hero-light.gif.part"
    args = encode.gif_args(src, out, HERO_START, frames=True)
    joined = " ".join(args)
    assert "palettegen=max_colors=256" in joined
    assert "paletteuse" in joined
    assert "fps=15" in joined and "scale=1280:-1" in joined
    assert args[args.index("-loop") + 1] == "0"
    assert args[args.index("-framerate") + 1] == "30"
    assert args[args.index("-i") + 1] == str(src / "%04d.png")
    assert args[-1] == str(out)
    video = encode.gif_args(tmp_path / "clip.webm", out, HERO_START, frames=False)
    assert "-framerate" not in video
    assert video[video.index("-i") + 1] == str(tmp_path / "clip.webm")


def test_mp4_args(tmp_path: Path) -> None:
    src = tmp_path / "hero-light"
    out = tmp_path / "hero-light.mp4.part"
    args = encode.mp4_args(src, out, 23, 1281, frames=True)
    assert args[args.index("-c:v") + 1] == "libx264"
    assert args[args.index("-crf") + 1] == "23"
    assert args[args.index("-pix_fmt") + 1] == "yuv420p"
    assert args[args.index("-movflags") + 1] == "+faststart"
    assert "-an" in args
    assert "scale=1280:-2" in " ".join(args)  # even width and height
    assert args[args.index("-i") + 1] == str(src / "%04d.png")
    assert args[-1] == str(out)


def test_make_mp4_climbs_the_crf_ladder(tmp_path: Path) -> None:
    out = tmp_path / "hero-light.mp4"
    crfs: list[str] = []

    def runner(args: list[str]) -> None:
        crf = args[args.index("-crf") + 1]
        crfs.append(crf)
        Path(args[-1]).write_bytes(b"x" * (50 if crf == "28" else 200))

    assert encode.make_mp4(tmp_path, out, 1280, frames=True, cap=100, run=runner) == 28
    assert crfs == ["23", "26", "28"]
    assert out.stat().st_size == 50


def test_missing_ffmpeg_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(DemoError) as caught:
        encode.ffmpeg()
    assert str(caught.value) == (
        "ffmpeg is needed to make the GIFs and MP4s. Install it (macOS: `brew install ffmpeg`)"
        " and run this step again."
    )


def test_check_duration_bounds(tmp_path: Path) -> None:
    clip = tmp_path / "hero-light.gif"
    encode.check_duration(clip, 5.0, 7.0, probe=lambda p: 6.4)
    encode.check_duration(clip, 5.0, 7.0, probe=lambda p: 5.0)
    for bad in (4.9, 7.1):

        def probe(p: Path, seconds: float = bad) -> float:
            return seconds

        with pytest.raises(DemoError) as caught:
            encode.check_duration(clip, 5.0, 7.0, probe=probe)
        assert str(clip) in str(caught.value)


def test_hero_uses_tokens_only() -> None:
    """The hero's colours, type and radii come from tokens.css (docs/CONTRIBUTING.md §4): no hex value
    and no px font size typed in its stylesheet or script."""
    folder = Path(__file__).resolve().parent.parent / "scripts" / "demo"
    css = (folder / "hero.css").read_text(encoding="utf-8")
    js = (folder / "hero.js").read_text(encoding="utf-8")
    for text in (css, js):
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", text)
        assert not re.search(r"font-size:\s*\d", text)
    html = (folder / "hero.html").read_text(encoding="utf-8")
    assert "../../culler/web/tokens.css" in html


def test_make_gif_and_mp4_check_the_part_first(tmp_path: Path) -> None:
    """A file that fits its cap but fails its check (its length) never replaces the old one."""
    for name in ("clip-soft.gif", "clip-soft.mp4"):
        out = tmp_path / name
        out.write_bytes(b"the old file")
        checked: list[Path] = []

        def wrong_length(path: Path, checked: list[Path] = checked) -> None:
            checked.append(path)
            raise DemoError(f"{path} lasts 9.00 s")

        def small(args: list[str]) -> None:
            Path(args[-1]).write_bytes(b"x" * 10)

        with pytest.raises(DemoError):
            if name.endswith(".gif"):
                encode.make_gif(
                    tmp_path,
                    out,
                    100,
                    HERO_START,
                    800,
                    frames=False,
                    run=small,
                    check=wrong_length,
                )
            else:
                encode.make_mp4(tmp_path, out, 1440, frames=False, run=small, check=wrong_length)
        assert checked == [out.with_name(name + ".part")]
        assert out.read_bytes() == b"the old file"
        assert not out.with_name(name + ".part").exists()


# --- clips and stills (Task 5, D17, D18) -----------------------------------------------------


def test_recorder_refuses_empty() -> None:
    """Review Focus 5: Empty on a real Culler would reach the real Trash. The recorder's route
    guard aborts it, and the run fails afterwards."""
    for path in ("/api/batches/3/empty", "/empty?x=1", "http://127.0.0.1:8123/api/batches/1/empty"):
        assert clips.EMPTY.search(path), path
    for path in ("/api/libraries/1/holding", "/api/emptying", "/empty-ish", "/api/job"):
        assert not clips.EMPTY.search(path), path

    routes: list[tuple[re.Pattern[str], Callable[[Any], None]]] = []

    class Context:
        def route(self, pattern: re.Pattern[str], handler: Callable[[Any], None]) -> None:
            routes.append((pattern, handler))

    class Route:
        aborted = False

        class request:  # Playwright's shape
            url = "http://127.0.0.1:8123/api/batches/3/empty"

        def abort(self) -> None:
            self.aborted = True

    context = Context()
    clips.guard_routes(context)  # type: ignore[arg-type]
    clips.check_guard(context)  # type: ignore[arg-type]  # nothing refused yet: fine
    [(pattern, handler)] = routes
    assert pattern is clips.EMPTY
    route = Route()
    handler(route)
    assert route.aborted
    with pytest.raises(DemoError) as caught:
        clips.check_guard(context)  # type: ignore[arg-type]
    assert "/api/batches/3/empty" in str(caught.value)


def test_trim_args(tmp_path: Path) -> None:
    src, out = tmp_path / "recording.webm", tmp_path / "bursts.mp4"
    args = clips.trim_args(src, out, 12.25, 17.0)
    assert args[args.index("-ss") + 1] == "12.250"
    assert args[args.index("-to") + 1] == "17.000"
    assert args.index("-ss") < args.index("-i") and args.index("-to") < args.index("-i")
    assert args[args.index("-i") + 1] == str(src)
    assert "-an" in args
    assert args[-1] == str(out)
    clips.trim_args(src, out, 1.0, 5.0)  # 4 s and 6 s are fine
    clips.trim_args(src, out, 1.0, 7.0)
    for start, end in ((1.0, 4.9), (1.0, 7.1), (5.0, 5.0)):
        with pytest.raises(DemoError) as caught:
            clips.trim_args(src, out, start, end)
        assert "4-6 s" in str(caught.value)


def test_recorder_marks_seconds_from_the_start() -> None:
    now = iter([100.0, 101.5, 104.25])

    class Page:
        def wait_for_timeout(self, ms: float) -> None:
            pass

    rec = clips.Recorder(Page(), clock=lambda: next(now))  # type: ignore[arg-type]
    rec.mark("bursts-start")
    rec.mark("bursts-end")
    assert rec.marks == {"bursts-start": 1.5, "bursts-end": 4.25}
    assert rec.span("bursts") == (1.5, 4.25)


def test_still_is_saved_at_the_old_size() -> None:
    shot = Image.new("RGB", (2880, 1800), (200, 100, 50))
    small = clips.fit_still(shot)
    assert small.size == (1200, 750)
    with pytest.raises(DemoError):
        clips.fit_still(Image.new("RGB", (2880, 1700)))


def test_pointer_is_styled_only_through_element_style() -> None:
    """D17: the pointer keeps the app's CSP as it is: no style element, no style attribute, no
    hex colour, and it never sends a request."""
    js = (Path(__file__).resolve().parent.parent / "scripts" / "demo" / "pointer.js").read_text(
        encoding="utf-8"
    )
    assert "element.style" in js or ".style" in js
    for banned in ('createElement("style")', 'setAttribute("style"', "fetch(", "XMLHttpRequest"):
        assert banned not in js, banned
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", js)


def test_review_option_on_either_side() -> None:
    parser = make_demo.parser()
    review = Path("review")
    assert parser.parse_args(["hero", "--review", "review"]).review == review
    assert parser.parse_args(["--review", "review", "clips"]).review == review
    assert parser.parse_args(["--review", "review"]).review == review
    assert parser.parse_args(["stills"]).review is None
    assert parser.parse_args(["encode", "--only", "clips"]).only == "clips"


def test_all_runs_every_step() -> None:
    assert [step.__name__ for step in make_demo.ALL] == ["_hero", "_clips", "_stills", "_encode"]


def test_clip_gif_caps() -> None:
    """Compare's GIF may take 8 MB (the user, 2026-12-20); every other clip keeps 6 MB."""
    assert encode.clip_gif_cap("compare") == 8 * encode.MB
    for name in ("bursts", "soft", "holding"):
        assert encode.clip_gif_cap(name) == 6 * encode.MB


def test_short_temp_session_folder() -> None:
    """The stills' library sits in a short folder, so the picker's path reads well."""
    assert clips.SESSION_PREFIX == "Culler demo "
    assert clips.library_in(Path("/tmp/x")) == Path("/tmp/x/home/Pictures/Summer 2026")


@pytest.mark.skipif(not Path("/tmp").is_dir(), reason="no /tmp")
def test_also_temp_accepts_tmp_only_for_the_block() -> None:
    tmp = Path("/tmp")
    with app.also_temp(tmp):
        assert [tmp.resolve()] == app._EXTRA_TEMPS
        app.assert_temp(tmp / "Culler demo x")
        with pytest.raises(app.NotTemp):
            app.assert_temp(Path.home() / "Pictures")
    assert app._EXTRA_TEMPS == []


@pytest.mark.parametrize(
    "bad",
    [
        Path.home(),
        Path.home() / "Pictures",
        Path("/usr"),
        Path("/Volumes/Photos"),
        Path("/"),
        Path("/tmp/not-a-root"),
    ],
)
def test_also_temp_refuses_anything_but_temp_roots(bad: Path) -> None:
    with pytest.raises(app.NotTemp), app.also_temp(bad):
        pass
    assert app._EXTRA_TEMPS == []


def test_also_temp_refuses_when_home_is_inside(monkeypatch: pytest.MonkeyPatch) -> None:
    tmp = Path(tempfile.gettempdir())
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp / "me"))
    with pytest.raises(app.NotTemp), app.also_temp(tmp):
        pass


def test_also_temp_refuses_relative() -> None:
    with pytest.raises(app.NotTemp), app.also_temp(Path("relative")):
        pass
    assert app._EXTRA_TEMPS == []


def test_stills_leave_the_global_temp_dir_alone() -> None:
    assert "tempdir" not in Path(make_demo.__file__).read_text(encoding="utf-8")


def test_stills_only() -> None:
    args = make_demo.parser().parse_args(["stills", "--only", "choose-folder"])
    assert args.only == ["choose-folder"]
