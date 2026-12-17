"""What every route needs, made once per launch."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from culler.catalog.db import Catalog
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
