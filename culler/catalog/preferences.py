"""What the user chose for Culler itself, kept in the catalog."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Final, Literal, get_args

from culler.catalog.db import Catalog

Theme = Literal["system", "light", "dark"]
THEMES: Final[tuple[Theme, ...]] = get_args(Theme)


@dataclass(frozen=True)
class Preferences:
    theme: Theme = "system"  # system: as the computer is set


def load(catalog: Catalog) -> Preferences:
    """The saved preferences. One never saved, or with a value we don't know, is the default."""
    # As bytes: sqlite3 raises on text that isn't valid UTF-8.
    row = catalog.conn.execute(
        "SELECT CAST(value AS BLOB) FROM preferences WHERE key = 'theme'"
    ).fetchone()
    stored = row[0] if row else None
    return Preferences(theme=next((t for t in THEMES if t.encode() == stored), Preferences.theme))


def save(catalog: Catalog, prefs: Preferences) -> None:
    with catalog.write() as conn:
        conn.executemany(
            "INSERT INTO preferences (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            asdict(prefs).items(),
        )
