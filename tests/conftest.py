from __future__ import annotations

import pytest

from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest, build_library


@pytest.fixture(scope="session")
def synthetic_library(tmp_path_factory: pytest.TempPathFactory) -> Manifest:
    """The standard synthetic library, built once per test session. Treat it as read-only."""
    root = tmp_path_factory.mktemp("library")
    assert_in_temp(root)
    manifest = build_library(root / "Photos")
    (root / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")
    return manifest
