"""The onnxruntime facade: provider order, options, sessions and the add-on's state."""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import numpy.typing as npt
import pytest

from culler.ai.runtime import (
    CPU,
    INPUT_SHAPE,
    PACKAGES,
    PROVIDER_ORDER,
    SHORT,
    AddOn,
    ModelUnusable,
    ProviderFellBack,
    candidates,
    coreml_cache_dir,
    fixed_dims,
    installed_packages,
    load_ort,
    provider_options,
    session_for,
)
from tests.fake_ort import TINY_MODEL, Behaviour, FakeOrt, FakeSession

CUDA = "CUDAExecutionProvider"
MIGRAPHX = "MIGraphXExecutionProvider"
DML = "DmlExecutionProvider"
COREML = "CoreMLExecutionProvider"
OPENVINO = "OpenVINOExecutionProvider"


def _no_packages(dist: str) -> str | None:
    return None


def test_order_is_cuda_migraphx_directml_coreml_openvino_cpu() -> None:
    assert PROVIDER_ORDER == (CUDA, MIGRAPHX, DML, COREML, OPENVINO, CPU)
    assert [SHORT[p] for p in PROVIDER_ORDER] == [
        "CUDA",
        "MIGraphX",
        "DirectML",
        "CoreML",
        "OpenVINO",
        "CPU",
    ]
    assert INPUT_SHAPE == (16, 3, 224, 224)


def test_candidates_filter_by_available() -> None:
    assert candidates(FakeOrt([COREML, CPU])) == ([COREML, CPU], [CUDA, MIGRAPHX, DML, OPENVINO])
    to_try, unavailable = candidates(FakeOrt(["TensorrtExecutionProvider", CPU]))
    assert to_try == [CPU]
    assert "TensorrtExecutionProvider" not in unavailable
    assert unavailable == [CUDA, MIGRAPHX, DML, COREML, OPENVINO]


def test_cpu_is_always_tried() -> None:
    to_try, unavailable = candidates(FakeOrt([]))
    assert to_try == [CPU]
    assert CPU not in unavailable


def test_coreml_options(tmp_path: Path) -> None:
    cache = coreml_cache_dir(tmp_path)
    assert provider_options(COREML, cache) == {
        "ModelFormat": "MLProgram",
        "MLComputeUnits": "ALL",
        "RequireStaticInputShapes": "1",
        "ModelCacheDirectory": str(tmp_path / "ai" / "coreml-cache"),
    }
    for other in (CUDA, MIGRAPHX, DML, OPENVINO, CPU):
        assert provider_options(other, cache) == {}


def test_coreml_options_keep_the_cache_path(tmp_path: Path) -> None:
    home = tmp_path / "Culler Höme"
    assert coreml_cache_dir(home) == home / "ai" / "coreml-cache"
    options = provider_options(COREML, coreml_cache_dir(home))
    assert options["ModelCacheDirectory"] == str(home / "ai" / "coreml-cache")
    ort = FakeOrt([COREML, CPU])
    session_for(ort, TINY_MODEL, COREML, home=home, fixed={})
    first = ort.calls[-1][0][0]
    assert isinstance(first, tuple)
    assert first[1]["ModelCacheDirectory"] == str(home / "ai" / "coreml-cache")


def test_directml_session_options(tmp_path: Path) -> None:
    ort = FakeOrt([DML, CUDA, COREML, OPENVINO, CPU])
    session_for(ort, TINY_MODEL, DML, home=tmp_path, fixed={})
    options = ort.calls[-1][1]
    assert options["enable_mem_pattern"] is False
    assert options["execution_mode"] == ort.ExecutionMode.ORT_SEQUENTIAL
    assert options["execution_mode_set"] is True
    for other in (CUDA, COREML, OPENVINO, CPU):
        session_for(ort, TINY_MODEL, other, home=tmp_path, fixed={})
        assert ort.calls[-1][1]["enable_mem_pattern"] is True
        assert ort.calls[-1][1]["execution_mode_set"] is False


def test_every_session_logs_errors_only(tmp_path: Path) -> None:
    ort = FakeOrt(list(PROVIDER_ORDER))
    for provider in PROVIDER_ORDER:
        session_for(ort, TINY_MODEL, provider, home=tmp_path, fixed={})
        assert ort.calls[-1][1]["log_severity_level"] == 3
    assert len(ort.calls) == len(PROVIDER_ORDER)


