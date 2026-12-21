"""A thin facade over onnxruntime: provider order, per-provider options and fixed-shape sessions.

onnxruntime is optional (the cpu, cuda, directml or openvino extra). It is imported only inside
`load_ort()`, so importing this module, `culler` or the server works without it. Every function
that touches the runtime takes it as `ort: OrtLike`, so tests can pass `tests/fake_ort.FakeOrt`.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Final, Protocol, cast

import numpy as np
import numpy.typing as npt

CPU: Final = "CPUExecutionProvider"
COREML: Final = "CoreMLExecutionProvider"
DML: Final = "DmlExecutionProvider"

PROVIDER_ORDER: Final[tuple[str, ...]] = (
    "CUDAExecutionProvider",
    "MIGraphXExecutionProvider",
    DML,
    COREML,
    "OpenVINOExecutionProvider",
    CPU,
)
SHORT: Final[dict[str, str]] = {
    "CUDAExecutionProvider": "CUDA",
    "MIGraphXExecutionProvider": "MIGraphX",
    DML: "DirectML",
    COREML: "CoreML",
    "OpenVINOExecutionProvider": "OpenVINO",
    CPU: "CPU",
}
FULL: Final[dict[str, str]] = {short: full for full, short in SHORT.items()}
BATCH: Final = 16
INPUT_SHAPE: Final = (16, 3, 224, 224)
PACKAGES: Final[dict[str, str]] = {
    "onnxruntime": "default",
    "onnxruntime-gpu": "CUDA",
    "onnxruntime-directml": "DirectML",
    "onnxruntime-openvino": "OpenVINO",
}
ERROR_CHARS: Final = 200
_NEEDED: Final = ("InferenceSession", "get_available_providers", "__version__")

ProviderSpec = str | tuple[str, dict[str, str]]


class ModelUnusable(Exception):
    """The model can't be opened or run the way Culler feeds it."""


class ProviderFellBack(RuntimeError):
    """onnxruntime quietly dropped the asked-for provider and kept only CPU."""


