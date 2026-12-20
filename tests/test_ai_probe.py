"""The provider probe on a fake runtime: warm-up, CPU match, fallback reasons and the cache."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import numpy as np
import numpy.typing as npt
import pytest

import culler.ai.probe as probe_mod
from culler.ai.probe import (
    MATCH_AT_LEAST,
    PROBE_VERSION,
    Outcome,
    Probe,
    WrongOutput,
    cpu_match,
    model_sha256,
    probe,
    probe_path,
    warm_up_batch,
)
from culler.ai.runtime import CPU, INPUT_SHAPE, PROVIDER_ORDER, ModelUnusable, ProviderSpec
from tests.fake_ort import Behaviour, FakeOrt, FakeSession

CUDA = "CUDAExecutionProvider"
MIGRAPHX = "MIGraphXExecutionProvider"
DML = "DmlExecutionProvider"
COREML = "CoreMLExecutionProvider"
OPENVINO = "OpenVINOExecutionProvider"
PACKAGES: tuple[tuple[str, str], ...] = (("onnxruntime", "1.32.0"),)


@pytest.fixture
def model(tmp_path: Path) -> Path:
    path = tmp_path / "models" / "dummy.onnx"
    path.parent.mkdir()
    path.write_bytes(bytes(range(256)) * 4)
    return path


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


def _run(ort: FakeOrt, model: Path, home: Path, **kwargs: object) -> Probe:
    return probe(ort, model, home=home, packages=PACKAGES, **kwargs)  # type: ignore[arg-type]


def _by_provider(result: Probe) -> dict[str, Outcome]:
    return {o.provider: o for o in result.outcomes}


def _rows_with_cosine(cos: float) -> tuple[npt.NDArray[np.float32], npt.NDArray[np.float32]]:
    ref = np.zeros((2, 8), dtype=np.float32)
    ref[:, 0] = 1.0
    out = ref.copy()
    out[:, 1] = np.tan(np.arccos(cos))
    return ref, out


# --- small parts -------------------------------------------------------------------------


def test_probe_path_is_under_ai(home: Path) -> None:
    assert probe_path(home) == home / "ai" / "probe.json"


def test_model_sha256_matches_hashlib(model: Path) -> None:
    import hashlib

    assert model_sha256(model) == hashlib.sha256(model.read_bytes()).hexdigest()


def test_warm_up_batch_is_fixed_and_normalised() -> None:
    a, b = warm_up_batch(), warm_up_batch()
    assert a.shape == INPUT_SHAPE
    assert a.dtype == np.float32
    assert np.array_equal(a, b)
    mean = np.array([0.485, 0.456, 0.406])
    std = np.array([0.229, 0.224, 0.225])
    x = np.random.default_rng(0).random(INPUT_SHAPE, dtype=np.float32)
    want = (x - mean.reshape(1, 3, 1, 1)) / std.reshape(1, 3, 1, 1)
    assert np.allclose(a, want, atol=1e-6)


def test_cpu_match_raises_on_wrong_shape_or_nan() -> None:
    ref = np.ones((16, 4), dtype=np.float32)
    with pytest.raises(WrongOutput, match=r"^output has the wrong shape \(16, 3\)$"):
        cpu_match(ref, np.ones((16, 3), dtype=np.float32))
    bad = ref.copy()
    bad[2, 1] = np.inf
    with pytest.raises(WrongOutput, match=r"^output is not finite$"):
        cpu_match(ref, bad)


def test_cpu_match_flattens_rows_per_item() -> None:
    ref = np.random.default_rng(1).standard_normal((16, 5, 8)).astype(np.float32)
    assert cpu_match(ref, ref.copy()) == pytest.approx(1.0)


def test_match_threshold_is_0_99() -> None:
    assert MATCH_AT_LEAST == 0.99
    assert cpu_match(*_rows_with_cosine(0.9899)) < MATCH_AT_LEAST
    assert cpu_match(*_rows_with_cosine(0.9901)) >= MATCH_AT_LEAST


# --- choosing ----------------------------------------------------------------------------


def test_first_passing_provider_is_chosen(model: Path, home: Path) -> None:
    ort = FakeOrt([CUDA, COREML, CPU])
    result = _run(ort, model, home)
    assert result.chosen == CUDA
    assert result.cached is False
    assert [o.provider for o in result.outcomes] == list(PROVIDER_ORDER)
    out = _by_provider(result)
    assert out[CUDA].state == "chosen"
    match = out[CUDA].cpu_match
    assert match is not None and match >= 0.99
    assert out[COREML].state == "not_tried"
    assert out[COREML].reason == "an earlier one passed"
    assert out[CPU].state == "passed"
    assert out[CPU].reason == "fallback"
    for name in (MIGRAPHX, DML, OPENVINO):
        assert out[name].state == "unavailable"
        assert out[name].reason == "not in this onnxruntime"
    # CoreML was never opened.
    firsts = [c[0][0] if isinstance(c[0][0], str) else c[0][0][0] for c in ort.calls]
    assert COREML not in firsts


@pytest.mark.parametrize(
    ("behaviour", "prefix"),
    [
        ("fails_to_start", "could not start: "),
        ("drops_to_cpu", "started on CPU instead"),
        ("run_fails", "warm-up failed: "),
        ("wrong_shape", "output has the wrong shape"),
        ("nan", "output is not finite"),
        ("garbage", "doesn't match CPU ("),
        ("slightly_off", "doesn't match CPU (0.9"),
    ],
)
def test_failures_fall_through_with_reasons(
    model: Path, home: Path, behaviour: Behaviour, prefix: str
) -> None:
    result = _run(FakeOrt([COREML, CPU], {COREML: behaviour}), model, home)
    out = _by_provider(result)
    assert out[COREML].state == "failed"
    assert out[COREML].reason.startswith(prefix)
    assert "\n" not in out[COREML].reason
    assert result.chosen == CPU
    assert out[CPU].state == "chosen"
    assert out[CPU].reason == "no faster provider passed"


def test_fixed_reasons_name_no_provider(model: Path, home: Path) -> None:
    result = _run(FakeOrt([COREML, CPU], {COREML: "drops_to_cpu"}), model, home)
    assert _by_provider(result)[COREML].reason == "started on CPU instead"
    result = _run(FakeOrt([COREML, CPU], {COREML: "run_fails"}), model, home, fresh=True)
    assert _by_provider(result)[COREML].reason == "warm-up failed: fake run failed"


def test_provider_dropped_at_start_is_failed_not_chosen(model: Path, home: Path) -> None:
    result = _run(FakeOrt([CUDA, COREML, CPU], {CUDA: "drops_to_cpu"}), model, home)
    out = _by_provider(result)
    assert out[CUDA].state == "failed"
    assert out[CUDA].reason == "started on CPU instead"
    assert result.chosen == COREML


# --- timing ------------------------------------------------------------------------------


def _stepping_clock(step: float = 0.5) -> Callable[[], float]:
    now = [0.0]

    def clock() -> float:
        now[0] += step
        return now[0]

    return clock


def test_speed_from_the_timed_run(model: Path, home: Path) -> None:
    result = _run(FakeOrt([COREML, CPU]), model, home, clock=_stepping_clock())
    out = _by_provider(result)
    assert out[COREML].photos_per_s == 32.0
    assert out[CPU].photos_per_s == 32.0


class _RecordingOrt(FakeOrt):
    """Logs ("run", provider, n) for each session run, alongside the clock's ("clock",) calls."""

    def __init__(self, available: list[str], events: list[tuple[object, ...]]) -> None:
        super().__init__(available)
        self.events = events

    def InferenceSession(
        self,
        path: str,
        sess_options: object | None = None,
        providers: Sequence[ProviderSpec] | None = None,
    ) -> FakeSession:
        session = super().InferenceSession(path, sess_options, providers)  # type: ignore[arg-type]
        name = session.get_providers()[0]
        inner = session.run
        count = [0]
        events = self.events

        def run(
            output_names: None, feed: Mapping[str, npt.NDArray[np.float32]], /
        ) -> list[npt.NDArray[np.float32]]:
            count[0] += 1
            events.append(("run", name, count[0]))
            return inner(output_names, feed)

        session.run = run  # type: ignore[method-assign]
        return session


