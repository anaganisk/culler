"""Where Culler keeps its own data, and path helpers that must work on every OS."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

APP = "Culler"


def data_dir(env: Mapping[str, str] | None = None, platform: str | None = None) -> Path:
    """Culler's data folder. `CULLER_HOME` wins; otherwise the OS convention (docs/PLAN.md)."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if env.get("CULLER_HOME"):
        return Path(env["CULLER_HOME"])
    home = Path(env.get("HOME") or env.get("USERPROFILE") or Path.home())
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP
    if platform == "win32":
        local = env.get("LOCALAPPDATA")
        return (Path(local) if local else home / "AppData" / "Local") / APP
    xdg = env.get("XDG_DATA_HOME")
    return (Path(xdg) if xdg else home / ".local" / "share") / APP.lower()


def catalog_path(env: Mapping[str, str] | None = None, platform: str | None = None) -> Path:
    return data_dir(env, platform) / "catalog.sqlite"


def extended(path: Path) -> Path:
    """On Windows, the extended-length form (\\\\?\\C:\\...) so paths over 260 characters work."""
    if os.name != "nt":
        return path
    s = str(path.absolute())
    if s.startswith("\\\\?\\"):
        return path
    if s.startswith("\\\\"):  # UNC share: \\server\share -> \\?\UNC\server\share
        return Path("\\\\?\\UNC\\" + s[2:])
    return Path("\\\\?\\" + s)


class LibraryUnreachable(Exception):
    """The library's folder isn't there: an unplugged drive, say. Plain words for the user."""

    def __init__(self, root: Path) -> None:
        super().__init__(f"Culler can't reach {root}. Connect the drive and try again.")


def reachable(root: Path) -> bool:
    try:
        return root.is_dir()
    except OSError:
        return False


def check_reachable(root: Path) -> None:
    """Raises LibraryUnreachable if the library's folder isn't there now."""
    if not reachable(root):
        raise LibraryUnreachable(root)
