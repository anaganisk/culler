"""A stand-in for onnxruntime in tests, and the tiny model the real one can open."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
import numpy.typing as npt

from culler.ai.runtime import CPU, ProviderSpec, SessionOptionsLike

TINY_MODEL: Path = Path(__file__).parent / "data" / "tiny_embedder.onnx"

Behaviour = Literal[
    "ok", "fails_to_start", "drops_to_cpu", "run_fails", "garbage", "nan", "wrong_shape",
    "slightly_off", "strings",
]  # fmt: skip

# The tiny model's maths: 56x56 average pool -> 48 means -> fixed rng(7) projection to 384.
_WEIGHTS: npt.NDArray[np.float32] = (
    np.random.default_rng(7).standard_normal((48, 384)) / np.sqrt(48)
).astype(np.float32)


def tiny_features(x: npt.NDArray[np.float32]) -> npt.NDArray[np.float32]:
    """What tests/data/tiny_embedder.onnx outputs for a (n, 3, 224, 224) batch."""
    n = x.shape[0]
    pooled: npt.NDArray[np.float32] = x.reshape(n, 3, 4, 56, 4, 56).mean(
        axis=(3, 5), dtype=np.float32
    )
    out: npt.NDArray[np.float32] = (pooled.reshape(n, 48) @ _WEIGHTS).astype(np.float32)
    return out


class _Modes:
    ORT_SEQUENTIAL: object = "ORT_SEQUENTIAL"
    ORT_PARALLEL: object = "ORT_PARALLEL"


class FakeOptions:
    """SessionOptions with onnxruntime's defaults; remembers free-dimension overrides."""

    def __init__(self) -> None:
        self.log_severity_level: int = 2
        self.enable_mem_pattern: bool = True
        self._execution_mode: object = _Modes.ORT_SEQUENTIAL
        self.execution_mode_set = False
        self.free_dims: dict[str, int] = {}

    @property
    def execution_mode(self) -> object:
        return self._execution_mode

    @execution_mode.setter
    def execution_mode(self, value: object) -> None:
        self._execution_mode = value
        self.execution_mode_set = True

    def add_free_dimension_override_by_name(self, name: str, value: int, /) -> None:
        self.free_dims[name] = value

    def snapshot(self) -> dict[str, object]:
        return {
            "log_severity_level": self.log_severity_level,
            "enable_mem_pattern": self.enable_mem_pattern,
            "execution_mode": self._execution_mode,
            "execution_mode_set": self.execution_mode_set,
            "free_dims": dict(self.free_dims),
        }


@dataclass(frozen=True)
class FakeNodeArg:
    name: str
    shape: list[int | str | None]


class FakeSession:
    def __init__(
        self,
        running: list[str],
        behaviour: Behaviour,
        input_shape: list[int | str | None],
        no_inputs: bool = False,
    ) -> None:
        self._running = running
        self._behaviour = behaviour
        self._input = FakeNodeArg("pixel_values", input_shape)
        self._no_inputs = no_inputs

    def get_providers(self) -> list[str]:
        return list(self._running)

    def get_inputs(self) -> Sequence[FakeNodeArg]:
        return [] if self._no_inputs else [self._input]

    def run(
        self, output_names: None, input_feed: Mapping[str, npt.NDArray[np.float32]], /
    ) -> list[npt.NDArray[Any]]:
        if self._behaviour == "run_fails":
            raise RuntimeError("fake run failed\nsecond line")
        out = tiny_features(input_feed[self._input.name])
        rng = np.random.default_rng(11)
        if self._behaviour == "strings":
            return [np.full(out.shape, "x")]  # the right shape, but not numbers
        if self._behaviour == "garbage":
            out = rng.standard_normal(out.shape).astype(np.float32)
        elif self._behaviour == "nan":
            out = out.copy()
            out[3, 0] = np.nan
        elif self._behaviour == "wrong_shape":
            out = out[:, :192].copy()
        elif self._behaviour == "slightly_off":
            # Noise orthogonal to each row, sized so the cosine is 0.95.
            noise = rng.standard_normal(out.shape).astype(np.float32)
            unit = out / np.linalg.norm(out, axis=1, keepdims=True)
            noise -= (noise * unit).sum(axis=1, keepdims=True) * unit
            noise /= np.linalg.norm(noise, axis=1, keepdims=True)
            scale = np.tan(np.arccos(0.95)) * np.linalg.norm(out, axis=1, keepdims=True)
            out = (out + noise * scale).astype(np.float32)
        return [out]


class FakeOrt:
    """Enough of onnxruntime for Culler's facade. `behaviour` maps a provider to how its sessions
    act; `calls` holds (providers, options snapshot) per session, `paths` the model path given."""

    ExecutionMode = _Modes()

    def __init__(
        self,
        available: list[str],
        behaviour: Mapping[str, Behaviour] | None = None,
        version: str = "1.32.0",
        input_shape: Sequence[int | str | None] | None = None,
        no_inputs: bool = False,
    ) -> None:
        self.__version__ = version
        self.available = list(available)
        self.behaviour: dict[str, Behaviour] = dict(behaviour or {})
        self.input_shape: list[int | str | None] = list(input_shape or [16, 3, 224, 224])
        self.no_inputs = no_inputs
        self.calls: list[tuple[list[ProviderSpec], dict[str, object]]] = []
        self.paths: list[str] = []

    def get_available_providers(self) -> list[str]:
        return list(self.available)

    def SessionOptions(self) -> FakeOptions:
        return FakeOptions()

    def InferenceSession(
        self,
        path: str,
        sess_options: SessionOptionsLike | None = None,
        providers: Sequence[ProviderSpec] | None = None,
    ) -> FakeSession:
        if not isinstance(path, str):
            raise TypeError("the fake, like Culler, wants the model path as str")
        asked = list(providers or [CPU])
        snapshot = sess_options.snapshot() if isinstance(sess_options, FakeOptions) else {}
        self.calls.append((asked, snapshot))
        self.paths.append(path)
        first = asked[0] if isinstance(asked[0], str) else asked[0][0]
        behaviour = self.behaviour.get(first, "ok")
        if behaviour == "fails_to_start":
            raise RuntimeError(f"fake {first} could not start\nsecond line")
        if behaviour == "drops_to_cpu" or (first != CPU and first not in self.available):
            return FakeSession(
                [CPU], self.behaviour.get(CPU, "ok"), self.input_shape, self.no_inputs
            )
        running = [first] if first == CPU else [first, CPU]
        return FakeSession(running, behaviour, self.input_shape, self.no_inputs)
