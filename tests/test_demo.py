"""The README demo pipeline (scripts/make_demo.py): pure parts only.

No network, no ffmpeg, no browser and no `culler` process, so these run everywhere in CI.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

import pytest
from PIL import Image

from scripts.demo import fetch, manifest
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
