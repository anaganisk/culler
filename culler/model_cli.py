"""`culler model`: see, download, install or remove the model that finds lookalikes.

Like `culler doctor`, it never takes the instance lock and never opens the catalog. Only
`download` connects to the internet, and only after the user says yes.
"""

from __future__ import annotations

import argparse
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from culler.ai import models
from culler.ai.download import download
from culler.ai.models import DownloadError
from culler.doctor import utf8_output
from culler.paths import data_dir

_PAD = 13
_STEP = 10  # percent between progress lines when there is no terminal


def _say(label: str, value: str) -> None:
    print(f"{label:<{_PAD}}{value}")


def _first_line(exc: BaseException) -> str:
    return (str(exc).splitlines() or [type(exc).__name__])[0]


def _fail(message: str, code: int = 1) -> int:
    print(message, file=sys.stderr)
    return code


def _status(home: Path) -> int:
    spec = models.DEFAULT
    found = models.status(home, spec, fresh=True)
    head = f"{spec.name}, {models.mb(spec.size)}, "
    if found.state == "ready":
        head += "checksum ok"
    elif found.state == "broken":
        head += f"damaged: {found.error}"
    else:
        head += "not downloaded"
        if found.partial:
            head += f" ({found.partial / 1e6:.1f} MB downloaded so far)"
    _say("Model", head)
    _say("File", str(found.path))
    _say("Source", spec.source)
    _say("Licence", f"{spec.licence} ({spec.licence_note})")
    return 1 if found.state == "broken" else 0


class _Progress:
    """`Downloading… 12.3 of 88.5 MB` on stderr: one line on a terminal, else every 10%."""

    def __init__(self) -> None:
        self.tty = sys.stderr.isatty()
        self.done = 0
        self._next = _STEP
        self._shown = False

    def __call__(self, done: int, total: int) -> None:
        self.done = done
        text = f"Downloading… {done / 1e6:.1f} of {total / 1e6:.1f} MB"
        if self.tty:
            print(f"\r{text}", end="", file=sys.stderr, flush=True)
            self._shown = True
        elif done * 100 >= self._next * total:
            print(text, file=sys.stderr, flush=True)
            while done * 100 >= self._next * total:
                self._next += _STEP

    def finish(self) -> None:
        if self._shown:
            print(file=sys.stderr)  # end the line a terminal was redrawing
            self._shown = False


def _download(
    home: Path, ns: argparse.Namespace, stdin: TextIO, downloader: Callable[..., Path]
) -> int:
    spec = models.DEFAULT
    if models.status(home, spec).state == "ready":
        print(f"{spec.name} is already downloaded, checksum ok.")
        return 0
    print(f"{spec.name}, {models.mb(spec.size)}, from {spec.source} ({spec.licence}).")
    print("Culler connects to the internet only for this download.")
    if not ns.yes:
        if not stdin.isatty():
            return _fail("Add --yes to download without asking.", 2)
        print("Download it? [y/N] ", end="", flush=True)
        try:
            answer = stdin.readline()
        except (KeyboardInterrupt, EOFError):
            print(file=sys.stderr)  # end the prompt's line; nothing was downloaded
            return 1
        if answer.strip().lower() not in ("y", "yes"):
            return 1
    stop = threading.Event()
    progress = _Progress()
    try:
        downloader(spec, home, stop=stop, progress=progress)
    except KeyboardInterrupt:
        stop.set()
        progress.finish()
        partial = models.status(home, spec).partial or progress.done
        return _fail(models.STOPPED_MESSAGE.format(done=partial / 1e6))
    except DownloadError as exc:
        progress.finish()
        return _fail(str(exc))
    except OSError as exc:
        progress.finish()
        return _fail(_first_line(exc))
    progress.finish()
    print(f"Downloaded {spec.name}, checksum ok.")
    return 0


def _install(home: Path, file: Path) -> int:
    spec = models.DEFAULT
    try:
        models.install_file(file, home, spec)
    except (DownloadError, OSError) as exc:
        return _fail(_first_line(exc))
    print(f"Installed {spec.name} from {file}, checksum ok.")
    return 0


def _remove(home: Path) -> int:
    spec = models.DEFAULT
    try:
        freed = models.remove(home, spec)
    except (DownloadError, OSError) as exc:
        return _fail(_first_line(exc))
    if freed:
        print(f"Removed {spec.name} ({models.mb(freed)}).")
    else:
        print(f"{spec.name} isn't downloaded.")
    return 0


def run(
    ns: argparse.Namespace,
    *,
    stdin: TextIO | None = None,
    downloader: Callable[..., Path] = download,
) -> int:
    utf8_output()
    home = data_dir()
    match ns.model_command:
        case "status":
            return _status(home)
        case "download":
            return _download(home, ns, sys.stdin if stdin is None else stdin, downloader)
        case "install":
            return _install(home, ns.file)
        case _:
            return _remove(home)
