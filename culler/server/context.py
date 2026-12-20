"""What every route needs, made once per launch."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from culler.catalog.db import Catalog
from culler.paths import data_dir
from culler.server.ai import ModelDownloads
from culler.server.jobs import JobRunner
from culler.server.previews import PreviewQueue


@dataclass
class ServerContext:
    catalog: Catalog
    token: str = field(repr=False)  # a secret: keep it out of logs
    port: int
    jobs: JobRunner  # whoever makes it shuts it down before closing the catalog
    trash: Callable[[str], None] | None = None  # None: the system Trash
    previews: PreviewQueue = field(default_factory=PreviewQueue)
    home: Path = field(default_factory=data_dir)  # where the model goes
    downloads: ModelDownloads = field(default_factory=ModelDownloads)  # its own runner
    # Tells the page which run of Culler answers. No secret, and unrelated to the token.
    run: str = field(default_factory=lambda: secrets.token_hex(8))
