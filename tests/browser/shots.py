"""Screenshots to look at: light and dark, 1440 and 1024 px wide (docs/CONTRIBUTING.md §3)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final, Literal

from playwright.sync_api import Locator, Page

SIZES: Final = ((1440, 900), (1024, 768))
SCHEMES: Final[tuple[Literal["light", "dark"], ...]] = ("light", "dark")
# Narrower, the page is taller: the control with the keyboard focus is scrolled to, if any.
SHOW_FOCUS: Final = """() => {
  const focus = document.activeElement;
  if (focus && focus !== document.body) focus.scrollIntoView({ block: "center" });
}"""


def shoot(page: Page, name: str, show: Locator | None = None) -> None:
    """Saves {name}-{theme}-{width}.png to the folder that CULLER_SHOTS names. Does nothing if
    it isn't set. The page must follow the computer's theme, as it does until one is chosen.
    The control with the keyboard focus is in view in each, else `show` if given."""
    folder = os.environ.get("CULLER_SHOTS")
    if not folder:
        return
    assert page.locator("html[data-theme]").count() == 0
    before = page.viewport_size
    for scheme in SCHEMES:
        page.emulate_media(color_scheme=scheme)
        for width, height in SIZES:
            page.set_viewport_size({"width": width, "height": height})
            page.evaluate(SHOW_FOCUS)
            if show is not None:
                show.scroll_into_view_if_needed()
            page.screenshot(path=Path(folder) / f"{name}-{scheme}-{width}.png")
    page.emulate_media(color_scheme="light")
    if before:
        page.set_viewport_size(before)
