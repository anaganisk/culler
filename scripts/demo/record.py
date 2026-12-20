"""The README hero: its photo tiles and its recording, frame by frame (Rulings D13, D14).

`make_tiles` cuts the 16 hero tiles from the cached Pexels photos with the same frame helpers
as the demo library. `record_hero` opens scripts/demo/hero.html in Chromium at 1280 x 640 and
2x scale, seeks its timeline to every 30th of a second and saves each frame as a PNG; the
encode step turns those frames into the GIF and MP4.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw

from scripts.demo import DemoError, frames
from scripts.demo.fetch import CACHE, photo_path
from scripts.demo.library import SOFT_ALONE_GAUSSIAN
from scripts.demo.manifest import ROOT, Manifest

DEMO = ROOT / ".cache" / "demo"
TILES = DEMO / "hero-tiles"
FRAMES = DEMO / "frames"
PAGE = ROOT / "scripts" / "demo" / "hero.html"
TILE_EDGE = 480  # px, long edge (D13)
TILE_QUALITY = 90
WIDTH, HEIGHT = 1280, 640  # the stage, css px
DEVICE_SCALE = 2
FPS = 30
LENGTH_MS = 6400  # one loop; frame 0 again at 6400 ms, so it is not recorded twice
# The spec's beats (the design's hero timeline), for the review strip.
BEATS_MS = (0, 1500, 2500, 3500, 4500, 5000, 6000)
STRIP_MS = (0, 1500, 2300, 3000, 3800, 4600, 5200, 6000)

Scheme = Literal["light", "dark"]


def tile_plan(m: Manifest) -> list[tuple[int, str, int]]:
    """(photo id, kind, frame index) for each tile, in the order hero.js expects: the three
    piles (frames 0..2, our pick's pile last), the two soft shots, the copy twice, the three
    loose photos."""
    plan = [(pid, "frame", i) for pile in m.hero.piles for i, pid in enumerate(pile)]
    plan += [(pid, "soft", 0) for pid in m.hero.soft]
    plan += [(m.hero.copy, "copy", 0)] * 2
    plan += [(pid, "keeper", 0) for pid in m.hero.loose]
    return plan


def make_tiles(m: Manifest, out: Path = TILES, cache: Path = CACHE) -> list[Path]:
    by_id = {p.id: p for p in m.photos}
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.jpg"):
        old.unlink()
    photos: dict[int, Image.Image] = {}
    written: list[Path] = []
    made: dict[tuple[int, str, int], Path] = {}
    for n, key in enumerate(tile_plan(m)):
        pid, kind, index = key
        dest = out / f"{n:02d}.jpg"
        if key in made:  # the copy: the same file twice
            shutil.copyfile(made[key], dest)
            written.append(dest)
            continue
        if pid not in photos:
            with Image.open(photo_path(by_id[pid], cache)) as opened:
                photos[pid] = frames.fit_long_edge(opened.convert("RGB"))
        img = frames.burst_frame(photos[pid], index, seed=pid)
        if kind == "soft":
            img = frames.gaussian(img, SOFT_ALONE_GAUSSIAN)
        frames.fit_long_edge(img, TILE_EDGE).save(dest, "JPEG", quality=TILE_QUALITY)
        made[key] = dest
        written.append(dest)
    return written


def frame_times() -> list[float]:
    """The time of every frame in ms: 0, 1000/30, ... up to (not including) one loop."""
    count = LENGTH_MS * FPS // 1000
    return [i * 1000 / FPS for i in range(count)]


def record_hero(tiles: Sequence[Path], scheme: Scheme, out: Path) -> Path:
    """Record the hero in `scheme` as PNG frames in `out` (emptied first); returns `out`."""
    from playwright.sync_api import sync_playwright  # only this step needs a browser

    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.png"):
        old.unlink()
    urls = [p.resolve().as_uri() for p in tiles]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(
                viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=DEVICE_SCALE
            )
            page.emulate_media(color_scheme=scheme, reduced_motion="no-preference")
            page.add_init_script(f"window.HERO_TILES = {json.dumps(urls)};")
            page.goto(PAGE.resolve().as_uri())
            try:
                page.evaluate("() => window.heroReady")
            except Exception as exc:  # the page names the tile that failed
                raise DemoError(f"the hero page did not load: {exc}") from exc
            stage = page.locator(".stage")
            for i, t in enumerate(frame_times()):
                page.evaluate("t => window.heroSeek(t)", t)
                stage.screenshot(path=str(out / f"{i:04d}.png"), animations="allow")
        finally:
            browser.close()
    return out


def strip(frames_dir: Path, times_ms: Sequence[int], out: Path, width: int = 640) -> Path:
    """The frames nearest `times_ms`, scaled to `width`, side by side in rows of four, each
    labelled with its time: a quick way to review the beats."""
    shots = []
    for t in times_ms:
        src = frames_dir / f"{round(t * FPS / 1000):04d}.png"
        with Image.open(src) as img:
            shots.append(img.convert("RGB").resize((width, width * img.height // img.width)))
    cols = min(4, len(shots))
    rows = -(-len(shots) // cols)
    h = shots[0].height
    label, pad = 22, 8
    sheet = Image.new("RGB", (cols * (width + pad) + pad, rows * (h + label + pad) + pad), "white")
    draw = ImageDraw.Draw(sheet)
    for k, (t, shot) in enumerate(zip(times_ms, shots, strict=True)):
        x = pad + (k % cols) * (width + pad)
        y = pad + (k // cols) * (h + label + pad)
        draw.text((x, y + 4), f"{t / 1000:.1f} s", fill="black")
        sheet.paste(shot, (x, y + label))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return out
