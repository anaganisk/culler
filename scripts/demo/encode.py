"""Encode recordings into the README's GIFs and MP4s with ffmpeg (Ruling D15).

GIFs use a palette made from the clip itself and loop forever; MP4s are H.264 without sound,
ready to stream. Each output is written to a `.part` file first and moved into place only when
it meets its size cap, so a failed run leaves the old file as it was. When a GIF is too big the
settings step down in a fixed order (fps 12, then 128 colours, then narrower); when the last
step is still too big, the step stops and names the file. Nothing is ever dropped.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from scripts.demo import DemoError

MB = 1024 * 1024
HERO_GIF_CAP = 4 * MB
CLIP_GIF_CAP = 6 * MB
# Compare is full-screen photos at 100%: its GIF may take 8 MB (approved by the user,
# 2026-12-20); the hero and every other clip keep their caps.
CLIP_GIF_CAPS = {"compare": 8 * MB}
MP4_CAP = 2 * MB
LOW_FPS = 12
FEW_COLOURS = 128
CRFS = (23, 26, 28)
MISSING = (
    "ffmpeg is needed to make the GIFs and MP4s. Install it (macOS: `brew install ffmpeg`)"
    " and run this step again."
)

Runner = Callable[[list[str]], None]
Check = Callable[[Path], None]


@dataclass(frozen=True)
class GifSettings:
    fps: int
    colours: int
    width: int

    def __str__(self) -> str:
        return f"{self.width} px, {self.fps} fps, {self.colours} colours"


def clip_gif_cap(name: str) -> int:
    """The size cap of a clip's GIF, in bytes."""
    return CLIP_GIF_CAPS.get(name, CLIP_GIF_CAP)


def ffmpeg() -> tuple[str, str]:
    """The paths of ffmpeg and ffprobe, or a DemoError saying how to get them."""
    found = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if found[0] is None or found[1] is None:
        raise DemoError(MISSING)
    return found[0], found[1]


def run_ffmpeg(args: list[str]) -> None:
    """Run ffmpeg with `args` (everything after the program name)."""
    done = subprocess.run([ffmpeg()[0], *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise DemoError(f"ffmpeg failed making {args[-1]}:\n{done.stderr.strip()}")


def ladder(start: GifSettings, narrow: int) -> list[GifSettings]:
    """The settings to try, in order; each step keeps the ones before it."""
    steps = [start]
    for change in ({"fps": LOW_FPS}, {"colours": FEW_COLOURS}, {"width": narrow}):
        nxt = replace(steps[-1], **change)
        if nxt != steps[-1]:
            steps.append(nxt)
    return steps


def _input(src: Path, *, frames: bool, fps_in: int) -> list[str]:
    if frames:
        return ["-framerate", str(fps_in), "-i", str(src / "%04d.png")]
    return ["-i", str(src)]


def gif_args(src: Path, out: Path, s: GifSettings, *, frames: bool, fps_in: int = 30) -> list[str]:
    graph = (
        f"fps={s.fps},scale={s.width}:-1:flags=lanczos,split[a][b];"
        f"[a]palettegen=max_colors={s.colours}:stats_mode=diff[p];"
        "[b][p]paletteuse=dither=sierra2_4a"
    )
    return [
        "-y",
        "-loglevel",
        "error",
        *_input(src, frames=frames, fps_in=fps_in),
        "-filter_complex",
        graph,
        "-loop",
        "0",
        "-f",
        "gif",
        str(out),
    ]


def mp4_args(
    src: Path, out: Path, crf: int, width: int, *, frames: bool, fps_in: int = 30
) -> list[str]:
    even = width - width % 2
    return [
        "-y",
        "-loglevel",
        "error",
        *_input(src, frames=frames, fps_in=fps_in),
        "-vf",
        f"scale={even}:-2:flags=lanczos",
        "-c:v",
        "libx264",
        "-crf",
        str(crf),
        "-preset",
        "slow",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-an",
        "-f",
        "mp4",
        str(out),
    ]


def _part(out: Path) -> Path:
    return out.with_name(out.name + ".part")


def _too_big(out: Path, size: int, cap: int, last: str) -> DemoError:
    return DemoError(
        f"{out} is still too big at the last step ({last}): {size} bytes, over its cap of"
        f" {cap} bytes. The old file is left as it was."
    )


def make_gif(
    src: Path,
    out: Path,
    cap: int,
    start: GifSettings,
    narrow: int,
    *,
    frames: bool,
    run: Runner = run_ffmpeg,
    check: Check | None = None,
) -> GifSettings:
    """Write the GIF at the first settings that fit `cap`; return those settings. `check`
    (its length, say) is run on the new file before it replaces the old one."""
    part = _part(out)
    size = 0
    try:
        for s in ladder(start, narrow):
            run(gif_args(src, part, s, frames=frames))
            size = part.stat().st_size
            if size <= cap:
                if check is not None:
                    check(part)
                part.replace(out)
                return s
        raise _too_big(out, size, cap, str(s))
    finally:
        part.unlink(missing_ok=True)


def make_mp4(
    src: Path,
    out: Path,
    width: int,
    *,
    frames: bool,
    cap: int = MP4_CAP,
    run: Runner = run_ffmpeg,
    check: Check | None = None,
) -> int:
    """Write the MP4 at the first CRF that fits `cap`; return that CRF. `check` is run on the
    new file before it replaces the old one."""
    part = _part(out)
    size = 0
    try:
        for crf in CRFS:
            run(mp4_args(src, part, crf, width, frames=frames))
            size = part.stat().st_size
            if size <= cap:
                if check is not None:
                    check(part)
                part.replace(out)
                return crf
        raise _too_big(out, size, cap, f"CRF {CRFS[-1]}")
    finally:
        part.unlink(missing_ok=True)


def duration(path: Path) -> float:
    """The length of a GIF or video in seconds, from ffprobe."""
    probe = ffmpeg()[1]
    done = subprocess.run(
        [probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return float(done.stdout.strip())
    except ValueError:
        raise DemoError(f"ffprobe could not read the length of {path}: {done.stderr}") from None


def check_duration(
    path: Path, low: float, high: float, *, probe: Callable[[Path], float] = duration
) -> None:
    seconds = probe(path)
    if not low <= seconds <= high:
        raise DemoError(f"{path} lasts {seconds:.2f} s; it should last {low:g}-{high:g} s.")
