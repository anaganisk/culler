"""Command line entry point. Phase 0 only knows --version."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from culler import __version__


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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
