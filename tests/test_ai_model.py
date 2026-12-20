"""The real DINOv2-small (opt-in: `pytest -m ai_model` with CULLER_TEST_MODEL_HOME set).

Run `culler model download` with CULLER_HOME pointing at that folder first. These tests only
read the model; nothing here downloads it.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from culler.ai import models
from culler.ai.probe import model_sha256, probe, warm_up_batch
from culler.ai.runtime import CPU, OrtLike, fixed_dims, installed_packages, load_ort, session_for

pytestmark = pytest.mark.ai_model


@pytest.fixture(scope="module")
def model() -> Path:
    folder = os.environ.get("CULLER_TEST_MODEL_HOME")
    if not folder:
        pytest.skip("CULLER_TEST_MODEL_HOME isn't set")
    path = models.model_path(Path(folder))
    if not path.is_file():
        pytest.skip(f"{path} isn't there; run culler model download first")
    return path


@pytest.fixture(scope="module")
def ort() -> OrtLike:
    add_on = load_ort()
    if add_on.ort is None:
        pytest.skip("the AI add-on isn't installed")
    return add_on.ort


def test_the_real_file_matches_the_registry(model: Path) -> None:
    assert model.stat().st_size == models.DEFAULT.size
    assert model_sha256(model) == models.DEFAULT.sha256


def test_fixed_dims_of_the_real_model(model: Path, ort: OrtLike, tmp_path: Path) -> None:
    session = session_for(ort, model, CPU, home=tmp_path, fixed={})
    assert fixed_dims(session) == {
        "batch_size": 16,
        "num_channels": 3,
        "height": 224,
        "width": 224,
    }


def test_probe_picks_an_available_provider(model: Path, ort: OrtLike, tmp_path: Path) -> None:
    result = probe(ort, model, home=tmp_path, packages=installed_packages())
    assert result.chosen in ort.get_available_providers()


def test_cpu_output_shape(model: Path, ort: OrtLike, tmp_path: Path) -> None:
    session = session_for(ort, model, CPU, home=tmp_path, fixed={})
    name = session.get_inputs()[0].name
    out = session.run(None, {name: warm_up_batch()})[0]
    assert out.shape == (16, 257, 384)
