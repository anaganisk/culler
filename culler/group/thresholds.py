"""Every link threshold of grouping, in one place.

The values are provisional and get retuned against labelled libraries later. Comparisons
are inclusive (``<=`` for distances and gaps, ``>=`` for cosines); only the veto is strict
(a pHash link is dropped when its cosine is ``< VETO_COSINE``).
"""

from __future__ import annotations

LOOK_DISTANCE = 8
"""Lookalikes: pHash distance at most this many bits."""

BURST_DISTANCE = 16
"""Burst neighbours: pHash distance at most this many bits."""

BURST_GAP_S = 2.0
"""Burst neighbours: at most this many seconds apart, same camera."""

LOOK_COSINE = 0.88
"""Lookalikes: embedding cosine at least this."""

BURST_COSINE = 0.85
"""Burst neighbours whose pHash is too far apart still join at this cosine or more."""

VETO_COSINE = 0.75
"""A pHash lookalike link whose cosine is below this is dropped."""

NEIGHBOURS = 50
"""Each photo (or distinct hash) keeps at most this many partners, nearest first."""
