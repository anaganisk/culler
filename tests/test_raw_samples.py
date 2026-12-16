"""Real RAW files from raw.pixls.us (CC0), one or more per maker and format (R11).

The files are not in git: `uv run python scripts/fetch_raw_samples.py` downloads them into
.cache/raw-samples/. A sample that isn't there is skipped, unless CULLER_REQUIRE_RAW_SAMPLES=1
(CI), which makes it a failure. Run with `uv run pytest -m raw_samples`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from culler.analyze.decode import ANALYSIS_EDGE, DecodeError, decode
from culler.analyze.hashing import quick_hash
from culler.analyze.rawmeta import read_raw_metadata
from culler.scan.pairing import role_of

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "tests" / "data" / "raw_samples.json").read_text(encoding="utf-8"))
CACHE = ROOT / ".cache" / "raw-samples"
REQUIRED = os.environ.get("CULLER_REQUIRE_RAW_SAMPLES") == "1"
EXPECT = {"embedded": "preview", "demosaic": "demosaic", "image": "image"}

pytestmark = pytest.mark.raw_samples


def _id(sample: dict[str, Any]) -> str:
    return f"{sample['ext']}-{sample['maker']}-{sample['model']}".replace(" ", "_")


@pytest.mark.parametrize("sample", MANIFEST["samples"], ids=_id)
def test_raw_sample(sample: dict[str, Any]) -> None:
    path = CACHE / sample["ext"] / f"{sample['sha256'][:12]}-{sample['file']}"
    if not path.exists():
        message = f"{path.name} not downloaded: run scripts/fetch_raw_samples.py"
        if REQUIRED:
            pytest.fail(message)
        pytest.skip(message)

    if sample["expect"] == "unsupported":
        with pytest.raises(DecodeError):
            decode(path, role_of(path.name) or "raw", ANALYSIS_EDGE)
    else:
        d = decode(path, role_of(path.name) or "raw", ANALYSIS_EDGE)
        assert EXPECT[d.source] == sample["expect"]
        assert d.image.mode == "RGB"
        assert d.image.width > 0 and d.image.height > 0
        assert max(d.image.size) == sample["preview_edge"]
        assert d.width > 0 and d.height > 0

    assert (read_raw_metadata(path).camera is not None) == sample["camera_found"]
    assert len(quick_hash(path)) > 0
