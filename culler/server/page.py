"""The web app's page and files, from culler/web."""

from __future__ import annotations

import html
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Final

from culler.catalog.preferences import Theme

WEB: Final = Path(__file__).parent.parent / "web"

# The types that are served. Anything else in the folder, such as the font's licence, is not.
_TYPES: Final[Mapping[str, str]] = {
    ".css": "text/css",
    ".js": "text/javascript",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}

# What `render_page` fills in, as index.html has it.
_HTML: Final = '<html lang="en">'
_TOKEN: Final = "{token}"
_RUN: Final = "{run}"


class WebFiles:
    """The files the page may load, listed once. A path is only ever looked up in that list,
    never joined to a folder, so no path can lead anywhere else. Nor can a link in the folder:
    a file that is really somewhere else isn't listed."""

    def __init__(self, root: Path) -> None:
        real_root = root.resolve()
        self._files = {
            path.relative_to(root).as_posix(): path
            for path in root.rglob("*")
            if path.suffix in _TYPES and path.is_file() and path.resolve().is_relative_to(real_root)
        }

    def find(self, path: str) -> Path | None:
        return self._files.get(path)

    def media_type(self, path: str) -> str:
        return _TYPES[PurePosixPath(path).suffix]


def render_page(root: Path, token: str, run: str, theme: Theme) -> str:
    """index.html with the launch token, the id of this run, and the chosen theme so that it
    never flashes. With `system` there is no theme attribute, and tokens.css follows the
    computer."""
    page = (root / "index.html").read_text(encoding="utf-8")
    if theme != "system":
        page = page.replace(_HTML, f'<html lang="en" data-theme="{theme}">', 1)
    page = page.replace(_RUN, html.escape(run), 1)
    return page.replace(_TOKEN, html.escape(token), 1)
