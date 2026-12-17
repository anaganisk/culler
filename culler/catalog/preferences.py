"""What the user chose for Culler itself, kept in the catalog."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from culler.catalog.db import Catalog

Theme = Literal["system", "light", "dark"]


@dataclass(frozen=True)
class Preferences:
    theme: Theme = "system"  # system: as the computer is set


def load(catalog: Catalog) -> Preferences:
    """The saved preferences. One never saved, or with a value we don't know, is the default."""
    row = catalog.conn.execute("SELECT value FROM preferences WHERE key = 'theme'").fetchone()
    match row[0] if row else None:
        case "system" | "light" | "dark" as theme:
            return Preferences(theme=theme)
        case _:
            return Preferences()


def save(catalog: Catalog, prefs: Preferences) -> None:
    with catalog.write() as conn:
        conn.executemany(
            "INSERT INTO preferences (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            asdict(prefs).items(),
        )
