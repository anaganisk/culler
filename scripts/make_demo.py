"""Make the README hero and demo clips from Pexels photos.

    uv run python scripts/make_demo.py fetch            # download the photos, check sha256
    uv run python scripts/make_demo.py fetch --record   # also write their sha256 into the manifest
    uv run python scripts/make_demo.py sheet            # a contact sheet of the picks, for review
    uv run python scripts/make_demo.py library [--keep] # build the demo library, check it in Culler
    uv run python scripts/make_demo.py logo             # write docs/images/logo.svg
    uv run python scripts/make_demo.py credits          # write docs/images/CREDITS.md
    uv run python scripts/make_demo.py hero             # record the hero, light and dark
    uv run python scripts/make_demo.py clips            # record the four clips in the real app
    uv run python scripts/make_demo.py stills [--only NAME ...]  # re-shoot the README's stills
    uv run python scripts/make_demo.py encode [--only hero|clips]  # GIFs, MP4s, logo, credits
    uv run python scripts/make_demo.py                  # all of it: fetch, hero, clips, stills,
                                                        # encode

`--review DIR` also copies what a step made into DIR, to look at before committing. ffmpeg is
needed for `clips` and `encode`. `clips` and `stills` each start a real Culler on a fresh demo
library in a temp folder; nothing of yours is touched.

The photos go to the git-ignored .cache/demo/ and are never committed. The script lowers its
own priority so it runs gently next to other work.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.demo import DemoError, app, clips, encode, manifest, record, verify  # noqa: E402
from scripts.demo import credits as credits_step  # noqa: E402
from scripts.demo import fetch as fetch_step  # noqa: E402
from scripts.demo import logo as logo_step  # noqa: E402

SHEET = ROOT / ".cache" / "demo" / "contact-sheet.png"
IMAGES = ROOT / "docs" / "images"
MEDIA = ROOT / "docs" / "media"
TOKENS = ROOT / "culler" / "web" / "tokens.css"
SCHEMES: tuple[record.Scheme, ...] = ("light", "dark")
HERO_GIF = encode.GifSettings(fps=15, colours=256, width=1280)
HERO_NARROW = 960
HERO_MP4_WIDTH = 1280
HERO_SECONDS = (5.0, 7.0)
CLIP_GIF = encode.GifSettings(fps=15, colours=256, width=1000)
CLIP_NARROW = 800
CLIP_MP4_WIDTH = 1440  # as recorded
STILLS_SHEET = record.DEMO / "stills-sheet.png"
SHORT_TEMP = Path("/tmp")  # for the stills, where it exists
FONT = ROOT / "culler" / "web" / "fonts" / "NunitoSans.woff2"


def write_logo() -> Path:
    out = IMAGES / "logo.svg"
    out.write_text(logo_step.render_logo(TOKENS, FONT), encoding="utf-8", newline="\n")
    return out


def write_credits() -> Path:
    out = IMAGES / "CREDITS.md"
    out.write_text(credits_step.render_credits(manifest.load()), encoding="utf-8", newline="\n")
    return out


def _logo(args: argparse.Namespace) -> int:
    print(write_logo())
    return 0


def _credits(args: argparse.Namespace) -> int:
    print(write_credits())
    return 0


def _fetch(args: argparse.Namespace) -> int:
    m = manifest.load()
    found = manifest.problems(m)
    if not found:
        found, shas = fetch_step.fetch(m.photos, record=args.record)
        if args.record and shas:
            manifest.save_sha(manifest.MANIFEST, shas)
    if found:
        print("\n".join(["problems:", *found]), file=sys.stderr)
        return 1
    return 0


def _sheet(args: argparse.Namespace) -> int:
    out: Path = args.out
    fetch_step.contact_sheet(manifest.load(), out)
    print(out)
    return 0


def _library(args: argparse.Namespace) -> int:
    m = manifest.load()
    found = manifest.problems(m)
    if not found:
        found, _ = fetch_step.fetch(m.photos, record=False)
    if not found:
        try:
            kept = verify.build_and_verify(m, keep=args.keep)
        except verify.VerifyFailed as exc:
            found = exc.found
        else:
            if kept is not None:
                print(f"kept: {kept}")
    if found:
        print("\n".join(["problems:", *found]), file=sys.stderr)
        return 1
    return 0


def _review(args: argparse.Namespace, *files: Path) -> None:
    folder: Path | None = args.review
    if folder is None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copy2(f, folder / f.name)


def _photos_ready() -> list[str]:
    m = manifest.load()
    found = manifest.problems(m)
    if not found:
        found, _ = fetch_step.fetch(m.photos, record=False)
    return found


def _hero(args: argparse.Namespace) -> int:
    found = _photos_ready()
    if found:
        print("\n".join(["problems:", *found]), file=sys.stderr)
        return 1
    try:
        tiles = record.make_tiles(manifest.load())
        for scheme in SCHEMES:
            frames = record.record_hero(tiles, scheme, record.FRAMES / f"hero-{scheme}")
            print(f"hero, {scheme}: {len(list(frames.glob('*.png')))} frames in {frames}")
            beats = record.strip(frames, record.BEATS_MS, record.DEMO / f"hero-beats-{scheme}.png")
            stills = record.strip(
                frames, record.STRIP_MS, record.DEMO / f"hero-stills-{scheme}.png"
            )
            _review(args, beats, stills)
    except DemoError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


def _clips(args: argparse.Namespace) -> int:
    """Record the four clips in one video of a real Culler, then cut each one out of it."""
    found = _photos_ready()
    if found:
        print("\n".join(["problems:", *found]), file=sys.stderr)
        return 1
    try:
        encode.ffmpeg()
        m = manifest.load()
        with clips.session(m) as s:
            _scan_and_check(s)
            spans = clips.record_clips(s.address, clips.CLIPS)
        for name, (webm, start, end) in spans.items():
            print(f"clip {name}: {start:.2f}-{end:.2f} s of {webm}, {end - start:.2f} s")
        made: list[Path] = []
        for name, (webm, start, end) in spans.items():
            out = clips.CLIPS / f"{name}.mp4"
            encode.run_ffmpeg(clips.trim_args(webm, out, start, end))
            made.append(out)
    except DemoError as exc:
        print(exc, file=sys.stderr)
        return 1
    _review(args, *made)
    return 0


def _scan_and_check(s: clips.Session) -> None:
    """Add the demo library and scan it, then check Culler grouped it as planned."""
    app.scan(s.address, s.library)
    clips.check_library(s.address, s.manifest)


def _stills(args: argparse.Namespace) -> int:
    """Re-shoot the README's six stills from a real Culler, at their old size."""
    found = _photos_ready()
    if found:
        print("\n".join(["problems:", *found]), file=sys.stderr)
        return 1
    only: list[str] | None = getattr(args, "only", None)
    if sys.platform != "win32" and SHORT_TEMP.is_dir():
        # The picker in choose-folder.png shows the library's path: a short temp dir reads
        # well. The temp guard then checks against this temp dir.
        tempfile.tempdir = str(SHORT_TEMP)
    try:
        with clips.session(manifest.load()) as s:
            shots = clips.shoot_stills(
                s.address, clips.STILLS, None if only is None else frozenset(only)
            )
    except DemoError as exc:
        print(exc, file=sys.stderr)
        return 1
    made: list[Path] = []
    for shot in shots:
        if only is not None and shot.stem not in only:
            continue
        out = IMAGES / shot.name
        with Image.open(shot) as img:
            clips.fit_still(img).save(out, optimize=True)
        print(f"{out}: {out.stat().st_size} bytes")
        made.append(out)
    if only is None:
        made.append(clips.contact_sheet(made, STILLS_SHEET))
    _review(args, *made)
    return 0