def test_the_compile_run_is_not_timed(model: Path, home: Path) -> None:
    events: list[tuple[object, ...]] = []

    def clock() -> float:
        events.append(("clock",))
        return float(len(events))

    _run(_RecordingOrt([COREML, CPU], events), model, home, clock=clock)
    for name in (CPU, COREML):
        assert [e for e in events if e[0] == "run" and e[1] == name] == [
            ("run", name, 1),
            ("run", name, 2),
        ]
    clocks = [i for i, e in enumerate(events) if e == ("clock",)]
    assert len(clocks) == 4
    timed = [events[a + 1 : b] for a, b in zip(clocks[::2], clocks[1::2], strict=True)]
    assert timed == [[("run", CPU, 2)], [("run", COREML, 2)]]


# --- unusable models ---------------------------------------------------------------------


def test_model_cpu_cannot_open_is_unusable(model: Path, home: Path) -> None:
    with pytest.raises(ModelUnusable, match=r"^can't open the model"):
        _run(FakeOrt([COREML, CPU], {CPU: "fails_to_start"}), model, home)


def test_model_of_wrong_size_is_unusable(model: Path, home: Path) -> None:
    with pytest.raises(ModelUnusable):
        _run(FakeOrt([CPU], input_shape=[1, 3, 518, 518]), model, home)