def test_session_passes_provider_then_cpu(tmp_path: Path) -> None:
    ort = FakeOrt([COREML, CPU])
    session = session_for(ort, TINY_MODEL, COREML, home=tmp_path, fixed={})
    assert ort.calls[-1][0] == [
        (COREML, provider_options(COREML, coreml_cache_dir(tmp_path))),
        CPU,
    ]
    assert session.get_providers()[0] == COREML
    assert ort.paths[-1] == str(TINY_MODEL)
    session_for(ort, TINY_MODEL, CPU, home=tmp_path, fixed={})
    assert ort.calls[-1][0] == [CPU]


def test_session_raises_when_provider_was_dropped(tmp_path: Path) -> None:
    ort = FakeOrt([CUDA, CPU], {CUDA: "drops_to_cpu"})
    with pytest.raises(ProviderFellBack):
        session_for(ort, TINY_MODEL, CUDA, home=tmp_path, fixed={})


def test_fixed_dims_maps_symbolic_names(tmp_path: Path) -> None:
    ort = FakeOrt([COREML, CPU], input_shape=["batch_size", 3, "height", "width"])
    cpu = session_for(ort, TINY_MODEL, CPU, home=tmp_path, fixed={})
    dims = fixed_dims(cpu)
    assert dims == {"batch_size": 16, "height": 224, "width": 224}
    assert ort.calls[-1][1]["free_dims"] == {}
    session_for(ort, TINY_MODEL, COREML, home=tmp_path, fixed=dims)
    assert ort.calls[-1][1]["free_dims"] == dims

    tiny = FakeOrt([CPU])
    assert fixed_dims(session_for(tiny, TINY_MODEL, CPU, home=tmp_path, fixed={})) == {}


@pytest.mark.parametrize(
    "shape",
    [[3, 224, 224], [16, 3, 224, None], [16, 3, "", 224], [16, 3, 224, 224, 1]],
)
def test_fixed_dims_refuses_odd_inputs(tmp_path: Path, shape: list[int | str | None]) -> None:
    ort = FakeOrt([CPU], input_shape=shape)
    with pytest.raises(ModelUnusable):
        fixed_dims(session_for(ort, TINY_MODEL, CPU, home=tmp_path, fixed={}))


def test_fixed_dims_refuses_other_sizes(tmp_path: Path) -> None:
    ort = FakeOrt([CPU], input_shape=[16, 3, 518, 518])
    with pytest.raises(ModelUnusable) as exc:
        fixed_dims(session_for(ort, TINY_MODEL, CPU, home=tmp_path, fixed={}))
    message = str(exc.value)
    assert "[16, 3, 518, 518]" in message
    assert str(INPUT_SHAPE) in message


def test_load_ort_not_installed() -> None:
    def importer(name: str) -> object:
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)

    assert load_ort(importer, _no_packages) == AddOn(None, (), None)

    def importer_no_name(name: str) -> object:
        raise ModuleNotFoundError("No module named 'onnxruntime'")

    assert load_ort(importer_no_name, _no_packages) == AddOn(None, (), None)


def test_load_ort_reports_import_errors() -> None:
    def importer(name: str) -> object:
        raise OSError("DLL load failed: the specified module could not be found.\nmore")

    addon = load_ort(importer, _no_packages)
    assert addon.ort is None
    assert addon.error == "DLL load failed: the specified module could not be found."


def test_load_ort_error_is_short_and_never_empty() -> None:
    def long(name: str) -> object:
        raise ImportError("x" * 500)

    def blank(name: str) -> object:
        raise ImportError("")

    def broken_dependency(name: str) -> object:
        raise ModuleNotFoundError("No module named 'numpy'", name="numpy")

    error = load_ort(long, _no_packages).error
    assert error is not None
    assert len(error) == 200
    assert load_ort(blank, _no_packages).error == "ImportError"
    assert load_ort(broken_dependency, _no_packages).error == "No module named 'numpy'"


def test_load_ort_returns_the_module() -> None:
    fake = FakeOrt([CPU])

    def importer(name: str) -> object:
        assert name == "onnxruntime"
        return fake

    def versions(dist: str) -> str | None:
        return "1.32.0" if dist == "onnxruntime" else None

    addon = load_ort(importer, versions)
    assert addon.ort is fake
    assert addon.packages == (("onnxruntime", "1.32.0"),)
    assert addon.error is None


def test_two_runtime_packages_are_a_conflict() -> None:
    versions = {"onnxruntime-gpu": "1.32.0", "onnxruntime": "1.32.0"}

    addon = load_ort(lambda name: FakeOrt([CPU]), versions.get)
    assert addon.packages == (("onnxruntime", "1.32.0"), ("onnxruntime-gpu", "1.32.0"))
    assert list(PACKAGES) == [
        "onnxruntime",
        "onnxruntime-gpu",
        "onnxruntime-directml",
        "onnxruntime-openvino",
    ]
    assert list(PACKAGES.values()) == ["default", "CUDA", "DirectML", "OpenVINO"]