def _encode_clips() -> list[Path]:
    made: list[Path] = []
    for name in clips.NAMES:
        src = clips.CLIPS / f"{name}.mp4"
        if not src.is_file():
            raise DemoError(f"no clip in {src}: run the clips step first")
        gif = IMAGES / f"clip-{name}.gif"
        mp4 = MEDIA / f"clip-{name}.mp4"
        MEDIA.mkdir(parents=True, exist_ok=True)

        def length(path: Path) -> None:
            encode.check_duration(path, *clips.CLIP_SECONDS)

        used = encode.make_gif(
            src,
            gif,
            encode.clip_gif_cap(name),
            CLIP_GIF,
            CLIP_NARROW,
            frames=False,
            check=length,
        )
        crf = encode.make_mp4(src, mp4, CLIP_MP4_WIDTH, frames=False, check=length)
        print(f"{gif}: {gif.stat().st_size} bytes, {used}, {encode.duration(gif):.2f} s")
        print(f"{mp4}: {mp4.stat().st_size} bytes, CRF {crf}, {encode.duration(mp4):.2f} s")
        made += [gif, mp4]
    return made


def _encode(args: argparse.Namespace) -> int:
    only: str | None = getattr(args, "only", None)
    try:
        encode.ffmpeg()
        made: list[Path] = []
        for scheme in SCHEMES if only in (None, "hero") else ():
            frames = record.FRAMES / f"hero-{scheme}"
            if not any(frames.glob("*.png")):
                raise DemoError(f"no hero frames in {frames}: run the hero step first")
            gif = IMAGES / f"hero-{scheme}.gif"
            mp4 = MEDIA / f"hero-{scheme}.mp4"
            MEDIA.mkdir(parents=True, exist_ok=True)

            def length(path: Path) -> None:
                encode.check_duration(path, *HERO_SECONDS)

            used = encode.make_gif(
                frames, gif, encode.HERO_GIF_CAP, HERO_GIF, HERO_NARROW, frames=True, check=length
            )
            crf = encode.make_mp4(frames, mp4, HERO_MP4_WIDTH, frames=True, check=length)
            print(f"{gif}: {gif.stat().st_size} bytes, {used}, {encode.duration(gif):.2f} s")
            print(f"{mp4}: {mp4.stat().st_size} bytes, CRF {crf}, {encode.duration(mp4):.2f} s")
            made += [gif, mp4]
        if only in (None, "clips"):
            made += _encode_clips()
        made += [write_logo(), write_credits()]
    except DemoError as exc:
        print(exc, file=sys.stderr)
        return 1
    _review(args, *made)
    return 0


