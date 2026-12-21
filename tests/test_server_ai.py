"""/api/ai: the model's state, a download that needs consent, stop and remove."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from starlette.testclient import TestClient

from culler.ai import device, models, runtime
from culler.ai.models import ModelSpec, model_path, part_path
from culler.catalog.db import Catalog
from culler.server.context import ServerContext
from culler.server.guard import TOKEN_HEADER
from culler.server.jobs import JobControl
from tests.model_server import ModelServer, serve_bytes
from tests.server_client import client, make_ctx

PAYLOAD = np.random.default_rng(7).bytes(2 * 1024 * 1024)
KEYS = {
    "id",
    "name",
    "size",
    "source",
    "licence",
    "licence_note",
    "state",
    "done",
    "total",
    "partial",
    "error",
}


@pytest.fixture
def mp(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    return monkeypatch


def _spec(server: ModelServer) -> ModelSpec:
    return replace(
        models.DEFAULT,
        url=server.url,
        size=len(PAYLOAD),
        sha256=hashlib.sha256(PAYLOAD).hexdigest(),
    )


@contextmanager
def served(
    catalog: Catalog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **options: Any
) -> Iterator[tuple[ServerContext, TestClient, ModelServer, ModelSpec]]:
    with serve_bytes(PAYLOAD, **options) as server:
        spec = _spec(server)
        monkeypatch.setattr(models, "DEFAULT", spec)
        ctx = make_ctx(catalog, home=tmp_path / "home")
        try:
            with client(ctx) as c:
                yield ctx, c, server, spec
        finally:
            ctx.downloads.shutdown()


def _wait(
    c: TestClient, until: Callable[[dict[str, Any]], bool], what: str, limit: float = 10.0
) -> dict[str, Any]:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        body: dict[str, Any] = c.get("/api/ai").json()
        if until(body["model"]):
            return body
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def test_get_ai_not_downloaded(catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch) -> None:
    with served(catalog, tmp_path, mp) as (_, c, _, spec):
        answer = c.get("/api/ai")
    assert answer.status_code == 200
    body = answer.json()
    assert set(body) == {"model", "addon", "device"}
    assert set(body["model"]) == KEYS
    assert body["model"]["state"] == "not_downloaded"
    assert body["model"]["size"] == spec.size
    assert body["model"]["source"] == spec.source
    assert body["model"]["licence"] == spec.licence
    assert body["model"]["licence_note"] == spec.licence_note
    assert body["model"]["partial"] == 0
    assert isinstance(body["addon"]["installed"], bool)


def test_post_download_needs_consent(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    with served(catalog, tmp_path, mp) as (ctx, c, server, spec):
        for body in ({}, {"consent": False}, {"consent": "yes"}):
            assert c.post("/api/ai/download", json=body).status_code == 422
        assert c.post("/api/ai/download").status_code == 422
        assert not ctx.downloads.view().running
        assert server.requests == []
        assert not part_path(tmp_path / "home", spec).exists()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/ai/download"),
        ("post", "/api/ai/download/stop"),
        ("delete", "/api/ai/model"),
    ],
)
def test_post_download_needs_the_token(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch, method: str, path: str
) -> None:
    with served(catalog, tmp_path, mp) as (ctx, c, server, _):
        c.headers.pop(TOKEN_HEADER)
        answer = c.request(method.upper(), path, json={"consent": True})
        assert answer.status_code == 403
        assert answer.json()["error"]["code"] == "old_page"
        assert not ctx.downloads.view().running
        assert server.requests == []


def test_download_runs_and_becomes_ready(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    with served(catalog, tmp_path, mp, delay=0.02) as (_, c, server, spec):
        answer = c.post("/api/ai/download", json={"consent": True})
        assert answer.status_code == 202
        assert set(answer.json()["model"]) == KEYS
        assert answer.json()["model"]["state"] == "downloading"
        body = _wait(c, lambda m: m["state"] == "ready", "the model")
        again = c.post("/api/ai/download", json={"consent": True})
    assert body["model"]["error"] is None
    assert model_path(tmp_path / "home", spec).read_bytes() == PAYLOAD
    assert again.status_code == 200
    assert again.json()["model"]["state"] == "ready"
    assert len(server.requests) == 1


def test_second_post_while_running_is_409(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    with served(catalog, tmp_path, mp, delay=0.1) as (_, c, _, _):
        assert c.post("/api/ai/download", json={"consent": True}).status_code == 202
        busy = c.post("/api/ai/download", json={"consent": True})
        assert busy.status_code == 409
        assert busy.json()["error"]["code"] == "busy"
        assert "already" in busy.json()["error"]["message"]
        c.post("/api/ai/download/stop")


def test_stop_keeps_the_part(catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch) -> None:
    with served(catalog, tmp_path, mp, delay=0.05) as (_, c, server, spec):
        assert c.post("/api/ai/download", json={"consent": True}).status_code == 202
        _wait(c, lambda m: m["done"] > 0, "some progress")
        stopped = c.post("/api/ai/download/stop")
        assert stopped.status_code == 200
        assert set(stopped.json()["model"]) == KEYS
        body = _wait(c, lambda m: m["state"] != "downloading", "the stop")
        model = body["model"]
        assert model["state"] == "not_downloaded"
        assert model["partial"] > 0
        assert model["error"].startswith("Stopped. Download again to go on from")
        assert part_path(tmp_path / "home", spec).stat().st_size == model["partial"]
        assert c.post("/api/ai/download", json={"consent": True}).status_code == 202
        _wait(c, lambda m: m["state"] == "ready", "the model")
    assert server.requests[-1]["Range"] == f"bytes={model['partial']}-"


def test_stop_with_nothing_running_is_409(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    with served(catalog, tmp_path, mp) as (_, c, _, _):
        answer = c.post("/api/ai/download/stop")
    assert answer.status_code == 409
    assert answer.json() == {"error": {"code": "cant_stop", "message": "Nothing is downloading."}}


def test_remove_while_downloading_is_409(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    with served(catalog, tmp_path, mp, delay=0.05) as (_, c, _, spec):
        assert c.post("/api/ai/download", json={"consent": True}).status_code == 202
        _wait(c, lambda m: m["done"] > 0, "some progress")
        answer = c.delete("/api/ai/model")
        assert answer.status_code == 409
        assert answer.json()["error"]["code"] == "busy"
        assert part_path(tmp_path / "home", spec).exists()
        c.post("/api/ai/download/stop")


def test_remove_when_ready(catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch) -> None:
    with served(catalog, tmp_path, mp) as (_, c, _, spec):
        c.post("/api/ai/download", json={"consent": True})
        _wait(c, lambda m: m["state"] == "ready", "the model")
        answer = c.delete("/api/ai/model")
        after = c.get("/api/ai").json()["model"]
        nothing = c.delete("/api/ai/model")
    assert (answer.status_code, answer.json()) == (200, {"freed": spec.size})
    assert after["state"] == "not_downloaded"
    assert not model_path(tmp_path / "home", spec).exists()
    assert (nothing.status_code, nothing.json()) == (200, {"freed": 0})


def test_remove_that_fails_says_why(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    def refuse(home: Path, spec: ModelSpec = models.DEFAULT) -> int:
        raise PermissionError("[WinError 5] Access is denied\nmore")

    with served(catalog, tmp_path, mp) as (_, c, _, _):
        mp.setattr(models, "remove", refuse)
        answer = c.delete("/api/ai/model")
    assert answer.status_code == 409
    error = answer.json()["error"]
    assert error["code"] == "cant_remove"
    assert "Access is denied" in error["message"]
    assert "\n" not in error["message"]
    assert "Traceback" not in error["message"]


def test_download_and_update_run_side_by_side(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    started = threading.Event()

    def work(control: JobControl) -> dict[str, object]:
        started.set()
        assert release.wait(30)
        return {}

    with served(catalog, tmp_path, mp, delay=0.05) as (ctx, c, _, _):
        assert c.post("/api/ai/download", json={"consent": True}).status_code == 202
        _wait(c, lambda m: m["done"] > 0, "some progress")
        job = ctx.jobs.start("update", None, work, stoppable=False)
        assert started.wait(10)
        assert ctx.downloads.view().running
        assert c.get("/api/job").json()["job"]["id"] == job.id
        release.set()
        ctx.jobs.shutdown()
        c.post("/api/ai/download/stop")


def test_remove_clears_the_stale_view(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    with served(catalog, tmp_path, mp, delay=0.05) as (_, c, _, _):
        c.post("/api/ai/download", json={"consent": True})
        _wait(c, lambda m: m["done"] > 0, "some progress")
        c.post("/api/ai/download/stop")
        stopped = _wait(c, lambda m: m["state"] != "downloading", "the stop")["model"]
        assert stopped["error"].startswith("Stopped")
        assert c.delete("/api/ai/model").status_code == 200
        after = c.get("/api/ai").json()["model"]
    assert after["state"] == "not_downloaded"
    assert after["error"] is None
    assert after["done"] == 0
    assert after["partial"] == 0


def test_remove_after_ready_does_not_show_full_progress(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    with served(catalog, tmp_path, mp) as (_, c, _, _):
        c.post("/api/ai/download", json={"consent": True})
        _wait(c, lambda m: m["state"] == "ready", "the model")
        c.delete("/api/ai/model")
        after = c.get("/api/ai").json()["model"]
    assert (after["state"], after["done"], after["error"]) == ("not_downloaded", 0, None)


def test_a_damaged_file_is_broken_with_its_error(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    with served(catalog, tmp_path, mp) as (_, c, _, spec):
        path = model_path(tmp_path / "home", spec)
        path.parent.mkdir(parents=True)
        path.write_bytes(b"not the model")
        model = c.get("/api/ai").json()["model"]
    assert model["state"] == "broken"
    assert model["error"] == "the file is the wrong size"


def test_shutdown_says_so_when_it_has_to_wait(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    said: list[str] = []
    with served(catalog, tmp_path, mp, delay=0.2) as (ctx, c, _, _):
        c.post("/api/ai/download", json={"consent": True})
        _wait(c, lambda m: m["done"] > 0, "some progress")
        ctx.downloads.shutdown(lambda: said.append("waiting"), after=0.0)
    assert said == ["waiting"]


def test_shutdown_stops_the_download(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    with served(catalog, tmp_path, mp, delay=0.05) as (ctx, c, _, spec):
        c.post("/api/ai/download", json={"consent": True})
        _wait(c, lambda m: m["done"] > 0, "some progress")
        ctx.downloads.shutdown()
        assert not ctx.downloads.view().running
        assert not any(t.name == "culler-download" for t in threading.enumerate())
        assert part_path(tmp_path / "home", spec).stat().st_size > 0
        refused = c.post("/api/ai/download", json={"consent": True})
        assert refused.status_code == 409


def test_a_failed_download_reports_its_message(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    with served(catalog, tmp_path, mp, status=503) as (_, c, _, _):
        assert c.post("/api/ai/download", json={"consent": True}).status_code == 202
        body = _wait(c, lambda m: m["state"] != "downloading", "the failure")
    assert body["model"]["state"] == "not_downloaded"
    assert body["model"]["error"] == "Hugging Face answered 503. Try again later."


def test_server_imports_no_downloader_at_start() -> None:
    code = (
        "import sys; import culler.server.app, culler.server.run;"
        " sys.exit(1 if 'culler.ai.download' in sys.modules else 0)"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, check=False)
    assert done.returncode == 0, done.stderr.decode()


def _ai_get(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch, setup: Callable[[Path, Path], None]
) -> dict[str, Any]:
    with served(catalog, tmp_path, mp) as (ctx, c, _, spec):
        setup(ctx.home, model_path(ctx.home, spec))
        body: dict[str, Any] = c.get("/api/ai").json()
    return body


NO_DEVICE = {"runs_on": None, "ran_at": None, "fell_back": None, "problem": None}


def test_get_ai_device_before_any_run(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    body = _ai_get(catalog, tmp_path, mp, lambda home, model: None)
    assert body["device"] == NO_DEVICE


def test_get_ai_device_after_a_run(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    def setup(home: Path, model: Path) -> None:
        device.record_run(home, model, used=runtime.COREML, problem=None)

    body = _ai_get(catalog, tmp_path, mp, setup)
    stored = device.load(tmp_path / "home", model_path(tmp_path / "home", models.DEFAULT))
    assert body["device"] == {**NO_DEVICE, "runs_on": "CoreML", "ran_at": stored.ran_at}
    assert stored.ran_at is not None


def test_get_ai_device_fell_back(catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch) -> None:
    def setup(home: Path, model: Path) -> None:
        device.avoid(home, model, "CUDAExecutionProvider", "it failed", now=lambda: _at(1))
        device.avoid(home, model, runtime.DML, "it stopped it", now=lambda: _at(2))
        device.record_run(home, model, used=runtime.CPU, problem=None)

    body = _ai_get(catalog, tmp_path, mp, setup)["device"]
    assert body["runs_on"] == "CPU"
    assert body["fell_back"] == {
        "from": "DirectML",
        "at": _at(2).isoformat(timespec="seconds"),
        "why": "it stopped it",
    }


def _at(minute: int) -> Any:
    from datetime import datetime

    return datetime(2026, 12, 20, 9, minute, tzinfo=UTC)


def test_get_ai_device_problem(catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch) -> None:
    def setup(home: Path, model: Path) -> None:
        device.record_run(home, model, used=None, problem="model_unusable")

    assert _ai_get(catalog, tmp_path, mp, setup)["device"]["problem"] == "model_unusable"


def test_get_ai_device_other_onnxruntime(
    catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    def setup(home: Path, model: Path) -> None:
        device.record_run(home, model, used=runtime.COREML, problem="failed")
        mp.setattr("culler.server.ai._packages", lambda: (("onnxruntime-gpu", "9.9.9"),))

    assert _ai_get(catalog, tmp_path, mp, setup)["device"] == NO_DEVICE


def test_get_ai_never_downloads(catalog: Catalog, tmp_path: Path, mp: pytest.MonkeyPatch) -> None:
    def setup(home: Path, model: Path) -> None:
        device.device_path(home).parent.mkdir(parents=True)
        device.device_path(home).write_bytes(b"{not json")
        part_path(home, models.DEFAULT).parent.mkdir(parents=True, exist_ok=True)
        part_path(home, models.DEFAULT).write_bytes(b"stale")

    with served(catalog, tmp_path, mp) as (ctx, c, server, spec):
        setup(ctx.home, model_path(ctx.home, spec))
        body = c.get("/api/ai").json()
        assert server.requests == []
    assert body["device"] == NO_DEVICE
    assert body["model"]["state"] != "downloading"
