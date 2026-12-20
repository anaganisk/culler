"""`culler doctor`: the add-ons, the model and the provider chosen, and why."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import socket
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

import culler.doctor as doctor_mod
from culler.ai import device, models
from culler.ai.models import ModelSpec
from culler.ai.probe import Probe, model_sha256
from culler.ai.runtime import AddOn, ModelUnusable
from culler.cli import main
from culler.doctor import Report, exit_code, gather, to_json, to_text
from tests.fake_ort import TINY_MODEL, FakeOrt
from tests.test_instance import _hold, _stop

CPU = "CPUExecutionProvider"
COREML = "CoreMLExecutionProvider"
ONE: tuple[tuple[str, str], ...] = (("onnxruntime", "1.32.0"),)
TOP_KEYS = {
    "culler", "python", "os", "arch", "data_folder", "data_folder_exists", "heic", "ai",
    "model", "providers", "device",
}  # fmt: skip
OUTCOME_KEYS = {"provider", "short", "state", "reason", "photos_per_s", "cpu_match"}


def _fake(behaviour: dict[str, str] | None = None) -> AddOn:
    return AddOn(FakeOrt([COREML, CPU], behaviour), ONE, None)  # type: ignore[arg-type]


def _lines(report: Report) -> list[str]:
    return to_text(report).splitlines()


def _starting(report: Report, prefix: str) -> list[str]:
    return [line for line in _lines(report) if line.startswith(prefix)]


def test_doctor_text_without_add_on(tmp_path: Path) -> None:
    report = gather(home=tmp_path, addon=AddOn(None, (), None))
    lines = _lines(report)
    assert "AI add-on    not installed (the cpu, cuda, directml or openvino extra adds it)" in lines
    assert "Model        not downloaded (culler model download gets it)" in lines
    assert not _starting(report, "Providers")
    assert exit_code(report) == 0


def test_doctor_text_when_the_add_on_cant_start(tmp_path: Path) -> None:
    report = gather(home=tmp_path, addon=AddOn(None, ONE, "DLL load failed"))
    lines = _lines(report)
    assert "AI add-on    can't start: DLL load failed" in lines
    assert _starting(report, "Data folder  ")
    assert _starting(report, "HEIC add-on  ")
    assert exit_code(report) == 0


def test_doctor_warns_about_two_packages(tmp_path: Path) -> None:
    two = (("onnxruntime", "1.32.0"), ("onnxruntime-gpu", "1.32.0"))
    report = gather(home=tmp_path, addon=AddOn(None, two, "DLL load failed"))
    assert (
        "Warning      onnxruntime, onnxruntime-gpu are both installed and overwrite each other."
        " Keep one."
    ) in _lines(report)


def test_doctor_names_the_package(tmp_path: Path) -> None:
    report = gather(home=tmp_path, addon=_fake())
    assert "AI add-on    onnxruntime 1.32.0 (default package)" in _lines(report)
    assert not _starting(report, "Warning")


def test_doctor_without_model_lists_providers(tmp_path: Path) -> None:
    home = tmp_path / "home"
    report = gather(home=home, addon=_fake())
    assert "Providers    CoreML, CPU; tested once there is a model" in _lines(report)
    assert report.probe is None
    assert not home.exists()


def test_doctor_with_model_reports_the_choice(tmp_path: Path) -> None:
    report = gather(model=TINY_MODEL, home=tmp_path, addon=_fake({COREML: "ok"}))
    assert report.model.state == "ok"
    assert _starting(report, "CoreML       chosen: first in Culler's order to pass warm-up (")
    assert _starting(report, "CPU          fallback, ")
    assert "Skipped      CUDA, MIGraphX, DirectML, OpenVINO: not in this onnxruntime" in _lines(
        report
    )
    assert _starting(report, "Tested       ")
    name = TINY_MODEL.name
    model_line = _starting(report, "Model        ")
    assert model_line and re.match(
        rf"^Model        {re.escape(name)}, \d+\.\d MB, sha256 [0-9a-f]{{12}}…$", model_line[0]
    )
    assert exit_code(report) == 0


def test_doctor_reports_a_failed_provider(tmp_path: Path) -> None:
    report = gather(model=TINY_MODEL, home=tmp_path, addon=_fake({COREML: "garbage"}))
    assert _starting(report, "CoreML       failed: doesn't match CPU (")
    assert _starting(report, "CPU          chosen: no faster provider passed")


def test_doctor_first_line(tmp_path: Path) -> None:
    first = _lines(gather(home=tmp_path, addon=AddOn(None, (), None)))[0]
    pattern = r"^Culler 0\.0\.0 · Python \d+\.\d+\.\d+ · (macOS|Windows|Linux|.+) \S+$"
    assert re.match(pattern, first)


def test_doctor_data_folder_not_made_yet(tmp_path: Path) -> None:
    home = tmp_path / "none"
    report = gather(home=home, addon=AddOn(None, (), None))
    assert f"Data folder  {home} (not made yet)" in _lines(report)
    made = gather(home=tmp_path, addon=AddOn(None, (), None))
    assert f"Data folder  {tmp_path}" in _lines(made)


def test_doctor_creates_nothing_without_a_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "none"
    monkeypatch.setenv("CULLER_HOME", str(home))
    assert main(["doctor"]) == 0
    assert "(not made yet)" in capsys.readouterr().out
    assert not home.exists()


def test_doctor_heic_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = gather(home=tmp_path, addon=AddOn(None, (), None))
    assert _starting(report, "HEIC add-on  pillow-heif ")
    monkeypatch.setattr(doctor_mod, "version_of", lambda _dist: None)
    report = gather(home=tmp_path, addon=AddOn(None, (), None))
    assert "HEIC add-on  not installed (iPhone photos wait for it)" in _lines(report)


def test_doctor_json_shape(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == TOP_KEYS
    assert set(data["ai"]) == {"installed", "packages", "error"}
    assert set(data["model"]) == {"state", "name", "path", "size", "sha256", "error"}
    assert set(data["providers"]) == {
        "available", "chosen", "tested_at", "cached", "note", "outcomes"
    }  # fmt: skip
    for outcome in data["providers"]["outcomes"]:
        assert set(outcome) == OUTCOME_KEYS


def test_doctor_json_with_a_probe(tmp_path: Path) -> None:
    data = to_json(gather(model=TINY_MODEL, home=tmp_path, addon=_fake({COREML: "ok"})))
    json.dumps(data)  # serialisable as is
    providers = data["providers"]
    assert isinstance(providers, dict)
    assert providers["chosen"] == COREML
    assert providers["available"] == [COREML, CPU]
    assert len(providers["outcomes"]) == 6
    for outcome in providers["outcomes"]:
        assert set(outcome) == OUTCOME_KEYS
    model = data["model"]
    assert isinstance(model, dict) and model["state"] == "ok"
    assert model["path"] == str(TINY_MODEL)
    assert model["size"] == TINY_MODEL.stat().st_size


def test_doctor_progress_goes_to_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("onnxruntime")
    monkeypatch.setenv("CULLER_HOME", str(tmp_path))
    assert main(["doctor", "--json", "--model", str(TINY_MODEL), "--fresh"]) == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["model"]["state"] == "ok"
    assert "Testing CPU (the first time can take a minute)…" in captured.err


def test_doctor_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CULLER_HOME", str(tmp_path / "home"))
    # No model, with whatever add-on is installed.
    assert main(["doctor"]) == 0
    # Add-on missing.
    assert exit_code(gather(home=tmp_path, addon=AddOn(None, (), None))) == 0
    # A model that isn't there.
    capsys.readouterr()
    assert main(["doctor", "--model", str(tmp_path / "missing.onnx")]) == 1
    assert "Model        can't use missing.onnx: " in capsys.readouterr().out
    # The add-on can't start while a model was given.
    broken = gather(model=TINY_MODEL, home=tmp_path, addon=AddOn(None, ONE, "DLL load failed"))
    assert broken.model.state == "unusable"
    assert broken.model.error == "the AI add-on can't start"
    assert exit_code(broken) == 1
    missing = gather(model=TINY_MODEL, home=tmp_path, addon=AddOn(None, (), None))
    assert missing.model.error == "the AI add-on isn't installed"
    assert exit_code(missing) == 1
    # Usage errors.
    with pytest.raises(SystemExit) as exc:
        main(["doctor", "--bogus"])
    assert exc.value.code == 2


def test_doctor_exit_code_for_random_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("onnxruntime")
    monkeypatch.setenv("CULLER_HOME", str(tmp_path / "home"))
    junk = tmp_path / "junk model.onnx"
    junk.write_bytes(np.random.default_rng(3).bytes(1000))
    assert main(["doctor", "--model", str(junk)]) == 1
    assert "Model        can't use junk model.onnx: can't open the model" in capsys.readouterr().out


def test_doctor_needs_no_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path(os.environ["CULLER_HOME"])

    def refuse(_folder: Path) -> None:
        pytest.fail("culler doctor took the instance lock")

    proc = _hold(home)
    try:
        monkeypatch.setattr("culler.instance.acquire", refuse)
        assert main(["doctor"]) == 0
    finally:
        _stop(proc)


def test_doctor_never_opens_the_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        pytest.fail("culler doctor opened the catalog")

    monkeypatch.setattr("culler.catalog.db.Catalog.__init__", refuse)
    assert main(["doctor"]) == 0


def test_doctor_makes_no_network_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("onnxruntime")
    monkeypatch.setenv("CULLER_HOME", str(tmp_path))

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("culler doctor tried the network")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    assert main(["doctor", "--model", str(TINY_MODEL), "--fresh"]) == 0


def test_doctor_fresh_reprobes(tmp_path: Path) -> None:
    addon = _fake({COREML: "ok"})
    first = gather(model=TINY_MODEL, home=tmp_path, addon=addon)
    assert first.probe is not None and first.probe.cached is False
    tested = _starting(first, "Tested       ")
    assert tested and "saved result" not in tested[0]
    assert tested[0].endswith(" (--fresh tests again)")

    tries: list[str] = []
    second = gather(model=TINY_MODEL, home=tmp_path, addon=addon, on_try=tries.append)
    assert tries == []  # the saved result, no runs
    tested = _starting(second, "Tested       ")
    assert tested and re.match(
        r"^Tested       \d{4}-\d\d-\d\d \d\d:\d\d, saved result \(--fresh tests again\)$",
        tested[0],
    )
    providers = to_json(second)["providers"]
    assert isinstance(providers, dict) and providers["cached"] is True

    third = gather(model=TINY_MODEL, home=tmp_path, addon=addon, fresh=True, on_try=tries.append)
    assert tries == ["CPU", "CoreML"]
    providers = to_json(third)["providers"]
    assert isinstance(providers, dict) and providers["cached"] is False


def test_doctor_shows_a_note_when_the_result_cant_be_saved(tmp_path: Path) -> None:
    home = tmp_path / "a file"
    home.write_bytes(b"not a folder")
    report = gather(model=TINY_MODEL, home=home, addon=_fake({COREML: "ok"}))
    tested = _starting(report, "Tested       ")
    assert tested and "; couldn't save the result: " in tested[0]
    assert exit_code(report) == 0


def test_doctor_text_never_says_delete(tmp_path: Path) -> None:
    for report in (
        gather(home=tmp_path / "x", addon=AddOn(None, (), None)),
        gather(model=TINY_MODEL, home=tmp_path, addon=_fake({COREML: "garbage"})),
        gather(model=tmp_path / "nope.onnx", home=tmp_path, addon=_fake()),
    ):
        assert "delete" not in to_text(report).lower()


def _cp1252() -> tuple[io.BytesIO, io.TextIOWrapper]:
    buf = io.BytesIO()
    return buf, io.TextIOWrapper(buf, encoding="cp1252", errors="strict")


@pytest.mark.parametrize("as_json", [False, True])
def test_doctor_writes_utf8_on_a_legacy_code_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, as_json: bool
) -> None:
    """Windows gives redirected output the locale code page; a non-Western path must not crash."""
    home = tmp_path / "Дом 家"
    monkeypatch.setenv("CULLER_HOME", str(home))
    out_buf, out = _cp1252()
    err_buf, err = _cp1252()
    monkeypatch.setattr("sys.stdout", out)
    monkeypatch.setattr("sys.stderr", err)
    args = argparse.Namespace(model=None, fresh=False, json=as_json)
    assert doctor_mod.run(args) == 0
    out.flush()
    err.flush()
    text = out_buf.getvalue().decode("utf-8")
    if as_json:
        assert json.loads(text)["data_folder"] == str(home)
    else:
        assert f"Data folder  {home} (not made yet)" in text.splitlines()
    err_buf.getvalue().decode("utf-8")


def test_doctor_turns_an_unexpected_probe_error_into_unusable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object, **_kwargs: object) -> Probe:
        raise RuntimeError("something odd\nsecond line")

    monkeypatch.setattr(doctor_mod, "probe", boom)
    report = gather(model=TINY_MODEL, home=tmp_path, addon=_fake())
    assert report.model.state == "unusable"
    assert report.model.error == "something odd"
    assert f"Model        can't use {TINY_MODEL.name}: something odd" in _lines(report)
    assert exit_code(report) == 1


def test_doctor_reports_a_model_with_no_inputs(tmp_path: Path) -> None:
    addon = AddOn(FakeOrt([COREML, CPU], no_inputs=True), ONE, None)
    report = gather(model=TINY_MODEL, home=tmp_path, addon=addon)
    assert report.model.state == "unusable"
    assert report.model.error is not None and "input" in report.model.error
    assert exit_code(report) == 1


def test_doctor_hides_the_providers_line_for_an_unusable_model(tmp_path: Path) -> None:
    report = gather(model=tmp_path / "missing.onnx", home=tmp_path, addon=_fake())
    assert report.model.state == "unusable"
    assert not _starting(report, "Providers")


def _install_small(home: Path, monkeypatch: pytest.MonkeyPatch) -> ModelSpec:
    """The tiny model standing in for DINOv2-small in the registry, installed under home."""
    spec = replace(
        models.DINOV2_SMALL,
        size=TINY_MODEL.stat().st_size,
        sha256=model_sha256(TINY_MODEL),
    )
    monkeypatch.setattr(models, "DEFAULT", spec)
    models.install_file(TINY_MODEL, home, spec)
    return spec


def test_doctor_default_model_not_downloaded(tmp_path: Path) -> None:
    report = gather(home=tmp_path, addon=AddOn(None, (), None))
    assert "Model        not downloaded (culler model download gets it)" in _lines(report)
    assert exit_code(report) == 0


def test_doctor_default_model_ready_probes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _install_small(tmp_path, monkeypatch)
    report = gather(home=tmp_path, addon=_fake({COREML: "ok"}))
    assert f"Model        DINOv2-small, {models.mb(spec.size)}, checksum ok" in _lines(report)
    assert _starting(report, "CoreML       chosen:")
    assert report.probe is not None
    assert exit_code(report) == 0


def test_doctor_default_model_broken_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _install_small(tmp_path, monkeypatch)
    models.model_path(tmp_path, spec).write_bytes(b"x" * spec.size)
    report = gather(home=tmp_path, addon=_fake({COREML: "ok"}))
    assert (
        "Model        DINOv2-small is damaged: the file is damaged (checksum doesn't match)"
        " (culler model download gets it again)"
    ) in _lines(report)
    assert report.probe is None
    assert exit_code(report) == 1


def test_doctor_ready_without_add_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = _install_small(tmp_path, monkeypatch)
    report = gather(home=tmp_path, addon=AddOn(None, (), None))
    lines = _lines(report)
    assert f"Model        DINOv2-small, {models.mb(spec.size)}, checksum ok" in lines
    assert "Providers    tested once the AI add-on is installed" in lines
    assert report.probe is None
    assert exit_code(report) == 0


def test_doctor_unusable_registry_model_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_small(tmp_path, monkeypatch)

    def refuse(*_args: object, **_kwargs: object) -> Probe:
        raise ModelUnusable("the model expects input [1]")

    monkeypatch.setattr(doctor_mod, "probe", refuse)
    report = gather(home=tmp_path, addon=_fake())
    assert "Model        can't use DINOv2-small: the model expects input [1]" in (_lines(report))
    assert exit_code(report) == 1


def test_doctor_model_flag_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_small(tmp_path, monkeypatch)  # a downloaded model doesn't change --model
    report = gather(model=TINY_MODEL, home=tmp_path, addon=_fake({COREML: "ok"}))
    assert report.model.name is None
    assert _starting(report, f"Model        {TINY_MODEL.name}, ")


def test_doctor_json_model_has_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = to_json(gather(home=tmp_path, addon=AddOn(None, (), None)))
    assert set(data) == TOP_KEYS
    model = data["model"]
    assert isinstance(model, dict) and model["name"] == "DINOv2-small"
    assert model["state"] == "not_downloaded"
    flagged = to_json(gather(model=TINY_MODEL, home=tmp_path, addon=_fake()))
    flagged_model = flagged["model"]
    assert isinstance(flagged_model, dict) and flagged_model["name"] is None


def _at(hour: int = 14, minute: int = 2) -> datetime:
    return datetime(2026, 12, 20, hour, minute).astimezone()


def test_doctor_shows_an_avoided_provider(tmp_path: Path) -> None:
    device.avoid(tmp_path, TINY_MODEL, COREML, device.CRASHED, now=_at)
    report = gather(model=TINY_MODEL, home=tmp_path, addon=_fake({COREML: "ok"}))
    lines = _lines(report)
    assert (
        "CoreML       failed: not used: it stopped Culler's lookalike process (2026-12-20)" in lines
    )
    assert _starting(report, "CPU          chosen: no faster provider passed")


def test_doctor_shows_the_last_update(tmp_path: Path) -> None:
    addon = _fake({COREML: "ok"})
    assert not _starting(gather(model=TINY_MODEL, home=tmp_path, addon=addon), "Last update")
    device.record_run(tmp_path, TINY_MODEL, used=CPU, problem="failed", now=_at)
    report = gather(model=TINY_MODEL, home=tmp_path, addon=addon)
    assert "Last update  ran on CPU, 2026-12-20 14:02; something went wrong (failed)" in _lines(
        report
    )
    device.record_run(tmp_path, TINY_MODEL, used=CPU, problem=None, now=_at)
    report = gather(model=TINY_MODEL, home=tmp_path, addon=addon)
    assert "Last update  ran on CPU, 2026-12-20 14:02" in _lines(report)


def test_doctor_fresh_forgets_avoided(tmp_path: Path) -> None:
    device.avoid(tmp_path, TINY_MODEL, COREML, device.CRASHED, now=_at)
    report = gather(model=TINY_MODEL, home=tmp_path, addon=_fake({COREML: "ok"}), fresh=True)
    assert _starting(report, "CoreML       chosen: ")
    assert device.load(tmp_path, TINY_MODEL).avoid == {}


def test_doctor_fresh_writes_no_device_file_when_there_was_none(tmp_path: Path) -> None:
    gather(model=TINY_MODEL, home=tmp_path, addon=_fake({COREML: "ok"}), fresh=True)
    assert not device.device_path(tmp_path).exists()


def test_doctor_json_device(tmp_path: Path) -> None:
    device.avoid(tmp_path, TINY_MODEL, COREML, device.CRASHED, now=_at)
    device.record_run(tmp_path, TINY_MODEL, used=CPU, problem="failed", now=_at)
    data = to_json(gather(model=TINY_MODEL, home=tmp_path, addon=_fake({COREML: "ok"})))
    block = data["device"]
    assert isinstance(block, dict)
    assert set(block) == {"used", "ran_at", "avoid", "problem", "problem_at"}
    assert block["used"] == CPU and block["problem"] == "failed"
    assert block["ran_at"] == block["problem_at"] == _at().isoformat(timespec="seconds")
    assert block["avoid"] == [
        {
            "provider": COREML,
            "short": "CoreML",
            "at": _at().isoformat(timespec="seconds"),
            "why": device.CRASHED,
        }
    ]
