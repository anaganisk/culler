"""Make the README hero and demo clips from Pexels photos.

    uv run python scripts/make_demo.py fetch            # download the photos, check sha256
    uv run python scripts/make_demo.py fetch --record   # also write their sha256 into the manifest
    uv run python scripts/make_demo.py sheet            # a contact sheet of the picks, for review

The photos go to the git-ignored .cache/demo/ and are never committed. The script lowers its
own priority so it runs gently next to other work.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.demo import fetch as fetch_step  # noqa: E402
from scripts.demo import manifest  # noqa: E402

SHEET = ROOT / ".cache" / "demo" / "contact-sheet.png"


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


def main(argv: list[str] | None = None) -> int:
    if sys.platform != "win32":
        os.nice(19)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    steps = parser.add_subparsers(dest="step", required=True)
    p_fetch = steps.add_parser("fetch", help="download the photos in scripts/demo/pexels.json")
    p_fetch.add_argument("--record", action="store_true", help="write each file's sha256")
    p_fetch.set_defaults(run=_fetch)
    p_sheet = steps.add_parser("sheet", help="a contact sheet of the picks, for review")
    p_sheet.add_argument("--out", type=Path, default=SHEET)
    p_sheet.set_defaults(run=_sheet)
    args = parser.parse_args(argv)
    code: int = args.run(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
