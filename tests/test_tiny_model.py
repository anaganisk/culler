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
