from __future__ import annotations

from collections.abc import Iterator

import pytest

from culler.catalog.db import Catalog
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest, build_library


@pytest.fixture(autouse=True)
def isolated_data_dir(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No test ever touches the real Culler data folder."""
    monkeypatch.setenv("CULLER_HOME", str(tmp_path_factory.mktemp("culler-home")))


@pytest.fixture
def catalog(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Catalog]:
    cat = Catalog(tmp_path_factory.mktemp("catalog") / "catalog.sqlite")
    yield cat
    cat.close()


@pytest.fixture(scope="session")
def synthetic_library(tmp_path_factory: pytest.TempPathFactory) -> Manifest:
    """The standard synthetic library, built once per test session. Treat it as read-only."""
    root = tmp_path_factory.mktemp("library")
    assert_in_temp(root)
    manifest = build_library(root / "Photos")
    (root / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")
    return manifest
