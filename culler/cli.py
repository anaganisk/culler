"""Command line entry point. Phase 0 only knows --version."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from culler import __version__, instance
from culler.paths import data_dir


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="culler",
        description=(
            "Find copies, lookalikes, bursts and soft shots. Nothing is deleted until you say so."
        ),
    )
    parser.add_argument("--version", action="version", version=f"culler {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    build_parser().parse_args(argv)
    folder = data_dir()
    try:
        handle = instance.acquire(folder)
    except instance.AlreadyRunning as exc:  # a RuntimeError, not an OSError
        print(exc, file=sys.stderr)
        return 3
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1
    try:
        return 0
    finally:
        instance.release(handle)


if __name__ == "__main__":
    raise SystemExit(main())
