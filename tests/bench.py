"""Time limits for the long benchmarks. CI runners are slower than a laptop, so CI sets
CULLER_BENCH_SLACK (3, or 30 on Windows, where it is report-only) and every limit grows by
that factor; locally the limits stay as written."""

from __future__ import annotations

import math
import os


def _slack() -> float:
    raw = os.environ.get("CULLER_BENCH_SLACK", "1")
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"CULLER_BENCH_SLACK must be a number above 0, not {raw!r}")
    return value


SLACK: float = _slack()


def limit(seconds: float) -> float:
    """The most a benchmark may take: `seconds`, times the CI slack factor if one is set."""
    return seconds * SLACK
