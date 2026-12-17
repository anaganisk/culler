from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import send2trash

from culler.catalog.db import Catalog
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest, build_library


@pytest.fixture(scope="session", autouse=True)
def isolated_data_dir(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """No test ever touches the real Culler data folder (session-wide, so shared fixtures too)."""
    home = tmp_path_factory.mktemp("culler-home")
    assert_in_temp(home)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CULLER_HOME", str(home))
        yield home


@pytest.fixture(scope="session", autouse=True)
def no_real_trash() -> Iterator[None]:
    """No test ever reaches the real Trash, even one that forgets to inject a stand-in.
    `pytest.fail` isn't an `Exception`, so emptying can't take it for a file that won't go."""

    def refuse(path: object) -> None:
        pytest.fail(f"a test tried to use the real Trash: {path}")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(send2trash, "send2trash", refuse)
        yield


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
