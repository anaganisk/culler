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


def test_real_model_embeds_thumbnails(model: Path, ort: OrtLike, tmp_path: Path) -> None:
    """32 seeded thumbnails through SpawnedEngine: unit vectors that match the CPU CLS row, and
    that put a dimmed copy of a scene nearer than a different scene."""
    import threading
    import time

    import numpy as np

    from culler.ai.embedder import prepare, to_pixels
    from culler.ai.engine import SpawnedEngine
    from tests.fixtures import assert_in_temp
    from tests.fixtures.images import encode_jpeg, scene

    assert_in_temp(tmp_path)
    folder = tmp_path / "thumbs"
    folder.mkdir()
    for i in range(32):
        (folder / f"{i}.jpg").write_bytes(encode_jpeg(scene(i, 480, 320), quality=80))
    dim = scene(0, 480, 320).astype(np.float32) * 0.9
    (folder / "dim.jpg").write_bytes(encode_jpeg(dim.astype(np.uint8), quality=80))
    pixels = np.zeros((48, 224, 224, 3), dtype=np.uint8)
    paths = [folder / f"{i}.jpg" for i in range(32)] + [folder / "dim.jpg"]
    for i, path in enumerate(paths):
        pixels[i] = prepare(path)

    eng = SpawnedEngine(model, tmp_path)
    stop = threading.Event()
    try:
        provider = eng.start(stop)
        t0 = time.perf_counter()
        for b in range(3):
            eng.send(b, pixels[b * 16 : (b + 1) * 16], 16 if b < 2 else 1)
        got = [eng.receive() for _ in range(3)]
        seconds = time.perf_counter() - t0
    finally:
        eng.close(now=True)
    vecs = np.concatenate([g[1] for g in got]).astype(np.float32)
    assert vecs.shape == (33, 384)
    assert all(not g[2] for g in got)
    assert np.allclose(np.linalg.norm(vecs, axis=1), 1.0, atol=5e-3)

    session = session_for(ort, model, CPU, home=tmp_path, fixed={})
    name = session.get_inputs()[0].name
    ref = np.concatenate(
        [
            session.run(None, {name: to_pixels(pixels[b * 16 : (b + 1) * 16])})[0][:, 0]
            for b in range(3)
        ]
    )[:33].astype(np.float32)
    ref /= np.linalg.norm(ref, axis=1, keepdims=True)
    assert (np.sum(vecs * ref, axis=1) >= 0.999).all()

    assert float(vecs[32] @ vecs[0]) >= 0.9
    assert float(vecs[32] @ vecs[1]) < float(vecs[32] @ vecs[0])
    print(f"\nreal model via {provider}: {33 / seconds:.0f} photos/s (includes warm batches)")
