from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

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


_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})


def _check_host(host: object) -> None:
    if host is None or host == "":
        return  # passive / wildcard lookups resolve to loopback
    name = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)
    if name not in _LOOPBACK:
        pytest.fail(f"a test tried to reach {name}")


@pytest.fixture(scope="session", autouse=True)
def no_network() -> Iterator[None]:
    """No test reaches a host other than this computer. Only `culler/ai/download.py` may, and
    its tests talk to `tests/model_server.py` on 127.0.0.1 (a static import check covers the
    spawned workers)."""
    real_getaddrinfo = socket.getaddrinfo

    class GuardedSocket(socket.socket):
        def connect(self, address: Any) -> None:
            if self.family in (socket.AF_INET, socket.AF_INET6):
                _check_host(address[0])
            super().connect(address)

        def connect_ex(self, address: Any) -> int:
            if self.family in (socket.AF_INET, socket.AF_INET6):
                _check_host(address[0])
            return super().connect_ex(address)

    def guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        _check_host(host)
        return real_getaddrinfo(host, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socket, "socket", GuardedSocket)
        mp.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
        yield
