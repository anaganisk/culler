"""The device memory: home/ai/device.json (docs/CONTRIBUTING.md §2)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from culler.ai import device
from culler.ai.device import CRASHED, Avoided, Device
from culler.ai.runtime import COREML, CPU, DML

FIXED = datetime(2026, 12, 20, 14, 2, 11, tzinfo=timezone(timedelta(hours=1)))
STAMP = "2026-12-20T14:02:11+01:00"


def fixed() -> datetime:
    return FIXED


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "Hömé with spaces"


@pytest.fixture
def model(tmp_path: Path) -> Path:
    return tmp_path / "dinov2-small-f22797ea.onnx"


def test_load_without_file_is_empty_and_makes_nothing(home: Path, model: Path) -> None:
    assert device.load(home, model) == Device.EMPTY
    assert not (home / "ai").exists()


def test_avoid_then_load(home: Path, model: Path) -> None:
    assert device.avoid(home, model, COREML, CRASHED, now=fixed) is None
    assert device.load(home, model).avoid == {COREML: Avoided(STAMP, CRASHED)}
    assert device.avoid(home, model, DML, "x", now=fixed) is None
    assert set(device.load(home, model).avoid) == {COREML, DML}


def test_record_run_keeps_avoid(home: Path, model: Path) -> None:
    device.avoid(home, model, COREML, CRASHED, now=fixed)
    assert device.record_run(home, model, used=CPU, problem=None, now=fixed) is None
    d = device.load(home, model)
    assert d.used == CPU and d.ran_at == STAMP and d.problem is None
    assert COREML in d.avoid
    device.record_run(home, model, used=CPU, problem="failed", now=fixed)
    d = device.load(home, model)
    assert d.problem == "failed" and d.problem_at == STAMP
    device.record_run(home, model, used=CPU, problem=None, now=fixed)
    d = device.load(home, model)
    assert d.problem is None and d.problem_at is None


def test_other_key_reads_empty(home: Path, model: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    device.avoid(home, model, COREML, CRASHED, now=fixed)
    monkeypatch.setattr(device, "installed_packages", lambda: (("onnxruntime", "9.9.9"),))
    assert device.load(home, model) == Device.EMPTY
    device.record_run(home, model, used=CPU, problem=None, now=fixed)
    assert device.load(home, model).avoid == {}
    monkeypatch.undo()
    assert device.load(home, model) == Device.EMPTY
    other = model.with_name("other-12345678.onnx")
    device.avoid(home, model, COREML, CRASHED, now=fixed)
    assert device.load(home, other) == Device.EMPTY


def _good(model: Path) -> dict[str, object]:
    return {
        "key": device.key_for(model),
        "used": CPU,
        "ran_at": STAMP,
        "avoid": {COREML: {"at": STAMP, "why": CRASHED}},
        "problem": None,
        "problem_at": None,
    }


def _case(name: str, model: Path) -> bytes:
    d = _good(model)
    if name == "not_json":
        return b"nope"
    if name == "list":
        return b"[1, 2]"
    if name == "avoid_not_dict":
        d["avoid"] = [COREML]
    elif name == "no_why":
        d["avoid"] = {COREML: {"at": STAMP}}
    elif name == "used_number":
        d["used"] = 7
    elif name == "bad_problem":
        d["problem"] = "weird"
    elif name == "truncated":
        return json.dumps(d).encode()[:40]
    return json.dumps(d).encode()


@pytest.mark.parametrize(
    "name",
    ["not_json", "list", "avoid_not_dict", "no_why", "used_number", "bad_problem", "truncated"],
)
def test_damaged_file_reads_empty(home: Path, model: Path, name: str) -> None:
    path = device.device_path(home)
    path.parent.mkdir(parents=True)
    path.write_bytes(_case(name, model))
    assert device.load(home, model) == Device.EMPTY


def test_whole_file_reads_back(home: Path, model: Path) -> None:
    path = device.device_path(home)
    path.parent.mkdir(parents=True)
    path.write_bytes(_case("ok", model))
    assert device.load(home, model).used == CPU


def test_write_failure_is_a_note(home: Path, model: Path) -> None:
    home.mkdir(parents=True)
    (home / "ai").write_text("a file, not a folder")
    note = device.avoid(home, model, COREML, CRASHED, now=fixed)
    assert note is not None and note.startswith("couldn't save the result:")
    assert device.load(home, model) == Device.EMPTY


def test_writes_are_atomic(home: Path, model: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    device.avoid(home, model, COREML, CRASHED, now=fixed)
    path = device.device_path(home)
    before = path.read_bytes()

    def boom(*a: object, **k: object) -> None:
        raise OSError("disk went away")

    monkeypatch.setattr(os, "replace", boom)
    note = device.avoid(home, model, DML, "x", now=fixed)
    monkeypatch.undo()
    assert note is not None and "disk went away" in note
    assert path.read_bytes() == before
    assert list(path.parent.glob(".device-*.tmp")) == []


def test_forget_avoided(home: Path, model: Path) -> None:
    assert device.forget_avoided(home, model) is None
    assert not (home / "ai").exists()
    device.avoid(home, model, COREML, CRASHED, now=fixed)
    device.record_run(home, model, used=CPU, problem=None, now=fixed)
    assert device.forget_avoided(home, model) is None
    d = device.load(home, model)
    assert d.avoid == {} and d.used == CPU
