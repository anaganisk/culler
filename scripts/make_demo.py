"""Make the README hero and demo clips from Pexels photos.

    uv run python scripts/make_demo.py fetch            # download the photos, check sha256
    uv run python scripts/make_demo.py fetch --record   # also write their sha256 into the manifest
    uv run python scripts/make_demo.py sheet            # a contact sheet of the picks, for review
    uv run python scripts/make_demo.py library [--keep] # build the demo library, check it in Culler
    uv run python scripts/make_demo.py logo             # write docs/images/logo.svg
    uv run python scripts/make_demo.py credits          # write docs/images/CREDITS.md
    uv run python scripts/make_demo.py hero             # record the hero, light and dark
    uv run python scripts/make_demo.py encode           # GIFs and MP4s, the logo and credits
    uv run python scripts/make_demo.py                  # all of it: fetch, hero, encode

`--review DIR` (hero, encode) also copies what a step made into DIR, to look at before
committing. ffmpeg is needed for `encode`.

The photos go to the git-ignored .cache/demo/ and are never committed. The script lowers its
own priority so it runs gently next to other work.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.demo import DemoError, encode, manifest, record, verify  # noqa: E402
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
    tiles = record.make_tiles(manifest.load())
    for scheme in SCHEMES:
        frames = record.record_hero(tiles, scheme, record.FRAMES / f"hero-{scheme}")
        print(f"hero, {scheme}: {len(list(frames.glob('*.png')))} frames in {frames}")
        beats = record.strip(frames, record.BEATS_MS, record.DEMO / f"hero-beats-{scheme}.png")
        stills = record.strip(frames, record.STRIP_MS, record.DEMO / f"hero-stills-{scheme}.png")
        _review(args, beats, stills)
    return 0


def _encode(args: argparse.Namespace) -> int:
    try:
        encode.ffmpeg()
        made: list[Path] = []
        for scheme in SCHEMES:
            frames = record.FRAMES / f"hero-{scheme}"
            if not any(frames.glob("*.png")):
                raise DemoError(f"no hero frames in {frames}: run the hero step first")
            gif = IMAGES / f"hero-{scheme}.gif"
            mp4 = MEDIA / f"hero-{scheme}.mp4"
            MEDIA.mkdir(parents=True, exist_ok=True)
            used = encode.make_gif(
                frames, gif, encode.HERO_GIF_CAP, HERO_GIF, HERO_NARROW, frames=True
            )
            crf = encode.make_mp4(frames, mp4, HERO_MP4_WIDTH, frames=True)
            for out in (gif, mp4):
                encode.check_duration(out, *HERO_SECONDS)
            print(f"{gif}: {gif.stat().st_size} bytes, {used}, {encode.duration(gif):.2f} s")
            print(f"{mp4}: {mp4.stat().st_size} bytes, CRF {crf}, {encode.duration(mp4):.2f} s")
            made += [gif, mp4]
    except DemoError as exc:
        print(exc, file=sys.stderr)
        return 1
    made += [write_logo(), write_credits()]
    _review(args, *made)
    return 0


def _all(args: argparse.Namespace) -> int:
    for step in (_hero, _encode):
        code = step(args)
        if code:
            return code
    return 0


def main(argv: list[str] | None = None) -> int:
    if sys.platform != "win32":
        os.nice(19)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--review", type=Path, help="also copy what is made into this folder")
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
        ("encode", _encode, "make the GIFs and MP4s, the logo and the credits"),
    ):
        step = steps.add_parser(name, help=text)
        step.add_argument("--review", type=Path, help="also copy what is made into this folder")
        step.set_defaults(run=run)
    args = parser.parse_args(argv)
    code: int = args.run(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
