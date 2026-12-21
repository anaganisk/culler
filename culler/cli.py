"""Command line entry point: `culler` starts the local server and opens it in the browser."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from culler import __version__, instance
from culler.catalog.db import CatalogTooNewError
from culler.paths import data_dir


def _port(text: str) -> int:
    if not (text.isascii() and text.isdigit() and 1 <= int(text) <= 65535):
        raise argparse.ArgumentTypeError("a port is a number from 1 to 65535")
    return int(text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="culler",
        description=(
            "Find copies, lookalikes, bursts and soft shots. Nothing is deleted until you say so."
        ),
    )
    parser.add_argument("--version", action="version", version=f"culler {__version__}")
    parser.add_argument(
        "--port",
        type=_port,
        help="the port to use on this computer (default: 4680, or a free one if that's in use)",
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="don't open Culler in the browser"
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    doctor = commands.add_parser(
        "doctor",
        help="check the add-ons, the model and which provider Culler would use",
        description=(
            "Check the add-ons, the model and which provider Culler would use, and why. "
            "Works while Culler is open."
        ),
    )
    doctor.add_argument(
        "--model",
        type=Path,
        metavar="PATH",
        help="an .onnx model to test every provider with (the result is saved)",
    )
    doctor.add_argument(
        "--fresh",
        action="store_true",
        help="test every provider again, also one Culler stopped using after a crash",
    )
    doctor.add_argument("--json", action="store_true", help="print the report as JSON")
    model = commands.add_parser(
        "model",
        help="see, download, install or remove the model that finds lookalikes",
        description=(
            "See, download, install or remove the model that finds lookalikes. "
            "Only 'download' connects to the internet, and only after you say yes."
        ),
    )
    actions = model.add_subparsers(dest="model_command", metavar="ACTION", required=True)
    actions.add_parser("status", help="say whether the model is downloaded and checked")
    get = actions.add_parser("download", help="download the model, asking first")
    get.add_argument("--yes", action="store_true", help="don't ask, just download")
    install = actions.add_parser("install", help="use a copy of the model you already have")
    install.add_argument("file", type=Path, metavar="FILE", help="the model's .onnx file")
    actions.add_parser("remove", help="remove the model (download it again any time)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "doctor":
        from culler.doctor import run  # no lock, no catalog, no data folder: works while open

        return run(args)
    if args.command == "model":
        from culler.model_cli import run as run_model  # no lock, no catalog, no data folder

        return run_model(args)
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
        from culler.server.run import serve  # only here: the engine never loads web code

        return serve(args.port, open_browser=not args.no_browser)
    except (OSError, CatalogTooNewError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # Ctrl+C while the server was still loading
        return 0
    finally:
        instance.release(handle)


if __name__ == "__main__":
    raise SystemExit(main())
