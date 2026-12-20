"""The demo photo manifest, scripts/demo/pexels.json (Rulings D2-D4).

Each photo is a Pexels photo: its id, page, direct download link, photographer, the sha256 of
the downloaded file (null until `make_demo.py fetch --record`), and its role in the demo
library. The photos themselves are never committed.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
MANIFEST = ROOT / "scripts" / "demo" / "pexels.json"

FOLDERS = ("2026-06 Lisbon", "2026-07 Coast", "2026-08 Garden")
ROLES = ("burst", "soft_alone", "copy", "keeper")
COUNTS = {"burst": 6, "soft_alone": 2, "copy": 3, "keeper": 19}
SOFT_FRAMES = 2
HERO_TILES = 16
URL_PREFIX = "https://images.pexels.com/photos/"
PAGE_PREFIX = "https://www.pexels.com/photo/"


@dataclass(frozen=True)
class Photo:
    id: int
    page: str
    url: str
    photographer: str
    photographer_url: str
    sha256: str | None
    alt: str
    folder: str
    role: str
    burst: int | None = None
    frames: int | None = None
    soft_frame: bool | None = None


@dataclass(frozen=True)
class Hero:
    piles: tuple[tuple[int, ...], ...]
    soft: tuple[int, ...]
    copy: int
    loose: tuple[int, ...]
    pick: int


@dataclass(frozen=True)
class Manifest:
    source: str
    note: str
    photos: tuple[Photo, ...]
    hero: Hero


def _photo(raw: dict[str, Any]) -> Photo:
    return Photo(
        id=int(raw["id"]),
        page=str(raw["page"]),
        url=str(raw["url"]),
        photographer=str(raw["photographer"]),
        photographer_url=str(raw["photographer_url"]),
        sha256=raw.get("sha256"),
        alt=str(raw["alt"]),
        folder=str(raw["folder"]),
        role=str(raw["role"]),
        burst=raw.get("burst"),
        frames=raw.get("frames"),
        soft_frame=raw.get("soft_frame"),
    )


def load(path: Path = MANIFEST) -> Manifest:
    raw = json.loads(path.read_text(encoding="utf-8"))
    hero = raw["hero"]
    return Manifest(
        source=str(raw["source"]),
        note=str(raw["note"]),
        photos=tuple(_photo(p) for p in raw["photos"]),
        hero=Hero(
            piles=tuple(tuple(int(i) for i in pile) for pile in hero["piles"]),
            soft=tuple(int(i) for i in hero["soft"]),
            copy=int(hero["copy"]),
            loose=tuple(int(i) for i in hero["loose"]),
            pick=int(hero["pick"]),
        ),
    )


def save_sha(path: Path, shas: dict[int, str]) -> None:
    """Write each photo's sha256 into the manifest, leaving everything else as it is."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    for photo in raw["photos"]:
        if int(photo["id"]) in shas:
            photo["sha256"] = shas[int(photo["id"])]
    path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def hero_tiles(hero: Hero) -> int:
    """Tiles on the hero's stage: every pile frame, the soft ones, the copy twice, the loose."""
    return sum(len(pile) for pile in hero.piles) + len(hero.soft) + 2 + len(hero.loose)


def _photo_problems(p: Photo) -> list[str]:
    name = f"photo {p.id} ({p.page})"
    found: list[str] = []
    if not p.url.startswith(URL_PREFIX):
        found.append(f"{name}: url must be a direct link on images.pexels.com")
    elif f"/photos/{p.id}/" not in p.url:
        found.append(f"{name}: url is for another photo")
    if not p.page.startswith(PAGE_PREFIX):
        found.append(f"{name}: page must be a www.pexels.com/photo/ link")
    if not p.photographer or not p.photographer_url.startswith("https://www.pexels.com/@"):
        found.append(f"{name}: photographer and their Pexels profile are needed")
    if p.folder not in FOLDERS:
        found.append(f"{name}: folder {p.folder!r} is not one of {', '.join(FOLDERS)}")
    if p.role not in ROLES:
        found.append(f"{name}: role {p.role!r} is not one of {', '.join(ROLES)}")
    if p.role == "burst":
        if p.burst is None or not 1 <= p.burst <= COUNTS["burst"]:
            found.append(f"{name}: burst must be 1-{COUNTS['burst']}")
        if p.frames is None or not 3 <= p.frames <= 5:
            found.append(f"{name}: frames must be 3-5")
        if p.soft_frame is None:
            found.append(f"{name}: soft_frame must be true or false")
    elif p.burst is not None or p.frames is not None or p.soft_frame is not None:
        found.append(f"{name}: burst, frames and soft_frame are only for bursts")
    if p.sha256 is not None and len(p.sha256) != 64:
        found.append(f"{name}: sha256 must be 64 hex digits")
    return found


def _hero_problems(m: Manifest, by_id: dict[int, Photo]) -> list[str]:
    hero = m.hero
    found: list[str] = []

    def role_of(pid: int) -> str | None:
        return by_id[pid].role if pid in by_id else None

    tiles = hero_tiles(hero)
    if tiles != HERO_TILES:
        found.append(f"hero: {tiles} hero tiles, expected {HERO_TILES}")
    if len(hero.piles) != 3:
        found.append(f"hero: {len(hero.piles)} piles, expected 3")
    for pile in hero.piles:
        if len(set(pile)) != 1 or role_of(pile[0]) != "burst":
            found.append(f"hero: pile {list(pile)} must be frames of one burst photo")
    if len({pile[0] for pile in hero.piles if pile}) != len(hero.piles):
        found.append("hero: the piles must come from different bursts")
    for pid in hero.soft:
        if role_of(pid) != "soft_alone":
            found.append(f"hero: soft tile {pid} is not a soft_alone photo")
    if role_of(hero.copy) != "copy":
        found.append(f"hero: copy tile {hero.copy} is not a copy photo")
    for pid in hero.loose:
        if role_of(pid) != "keeper":
            found.append(f"hero: loose tile {pid} is not a keeper")
    if not hero.piles or hero.pick not in hero.piles[-1]:
        found.append(f"hero: pick {hero.pick} is not in the last pile")
    return found


def problems(m: Manifest) -> list[str]:
    """Everything wrong with the manifest under Rulings D2-D4 (empty when all is well)."""
    found: list[str] = []
    for pid, n in Counter(p.id for p in m.photos).items():
        if n > 1:
            found.append(f"duplicate id {pid}")
    for p in m.photos:
        found += _photo_problems(p)

    roles = Counter(p.role for p in m.photos)
    for role, want in COUNTS.items():
        if roles[role] != want:
            found.append(f"{roles[role]} {role} photos, expected {want}")
    bursts = [p for p in m.photos if p.role == "burst"]
    numbers = sorted(p.burst for p in bursts if p.burst is not None)
    if len(set(numbers)) != len(numbers):
        found.append(f"burst numbers repeat: {numbers}")
    soft_frames = sum(1 for p in bursts if p.soft_frame)
    if soft_frames != SOFT_FRAMES:
        found.append(f"{soft_frames} bursts with a soft frame, expected {SOFT_FRAMES}")
    for folder in FOLDERS:
        here = [p for p in m.photos if p.folder == folder]
        if not any(p.role == "burst" for p in here):
            found.append(f"folder {folder}: needs at least one burst")
        if not any(p.role == "soft_alone" or p.soft_frame for p in here):
            found.append(f"folder {folder}: needs at least one soft photo")

    found += _hero_problems(m, {p.id: p for p in m.photos})
    return found