class NodeArgLike(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def shape(self) -> Sequence[int | str | None]: ...


class SessionOptionsLike(Protocol):
    log_severity_level: int
    enable_mem_pattern: bool
    execution_mode: object

    def add_free_dimension_override_by_name(self, name: str, value: int, /) -> None: ...


class SessionLike(Protocol):
    def get_providers(self) -> list[str]: ...
    def get_inputs(self) -> Sequence[NodeArgLike]: ...
    def run(
        self, output_names: None, input_feed: Mapping[str, npt.NDArray[np.float32]], /
    ) -> Sequence[npt.NDArray[Any]]: ...


class _ExecutionModes(Protocol):
    @property
    def ORT_SEQUENTIAL(self) -> object: ...


class OrtLike(Protocol):
    @property
    def __version__(self) -> str: ...
    @property
    def ExecutionMode(self) -> _ExecutionModes: ...
    def get_available_providers(self) -> list[str]: ...
    def SessionOptions(self) -> SessionOptionsLike: ...
    def InferenceSession(
        self,
        path: str,
        sess_options: SessionOptionsLike | None = None,
        providers: Sequence[ProviderSpec] | None = None,
    ) -> SessionLike: ...


@dataclass(frozen=True)
class AddOn:
    """The AI add-on as installed: the module (None if missing or broken), the onnxruntime
    distributions found (more than one is a conflict), and the import error's first line."""

    ort: OrtLike | None
    packages: tuple[tuple[str, str], ...]
    error: str | None


def first_line(exc: BaseException) -> str:
    """The exception's first line, at most ERROR_CHARS long; its type name if it has no text."""
    lines = str(exc).strip().splitlines()
    return (lines[0] if lines else type(exc).__name__)[:ERROR_CHARS]


def _dist_version(dist: str) -> str | None:
    try:
        return version(dist)
    except PackageNotFoundError:
        return None
    except Exception:  # broken metadata must not stop the doctor or Culler
        return None


def installed_packages(
    version_of: Callable[[str], str | None] = _dist_version,
) -> tuple[tuple[str, str], ...]:
    """The onnxruntime distributions installed, in PACKAGES order."""
    found: list[tuple[str, str]] = []
    for dist in PACKAGES:
        v = version_of(dist)
        if v:
            found.append((dist, v))
    return tuple(found)


def load_ort(
    importer: Callable[[str], object] = import_module,
    version_of: Callable[[str], str | None] = _dist_version,
) -> AddOn:
    """Import onnxruntime if it's there. Never raises: Windows DLL failures arrive as ImportError
    or OSError, and both become `error`. A plain missing module means "not installed"."""
    packages = installed_packages(version_of)
    try:
        module = importer("onnxruntime")
    except ModuleNotFoundError as exc:
        if exc.name in (None, "onnxruntime"):
            return AddOn(None, packages, None)
        return AddOn(None, packages, first_line(exc))
    except Exception as exc:
        return AddOn(None, packages, first_line(exc))
    missing = [name for name in _NEEDED if not hasattr(module, name)]
    if missing:
        # A leftover onnxruntime/ folder (say, after uninstalling one of two stacked packages)
        # imports as an empty namespace package.
        return AddOn(None, packages, f"onnxruntime is incomplete (no {', '.join(missing)})")
    return AddOn(cast(OrtLike, module), packages, None)


def candidates(ort: OrtLike) -> tuple[list[str], list[str]]:
    """(to try: available accelerators in Culler's order, then CPU; in the order but unavailable).
    CPU is always tried, as the reference. Providers outside Culler's order are ignored."""
    available = set(ort.get_available_providers())
    accelerators = [p for p in PROVIDER_ORDER if p != CPU]
    to_try = [p for p in accelerators if p in available] + [CPU]
    unavailable = [p for p in accelerators if p not in available]
    return to_try, unavailable


def coreml_cache_dir(home: Path) -> Path:
    return home / "ai" / "coreml-cache"


def provider_options(name: str, cache_dir: Path) -> dict[str, str]:
    """The provider's own options (Core ML only; the others take none)."""
    if name == COREML:
        return {
            "ModelFormat": "MLProgram",
            "MLComputeUnits": "ALL",
            "RequireStaticInputShapes": "1",
            "ModelCacheDirectory": str(cache_dir),
        }
    return {}


def session_for(
    ort: OrtLike, model: Path, provider: str, *, home: Path, fixed: Mapping[str, int]
) -> SessionLike:
    """A session on `provider` (with CPU behind it), errors-only logging and the model's free
    dimensions pinned. Raises ProviderFellBack if onnxruntime dropped the provider."""
    options = ort.SessionOptions()
    options.log_severity_level = 3
    providers: list[ProviderSpec]
    if provider == CPU:
        providers = [CPU]
    else:
        for name, value in fixed.items():
            options.add_free_dimension_override_by_name(name, value)
        if provider == DML:
            options.enable_mem_pattern = False
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        cache_dir = coreml_cache_dir(home)
        if provider == COREML:
            # Core ML may not make its cache folder itself; a read-only home still gets a session.
            with contextlib.suppress(OSError):
                cache_dir.mkdir(parents=True, exist_ok=True)
        providers = [(provider, provider_options(provider, cache_dir)), CPU]
    session = ort.InferenceSession(str(model), sess_options=options, providers=providers)
    running = session.get_providers()
    if not running or running[0] != provider:
        raise ProviderFellBack(f"{SHORT.get(provider, provider)} started on CPU instead")
    return session


def fixed_dims(session: SessionLike) -> dict[str, int]:
    """Names of the model's symbolic input dimensions, pinned to INPUT_SHAPE. Raises
    ModelUnusable if the input isn't rank 4 or a fixed dimension disagrees with INPUT_SHAPE."""
    inputs = session.get_inputs()
    if not inputs:
        raise ModelUnusable(f"the model has no input, Culler feeds {INPUT_SHAPE}")
    shape = list(inputs[0].shape)
    mismatch = f"the model expects input {shape}, Culler feeds {INPUT_SHAPE}"
    if len(shape) != len(INPUT_SHAPE):
        raise ModelUnusable(mismatch)
    dims: dict[str, int] = {}
    for dim, want in zip(shape, INPUT_SHAPE, strict=True):
        if isinstance(dim, str) and dim:
            if dims.get(dim, want) != want:
                raise ModelUnusable(mismatch)
            dims[dim] = want
        elif isinstance(dim, int) and not isinstance(dim, bool):
            if dim != want:
                raise ModelUnusable(mismatch)
        else:
            raise ModelUnusable(f"the model's input {shape} has a free dimension with no name")
    return dims