ALL: tuple[Callable[[argparse.Namespace], int], ...] = (_hero, _clips, _stills, _encode)


def _all(args: argparse.Namespace) -> int:
    for step in ALL:
        code = step(args)
        if code:
            return code
    return 0


def parser() -> argparse.ArgumentParser:
    """The command line. `--review` may come before or after the step."""
    review = "also copy what is made into this folder"
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--review", type=Path, default=None, help=review)
    parser.set_defaults(run=_all)
    steps = parser.add_subparsers(dest="step")
    p_fetch = steps.add_parser("fetch", help="download the photos in scripts/demo/pexels.json")
    p_fetch.add_argument("--record", action="store_true", help="write each file's sha256")
    p_fetch.set_defaults(run=_fetch)
    p_sheet = steps.add_parser("sheet", help="a contact sheet of the picks, for review")
    p_sheet.add_argument("--out", type=Path, default=SHEET)
    p_sheet.set_defaults(run=_sheet)
    p_library = steps.add_parser("library", help="build the demo library and check it in Culler")
    p_library.add_argument("--keep", action="store_true", help="keep it and print its path")
    p_library.set_defaults(run=_library)
    steps.add_parser("logo", help="write docs/images/logo.svg").set_defaults(run=_logo)
    steps.add_parser("credits", help="write docs/images/CREDITS.md").set_defaults(run=_credits)
    for name, run, text in (
        ("hero", _hero, "record the hero, light and dark"),
        ("clips", _clips, "record the four clips in a real Culler"),
        ("stills", _stills, "re-shoot the README's six stills in a real Culler"),
        ("encode", _encode, "make the GIFs and MP4s, the logo and the credits"),
    ):
        step = steps.add_parser(name, help=text)
        # SUPPRESS: given only after the step, it doesn't overwrite the one before it.
        step.add_argument("--review", type=Path, default=argparse.SUPPRESS, help=review)
        if name == "encode":
            step.add_argument("--only", choices=("hero", "clips"), help="only these")
        if name == "stills":
            step.add_argument("--only", nargs="+", choices=clips.STILL_NAMES, help="only these")
        step.set_defaults(run=run)
    return parser


def main(argv: list[str] | None = None) -> int:
    if sys.platform != "win32":
        os.nice(19)
    args = parser().parse_args(argv)
    code: int = args.run(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