@pytest.mark.parametrize("behaviour", ["run_fails", "nan", "wrong_shape"])
def test_model_that_misbehaves_on_cpu_is_unusable(
    model: Path, home: Path, behaviour: Behaviour
) -> None:
    ort = FakeOrt([CPU], {CPU: behaviour})
    if behaviour == "wrong_shape":
        # One row per item is still true for a narrower output: that model is usable.
        assert _run(ort, model, home).chosen == CPU
        return
    with pytest.raises(ModelUnusable):
        _run(ort, model, home)


def test_missing_model_is_unusable(tmp_path: Path, home: Path) -> None:
    with pytest.raises(ModelUnusable, match=r"^can't read the model"):
        _run(FakeOrt([CPU]), tmp_path / "nope.onnx", home)


# --- cache -------------------------------------------------------------------------------


def test_result_is_cached_and_reused(model: Path, home: Path) -> None:
    first = _run(FakeOrt([COREML, CPU]), model, home)
    assert probe_path(home).is_file()
    ort = FakeOrt([COREML, CPU])
    second = _run(ort, model, home)
    assert second.cached is True
    assert ort.calls == []
    assert second.outcomes == first.outcomes
    assert second.chosen == first.chosen
    assert second.tested_at == first.tested_at


def test_cache_file_layout(model: Path, home: Path) -> None:
    result = _run(FakeOrt([COREML, CPU]), model, home)
    data = json.loads(probe_path(home).read_text(encoding="utf-8"))
    assert data["key"] == {
        "probe_version": PROBE_VERSION,
        "onnxruntime": "1.32.0",
        "packages": [["onnxruntime", "1.32.0"]],
        "model_sha256": model_sha256(model),
        "available": sorted([COREML, CPU]),
    }
    assert data["chosen"] == COREML
    assert data["tested_at"] == result.tested_at
    assert len(data["outcomes"]) == len(PROVIDER_ORDER)


