"""Download the demo photos in scripts/demo/pexels.json (Ruling D5).

Files go to the git-ignored .cache/demo/pexels/{id}.jpg and are never committed. One download
at a time, with a generic User-Agent and a short pause between files, as
scripts/fetch_raw_samples.py does. A download that isn't the photo (an HTML page, a smaller
size, a truncated file) is refused and the photo named; there is no fallback photo. A file put
at the expected path by hand is accepted when its sha256 matches.
"""

from __future__ import annotations

import hashlib
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import BinaryIO, cast

from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

from scripts.demo.manifest import ROOT, Manifest, Photo

CACHE = ROOT / ".cache" / "demo" / "pexels"
USER_AGENT = "demo-photo-fetcher/1.0 (python-urllib)"
PAUSE = 0.5  # seconds between downloads
TRIES = 4
MIN_EDGE = 2400  # px, long edge (D4)
JPEG_MARKER = b"\xff\xd8\xff"
_CHUNK = 1 << 20


def photo_path(p: Photo, cache: Path = CACHE) -> Path:
    return cache / f"{p.id}.jpg"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(_CHUNK):
            h.update(block)
    return h.hexdigest()


def _open(url: str) -> BinaryIO:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return cast(BinaryIO, urllib.request.urlopen(request, timeout=60))


def _download(url: str, dest: Path, opener: Callable[[str], BinaryIO]) -> None:
    """Into a .part file, then moved into place; 2/4/8 s between tries; 403/404/410 final."""
    part = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, TRIES + 1):
        try:
            with opener(url) as resp, part.open("wb") as out:
                while block := resp.read(_CHUNK):
                    out.write(block)
            part.replace(dest)
            return
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404, 410) or attempt == TRIES:
                part.unlink(missing_ok=True)
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == TRIES:
                part.unlink(missing_ok=True)
                raise
        time.sleep(2**attempt)


def _not_the_photo(path: Path) -> str | None:
    """Why the file isn't a usable photo, or None when it is."""
    with path.open("rb") as f:
        head = f.read(len(JPEG_MARKER))
    if head != JPEG_MARKER:
        return "the download is not a JPEG (an HTML page or an error?)"
    try:
        with Image.open(path) as img:
            size = img.size
    except (UnidentifiedImageError, OSError) as exc:
        return f"the JPEG can't be read ({exc})"
    if max(size) < MIN_EDGE:
        return f"long edge {max(size)} px is under {MIN_EDGE} px (swap this photo)"
    return None


def fetch(
    photos: Sequence[Photo],
    *,
    record: bool,
    opener: Callable[[str], BinaryIO] = _open,
) -> tuple[list[str], dict[int, str]]:
    """Download what's missing and check every file.

    Returns the problems (empty when all is well) and the sha256 of each good file by id.
    Without `record` a file must match the manifest's sha256; with it, the file's sha256 is
    returned to be written into the manifest. A bad file is deleted, never left in the cache.
    """
    problems: list[str] = []
    shas: dict[int, str] = {}
    for p in photos:
        dest = photo_path(p, CACHE)
        name = f"photo {p.id} ({p.page})"
        have = sha256_of(dest) if dest.exists() else None
        good_file = have is not None and (have == p.sha256 or (record and p.sha256 is None))
        if not good_file:
            print(f"downloading {p.id}: {p.url}", flush=True)
            try:
                _download(p.url, dest, opener)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                problems.append(f"{name}: download failed: {exc}")
                continue
            finally:
                time.sleep(PAUSE)
            have = sha256_of(dest)
        why = _not_the_photo(dest)
        if why is None and not record and have != p.sha256:
            why = f"sha256 {have} does not match the manifest's {p.sha256}"
        if why is not None:
            dest.unlink(missing_ok=True)
            problems.append(f"{name}: {why}")
            continue
        assert have is not None
        shas[p.id] = have
    return problems, shas


# --- contact sheet for reviewing the picks ------------------------------------------------------

_COLS, _ROWS, _TILE, _LABEL, _PAD = 6, 5, 300, 44, 8


def _hero_ids(m: Manifest) -> set[int]:
    hero = m.hero
    return {pile[0] for pile in hero.piles} | set(hero.soft) | {hero.copy} | set(hero.loose)


def _caption(p: Photo) -> str:
    role = p.role
    if p.role == "burst":
        role = f"burst {p.burst} x{p.frames}" + (" +soft" if p.soft_frame else "")
    return f"{p.id}  {p.folder.split(' ', 1)[1]}\n{role}"


def contact_sheet(m: Manifest, out: Path) -> None:
    """A 6 x 5 grid of the photos with id, folder and role; the hero's photos outlined."""
    cell = _TILE + 2 * _PAD
    sheet = Image.new("RGB", (_COLS * cell, _ROWS * (cell + _LABEL)), "white")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=15)
    hero = _hero_ids(m)
    for i, p in enumerate(m.photos[: _COLS * _ROWS]):
        x, y = (i % _COLS) * cell, (i // _COLS) * (cell + _LABEL)
        path = photo_path(p)
        if path.exists():
            with Image.open(path) as img:
                thumb = img.convert("RGB")
                thumb.thumbnail((_TILE, _TILE))
            ox = x + _PAD + (_TILE - thumb.width) // 2
            oy = y + _PAD + (_TILE - thumb.height) // 2
            sheet.paste(thumb, (ox, oy))
            if p.id in hero:
                width = 8 if p.id == m.hero.pick else 5
                box = (ox - 4, oy - 4, ox + thumb.width + 3, oy + thumb.height + 3)
                draw.rectangle(box, outline="orange", width=width)
        else:
            draw.rectangle((x + _PAD, y + _PAD, x + _PAD + _TILE, y + _PAD + _TILE), outline="red")
        label = _caption(p) + ("  [hero pick]" if p.id == m.hero.pick else "")
        label += "  [hero]" if p.id in hero and p.id != m.hero.pick else ""
        draw.multiline_text((x + _PAD, y + cell - 2), label, fill="black", font=font)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