def test_runtime_module_imports_without_onnxruntime() -> None:
    code = (
        "import sys; sys.modules['onnxruntime'] = None; "
        "import culler.ai.runtime as r; addon = r.load_ort(); "
        "print(addon.ort is None, addon.error)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert out.strip() == "True None"


def _cosines(a: npt.NDArray[np.float32], b: npt.NDArray[np.float32]) -> npt.NDArray[np.float64]:
    a64, b64 = a.astype(np.float64), b.astype(np.float64)
    return np.asarray(
        (a64 * b64).sum(axis=1) / (np.linalg.norm(a64, axis=1) * np.linalg.norm(b64, axis=1))
    )


def test_fake_matches_the_tiny_model(tmp_path: Path) -> None:
    real = pytest.importorskip("onnxruntime")
    batch = np.random.default_rng(0).standard_normal(INPUT_SHAPE, dtype=np.float32)
    fake = session_for(FakeOrt([CPU]), TINY_MODEL, CPU, home=tmp_path, fixed={})
    addon = load_ort(lambda name: real)
    assert addon.ort is not None
    actual = session_for(addon.ort, TINY_MODEL, CPU, home=tmp_path, fixed={})
    want = actual.run(None, {"pixel_values": batch})[0]
    got = fake.run(None, {"pixel_values": batch})[0]
    assert got.shape == want.shape == (16, 384)
    assert np.allclose(got, want, atol=1e-5)


def test_fake_behaviours(tmp_path: Path) -> None:
    batch = np.random.default_rng(0).standard_normal(INPUT_SHAPE, dtype=np.float32)
    kinds: list[Behaviour] = ["garbage", "nan", "wrong_shape", "slightly_off", "run_fails"]
    ort = FakeOrt([CUDA, CPU])
    reference = session_for(ort, TINY_MODEL, CPU, home=tmp_path, fixed={}).run(
        None, {"pixel_values": batch}
    )[0]
    out: dict[str, npt.NDArray[np.float32]] = {}
    for kind in kinds:
        ort.behaviour[CUDA] = kind
        session = session_for(ort, TINY_MODEL, CUDA, home=tmp_path, fixed={})
        if kind == "run_fails":
            with pytest.raises(RuntimeError):
                session.run(None, {"pixel_values": batch})
        else:
            out[kind] = session.run(None, {"pixel_values": batch})[0]
    assert _cosines(out["garbage"], reference).max() < 0.5
    assert np.isnan(out["nan"][3]).any() and np.isfinite(np.delete(out["nan"], 3, axis=0)).all()
    assert out["wrong_shape"].shape != reference.shape
    assert np.allclose(_cosines(out["slightly_off"], reference), 0.95, atol=1e-3)
    ort.behaviour[CUDA] = "fails_to_start"
    with pytest.raises(RuntimeError):
        session_for(ort, TINY_MODEL, CUDA, home=tmp_path, fixed={})


def test_load_ort_refuses_an_incomplete_module() -> None:
    """A leftover onnxruntime/ folder imports as an empty namespace package."""
    addon = load_ort(lambda name: types.ModuleType("onnxruntime"), _no_packages)
    assert addon.ort is None
    assert addon.error is not None
    assert addon.error.startswith("onnxruntime is incomplete (")
    assert "InferenceSession" in addon.error


def test_dist_version_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(dist: str) -> str:
        raise ValueError("bad METADATA")

    monkeypatch.setattr("culler.ai.runtime.version", broken)
    assert installed_packages() == ()
    assert load_ort(lambda name: FakeOrt([CPU])).packages == ()


def test_session_raises_when_no_provider_is_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FakeSession, "get_providers", lambda self: [])
    with pytest.raises(ProviderFellBack):
        session_for(FakeOrt([CUDA, CPU]), TINY_MODEL, CUDA, home=tmp_path, fixed={})


def test_fixed_dims_refuses_bool_dims(tmp_path: Path) -> None:
    ort = FakeOrt([CPU], input_shape=[16, True, 224, 224])
    with pytest.raises(ModelUnusable):
        fixed_dims(session_for(ort, TINY_MODEL, CPU, home=tmp_path, fixed={}))


def test_fixed_dims_refuses_a_model_with_no_inputs(tmp_path: Path) -> None:
    ort = FakeOrt([CPU], no_inputs=True)
    with pytest.raises(ModelUnusable, match="input"):
        fixed_dims(session_for(ort, TINY_MODEL, CPU, home=tmp_path, fixed={}))
