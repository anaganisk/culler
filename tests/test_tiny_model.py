"""The tiny fixed-shape ONNX embedder used by the runtime tests."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from tests.fake_ort import TINY_MODEL

ort: Any = pytest.importorskip("onnxruntime")


def _session() -> Any:
    options = ort.SessionOptions()
    options.log_severity_level = 3
    return ort.InferenceSession(str(TINY_MODEL), options, providers=["CPUExecutionProvider"])


def test_tiny_model_is_small() -> None:
    assert 0 < TINY_MODEL.stat().st_size < 200_000


def test_tiny_model_shape() -> None:
    session = _session()
    first = session.get_inputs()[0]
    assert first.name == "pixel_values"
    assert first.shape == [16, 3, 224, 224]
    assert session.get_outputs()[0].shape == [16, 384]


def test_tiny_model_is_deterministic() -> None:
    session = _session()
    rng = np.random.default_rng(0)
    batch = rng.standard_normal((16, 3, 224, 224), dtype=np.float32)
    one = session.run(None, {"pixel_values": batch})[0]
    two = session.run(None, {"pixel_values": batch})[0]
    assert np.array_equal(one, two)
    assert not np.all(one == one[0])


def test_tiny_model_runs_on_core_ml_and_matches_cpu() -> None:
    if "CoreMLExecutionProvider" not in ort.get_available_providers():
        pytest.skip("Core ML is not in this onnxruntime")
    options = ort.SessionOptions()
    options.log_severity_level = 3
    core_ml = {"ModelFormat": "MLProgram", "MLComputeUnits": "ALL", "RequireStaticInputShapes": "1"}
    session = ort.InferenceSession(
        str(TINY_MODEL),
        options,
        providers=[("CoreMLExecutionProvider", core_ml), "CPUExecutionProvider"],
    )
    assert session.get_providers()[0] == "CoreMLExecutionProvider"
    rng = np.random.default_rng(0)
    batch = rng.standard_normal((16, 3, 224, 224), dtype=np.float32)
    got = session.run(None, {"pixel_values": batch})[0]
    want = _session().run(None, {"pixel_values": batch})[0]
    cosines = np.sum(got * want, axis=1) / (
        np.linalg.norm(got, axis=1) * np.linalg.norm(want, axis=1)
    )
    assert np.all(cosines >= 0.99)
