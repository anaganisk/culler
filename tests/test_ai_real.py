"""The probe on the real onnxruntime and the tiny model (skipped without onnxruntime)."""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pytest

from culler.ai.probe import MATCH_AT_LEAST, probe, probe_path
from culler.ai.runtime import CPU, ModelUnusable, OrtLike, installed_packages, load_ort
from tests.fake_ort import TINY_MODEL

onnxruntime = pytest.importorskip("onnxruntime")


@pytest.fixture
def ort() -> OrtLike:
    add_on = load_ort()
    assert add_on.ort is not None, add_on.error
    return add_on.ort


def test_real_runtime_picks_a_provider_and_matches_cpu(ort: OrtLike, tmp_path: Path) -> None:
    result = probe(ort, TINY_MODEL, home=tmp_path, packages=installed_packages())
    print([(o.provider, o.state, o.reason, o.photos_per_s, o.cpu_match) for o in result.outcomes])
    assert result.chosen in onnxruntime.get_available_providers()
    outcomes = {o.provider: o for o in result.outcomes}
    if result.chosen != CPU:
        match = outcomes[result.chosen].cpu_match
        assert match is not None and match >= MATCH_AT_LEAST
    cpu_speed = outcomes[CPU].photos_per_s
    assert cpu_speed is not None and cpu_speed > 0


def test_real_runtime_with_unicode_paths(ort: OrtLike, tmp_path: Path) -> None:
    model = tmp_path / "AI modèle ü" / "tiny embedder.onnx"
    model.parent.mkdir()
    shutil.copyfile(TINY_MODEL, model)
    home = tmp_path / "Culler Höme"
    result = probe(ort, model, home=home, packages=installed_packages())
    assert result.chosen in onnxruntime.get_available_providers()
    assert probe_path(home).is_file()


def test_real_runtime_reuses_its_cache(ort: OrtLike, tmp_path: Path) -> None:
    first = probe(ort, TINY_MODEL, home=tmp_path, packages=installed_packages())
    second = probe(ort, TINY_MODEL, home=tmp_path, packages=installed_packages())
    assert first.cached is False
    assert second.cached is True
    assert second.chosen == first.chosen


def test_real_runtime_refuses_a_broken_file(ort: OrtLike, tmp_path: Path) -> None:
    broken = tmp_path / "broken.onnx"
    broken.write_bytes(np.random.default_rng(3).bytes(1000))
    with pytest.raises(ModelUnusable, match=r"^can't open the model"):
        probe(ort, broken, home=tmp_path / "home", packages=installed_packages())