@pytest.mark.parametrize("change", ["version", "model", "available", "packages", "probe_version"])
def test_cache_key_changes_reprobe(
    model: Path, home: Path, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(FakeOrt([COREML, CPU]), model, home)
    ort = FakeOrt([COREML, CPU])
    packages = PACKAGES
    if change == "version":
        ort = FakeOrt([COREML, CPU], version="1.33.0")
    elif change == "model":
        model.write_bytes(b"other bytes")
    elif change == "available":
        ort = FakeOrt([CUDA, COREML, CPU])
    elif change == "packages":
        packages = (("onnxruntime", "1.32.0"), ("onnxruntime-gpu", "1.32.0"))
    else:
        monkeypatch.setattr(probe_mod, "PROBE_VERSION", PROBE_VERSION + 1)
    result = probe(ort, model, home=home, packages=packages)
    assert result.cached is False
    assert ort.calls


def test_fresh_ignores_and_rewrites_the_cache(model: Path, home: Path) -> None:
    _run(FakeOrt([COREML, CPU]), model, home)
    ort = FakeOrt([COREML, CPU], {COREML: "garbage"})
    result = _run(ort, model, home, fresh=True)
    assert result.cached is False
    assert ort.calls
    assert result.chosen == CPU
    again = _run(FakeOrt([COREML, CPU]), model, home)
    assert again.cached is True
    assert again.chosen == CPU


@pytest.mark.parametrize("content", [b'{"key": ', b"\xff\xfe"])
def test_corrupt_cache_is_reprobed(model: Path, home: Path, content: bytes) -> None:
    probe_path(home).parent.mkdir(parents=True)
    probe_path(home).write_bytes(content)
    ort = FakeOrt([COREML, CPU])
    result = _run(ort, model, home)
    assert result.cached is False
    assert ort.calls
    assert json.loads(probe_path(home).read_text(encoding="utf-8"))["chosen"] == COREML


def _other_shapes(good: dict[str, object]) -> list[object]:
    missing = json.loads(json.dumps(good))
    del missing["outcomes"][0]["reason"]
    bad_state = json.loads(json.dumps(good))
    bad_state["outcomes"][0]["state"] = "maybe"
    return [[], {"key": 1}, missing, bad_state]


def test_cache_of_another_shape_is_reprobed(model: Path, home: Path) -> None:
    _run(FakeOrt([COREML, CPU]), model, home)
    good = json.loads(probe_path(home).read_text(encoding="utf-8"))
    for shape in _other_shapes(good):
        probe_path(home).write_text(json.dumps(shape), encoding="utf-8")
        ort = FakeOrt([COREML, CPU])
        result = _run(ort, model, home)
        assert result.cached is False, shape
        assert ort.calls, shape


def test_unwritable_home_still_reports(
    model: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(src: object, dst: object) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(os, "replace", refuse)
    result = _run(FakeOrt([COREML, CPU]), model, home)
    assert result.chosen == COREML
    assert result.note == "couldn't save the result: read-only"
    folder = probe_path(home).parent
    leftovers = sorted(p.name for p in folder.iterdir()) if folder.exists() else []
    assert leftovers in ([], ["coreml-cache"])


def test_cache_write_is_atomic(model: Path, home: Path) -> None:
    result = _run(FakeOrt([COREML, CPU]), model, home)
    assert result.note is None
    names = sorted(p.name for p in probe_path(home).parent.iterdir())
    assert names in (["probe.json"], ["coreml-cache", "probe.json"])


def test_on_try_names_each_provider_run(model: Path, home: Path) -> None:
    tried: list[str] = []
    _run(FakeOrt([COREML, CPU]), model, home, on_try=tried.append)
    assert tried == ["CPU", "CoreML"]
    tried.clear()
    assert _run(FakeOrt([COREML, CPU]), model, home, on_try=tried.append).cached
    assert tried == []


def test_non_numeric_output_is_not_finite(model: Path, home: Path) -> None:
    result = _run(FakeOrt([COREML, CPU], {COREML: "strings"}), model, home)
    out = _by_provider(result)
    assert out[COREML].state == "failed"
    assert out[COREML].reason == "output is not finite"
    assert result.chosen == CPU


def test_an_odd_error_in_the_match_is_a_failure_not_a_crash(
    model: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def odd(*_args: object) -> float:
        raise ValueError("odd")

    monkeypatch.setattr(probe_mod, "cpu_match", odd)
    result = _run(FakeOrt([COREML, CPU], {COREML: "ok"}), model, home)
    assert _by_provider(result)[COREML].reason == "output is not finite"
    assert result.chosen == CPU


# --- the providers Culler stopped using (device.json) ------------------------------------


def _asked(ort: FakeOrt) -> list[str]:
    """The provider each session was opened on, in order."""
    return [first if isinstance(first, str) else first[0] for (first, *_), _ in ort.calls]


def test_probe_skips_an_avoided_provider(model: Path, home: Path) -> None:
    ort = FakeOrt([COREML, OPENVINO, CPU])
    why = "it stopped … (2026-12-20)"
    result = _run(ort, model, home, avoid={COREML: why})
    out = _by_provider(result)
    assert (out[COREML].state, out[COREML].reason) == ("failed", f"not used: {why}")
    assert out[OPENVINO].state == "chosen"
    assert result.chosen == OPENVINO
    assert COREML not in _asked(ort)
    assert OPENVINO in _asked(ort)


def test_an_avoided_provider_gets_no_on_try(model: Path, home: Path) -> None:
    tried: list[str] = []
    _run(FakeOrt([COREML, CPU]), model, home, avoid={COREML: "x"}, on_try=tried.append)
    assert tried == ["CPU"]


def test_avoid_changes_the_cache_key_only_when_set(model: Path, home: Path) -> None:
    _run(FakeOrt([COREML, OPENVINO, CPU]), model, home)
    nothing: tuple[Mapping[str, str] | None, ...] = (None, {})
    for empty in nothing:
        ort = FakeOrt([COREML, OPENVINO, CPU])
        assert _run(ort, model, home, avoid=empty).cached, empty
        assert ort.calls == []
    ort = FakeOrt([COREML, OPENVINO, CPU])
    result = _run(ort, model, home, avoid={COREML: "x"})
    assert result.cached is False
    assert ort.calls
    assert result.chosen == OPENVINO
    key = json.loads(probe_path(home).read_text(encoding="utf-8"))["key"]
    assert key["avoid"] == [COREML]
    assert _run(FakeOrt([COREML, OPENVINO, CPU]), model, home, avoid={COREML: "y"}).cached
