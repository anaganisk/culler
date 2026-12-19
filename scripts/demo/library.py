"""The demo library: what goes where, then writing it (Rulings D6, D7).

`plan_library` is pure: every file's path, the photo it comes from, its kind, frame number,
capture time and blur. `write_library` writes the plan into a folder under the temp dir, never
anywhere else.
"""

from __future__ import annotations

import random
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from PIL import Image

from scripts.demo import frames
from scripts.demo.app import assert_temp
from scripts.demo.fetch import CACHE
from scripts.demo.frames import Blur
from scripts.demo.manifest import FOLDERS, Manifest, Photo

Kind = Literal["frame", "soft", "copy", "keeper"]

DAYS = {
    "2026-06 Lisbon": datetime(2026, 6, 14, 13, 0),
    "2026-07 Coast": datetime(2026, 7, 19, 13, 0),
    "2026-08 Garden": datetime(2026, 8, 9, 13, 0),
}
FIRST_NUMBER = 4182
BACKUP = "Backup"
QUALITY = 92
SEED = 2026
GAP_S = (0.2, 0.5)  # between burst frames: Culler links frames up to 2.0 s apart
APART_MIN = (6, 14)  # minutes between one shot (or burst) and the next
SOFT_MOTION = 9  # frame 1: a softer shot, not a miss
# Frames 1..n-1 are a touch softer than frame 0, so frame 0 is our pick: Culler measures at
# 1024 px, where a rescaled crop can otherwise score as sharp as the photo (D7, amended).
FRAME_GAUSSIAN = 1.5
STRONG_GAUSSIAN = 2.5  # the one retune (D9, amended); frame 1 keeps motion 9, not a miss
SOFT_FRAME_GAUSSIAN = 6.0  # the extra last frame: "Blurry, probably a miss"
SOFT_ALONE_GAUSSIAN = 8.0


@dataclass(frozen=True)
class Planned:
    rel: str  # posix path in the library
    source: int  # Pexels photo id
    kind: Kind
    index: int  # frame number in its burst, 0 for everything else
    taken: datetime  # naive, at +01:00
    page: str  # the photo's Pexels page, to name it in problems
    blur: Blur = field(default_factory=Blur)


def _frame_blur(index: int, strong: bool) -> Blur:
    if index == 0:
        return Blur()
    return Blur(
        motion=SOFT_MOTION if index == 1 else 0,
        gaussian=STRONG_GAUSSIAN if strong else FRAME_GAUSSIAN,
    )


def _shots(p: Photo, strong: bool) -> list[tuple[Kind, int, Blur]]:
    """The files one photo becomes, in capture order (a copy's backup is added later)."""
    if p.role == "burst":
        n = p.frames or 0
        shots: list[tuple[Kind, int, Blur]] = [
            ("frame", i, _frame_blur(i, strong)) for i in range(n)
        ]
        if p.soft_frame:
            shots.append(("soft", n, Blur(gaussian=SOFT_FRAME_GAUSSIAN)))
        return shots
    if p.role == "soft_alone":
        return [("soft", 0, Blur(gaussian=SOFT_ALONE_GAUSSIAN))]
    if p.role == "copy":
        return [("copy", 0, Blur())]
    return [("keeper", 0, Blur())]


def plan_library(m: Manifest, *, stronger: frozenset[int] = frozenset()) -> list[Planned]:
    """Every file of the demo library, in capture order. `stronger` holds the ids of burst
    photos to rebuild with stronger separation between frames (D9's one retune)."""
    plan: list[Planned] = []
    number = FIRST_NUMBER
    for folder in FOLDERS:
        rng = random.Random(f"{SEED}:{folder}")
        photos = [p for p in m.photos if p.folder == folder]
        rng.shuffle(photos)
        at = DAYS[folder] + timedelta(minutes=rng.uniform(0, 10))
        for p in photos:
            gaps = random.Random(p.id)
            for kind, index, blur in _shots(p, p.id in stronger):
                if index:
                    at += timedelta(milliseconds=round(gaps.uniform(*GAP_S) * 1000))
                name = f"DSC_{number:04d}.JPG"
                number += 1
                plan.append(Planned(f"{folder}/{name}", p.id, kind, index, at, p.page, blur))
                if kind == "copy":
                    plan.append(Planned(f"{BACKUP}/{name}", p.id, kind, 0, at, p.page, blur))
            at += timedelta(minutes=rng.uniform(*APART_MIN))
            at = at.replace(microsecond=round(rng.uniform(0, 0.999) * 1000) * 1000)
    return plan


def _image(planned: Planned, photo: Image.Image) -> Image.Image:
    img = frames.burst_frame(photo, planned.index, seed=planned.source)
    return frames.blurred(img, planned.blur)


def write_library(plan: Sequence[Planned], root: Path, cache: Path = CACHE) -> None:
    """Write the plan's files under `root`, which must be a fresh folder in the temp dir. Each
    photo is read once; a copy's backup is the same bytes as the copy."""
    assert_temp(root)
    by_source: dict[int, list[Planned]] = {}
    for planned in plan:
        by_source.setdefault(planned.source, []).append(planned)
    for source, shots in by_source.items():
        src = cache / f"{source}.jpg"
        with Image.open(src) as opened:
            photo = frames.fit_long_edge(opened.convert("RGB"))
        written: dict[str, Path] = {}  # a file name to the file already written with it
        for planned in shots:
            dest = root / planned.rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            name = planned.rel.rsplit("/", 1)[-1]
            if planned.kind == "copy" and name in written:
                shutil.copyfile(written[name], dest)
                continue
            _image(planned, photo).save(
                dest, "JPEG", quality=QUALITY, exif=frames.exif_bytes(planned.taken)
            )
            written[name] = dest
