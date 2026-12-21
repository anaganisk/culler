"""The provider probe: warm up each available provider, check it against CPU, cache the answer.

CPU runs first as the reference. Each accelerated provider, in Culler's order, gets one untimed
run (it compiles), one timed run and a CPU match; the first to pass is chosen and the rest are
not tried. The result is cached in `home/ai/probe.json`, keyed by everything that could change it.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal, get_args

import numpy as np
import numpy.typing as npt

from culler.ai.jsonfile import write_atomic
from culler.ai.runtime import (
    BATCH,
    CPU,
    INPUT_SHAPE,
    PROVIDER_ORDER,
    SHORT,
    ModelUnusable,
    OrtLike,
    ProviderFellBack,
    SessionLike,
    candidates,
    first_line,
    fixed_dims,
    session_for,
)

PROBE_VERSION: Final = 1
MATCH_AT_LEAST: Final = 0.99
_CHUNK: Final = 1 << 20
_MEAN: Final = (0.485, 0.456, 0.406)
_STD: Final = (0.229, 0.224, 0.225)

State = Literal["chosen", "passed", "failed", "unavailable", "not_tried"]
_STATES: Final[frozenset[str]] = frozenset(get_args(State))


@dataclass(frozen=True)
class Outcome:
    provider: str
    state: State
    reason: str
    photos_per_s: float | None
    cpu_match: float | None


@dataclass(frozen=True)
class Probe:
    chosen: str
    outcomes: tuple[Outcome, ...]
    tested_at: str
    cached: bool
    note: str | None


class WrongOutput(Exception):
    """A provider's output can't be compared with CPU's; the message is the reason."""


def probe_path(home: Path) -> Path:
    return home / "ai" / "probe.json"


def model_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def warm_up_batch() -> npt.NDArray[np.float32]:
    """A fixed batch of INPUT_SHAPE noise, normalised like ImageNet photos."""
    x = np.random.default_rng(0).random(INPUT_SHAPE, dtype=np.float32)
    mean = np.array(_MEAN, dtype=np.float32).reshape(1, 3, 1, 1)
    std = np.array(_STD, dtype=np.float32).reshape(1, 3, 1, 1)
    out: npt.NDArray[np.float32] = ((x - mean) / std).astype(np.float32)
    return out


def cpu_match(ref: npt.NDArray[np.float32], out: npt.NDArray[np.float32]) -> float:
    """The lowest cosine between matching rows (each batch item's output flattened).
    Raises WrongOutput if the shapes differ or the output isn't finite."""
    if out.shape != ref.shape:
        raise WrongOutput(f"output has the wrong shape {tuple(out.shape)}")
    if not np.isfinite(out).all():
        raise WrongOutput("output is not finite")
    n = ref.shape[0]
    a = ref.reshape(n, -1).astype(np.float64)
    b = out.reshape(n, -1).astype(np.float64)
    na = np.linalg.norm(a, axis=1)
    nb = np.linalg.norm(b, axis=1)
    both_zero = (na == 0) & (nb == 0)
    denom = np.where(na * nb > 0, na * nb, 1.0)
    cos = np.where(both_zero, 1.0, (a * b).sum(axis=1) / denom)
    return float(cos.min())


def _speed(seconds: float) -> float | None:
    return round(BATCH / seconds, 1) if seconds > 0 else None


def _timed_runs(
    session: SessionLike, batch: npt.NDArray[np.float32], clock: Callable[[], float]
) -> tuple[npt.NDArray[Any], float]:
    """Run once (compiles), then once more under the clock. Returns output [0] and seconds."""
    feed = {session.get_inputs()[0].name: batch}
    session.run(None, feed)
    start = clock()
    out = session.run(None, feed)[0]
    seconds = clock() - start
    return np.asarray(out), seconds


def _key(
    ort: OrtLike,
    model: Path,
    packages: tuple[tuple[str, str], ...],
    avoid: Mapping[str, str],
) -> dict[str, Any]:
    try:
        sha = model_sha256(model)
    except OSError as exc:
        raise ModelUnusable(f"can't read the model: {first_line(exc)}") from exc
    key: dict[str, Any] = {
        "probe_version": PROBE_VERSION,
        "onnxruntime": str(ort.__version__),
        "packages": [[dist, v] for dist, v in packages],
        "model_sha256": sha,
        "available": sorted(ort.get_available_providers()),
    }
    if avoid:  # only then, so caches written before device.json stay valid
        key["avoid"] = sorted(avoid)
    return key


def _outcome_from(raw: object) -> Outcome | None:
    if not isinstance(raw, dict) or set(raw) != {
        "provider", "state", "reason", "photos_per_s", "cpu_match"
    }:  # fmt: skip
        return None
    provider, state, reason = raw["provider"], raw["state"], raw["reason"]
    numbers = (raw["photos_per_s"], raw["cpu_match"])
    if not (isinstance(provider, str) and isinstance(reason, str) and state in _STATES):
        return None
    if not all(
        n is None or (isinstance(n, int | float) and not isinstance(n, bool)) for n in numbers
    ):
        return None
    speed, match = (None if n is None else float(n) for n in numbers)
    return Outcome(provider, state, reason, speed, match)


def _read_cache(path: Path, key: dict[str, Any]) -> Probe | None:
    """The cached probe if the file is whole, well-shaped and its key matches; else None."""
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("key") != key:
        return None
    chosen, tested_at, raw = data.get("chosen"), data.get("tested_at"), data.get("outcomes")
    if not (isinstance(chosen, str) and isinstance(tested_at, str) and isinstance(raw, list)):
        return None
    outcomes = [_outcome_from(o) for o in raw]
    if not outcomes or any(o is None for o in outcomes):
        return None
    return Probe(chosen, tuple(o for o in outcomes if o), tested_at, cached=True, note=None)


def _write_cache(path: Path, key: dict[str, Any], result: Probe) -> str | None:
    """Write atomically (temp file in the same folder, then replace). Returns a note on failure."""
    data = {
        "key": key,
        "chosen": result.chosen,
        "outcomes": [asdict(o) for o in result.outcomes],
        "tested_at": result.tested_at,
    }
    return write_atomic(path, data, prefix=".probe-")


def _reference(
    ort: OrtLike,
    model: Path,
    home: Path,
    batch: npt.NDArray[np.float32],
    clock: Callable[[], float],
) -> tuple[dict[str, int], npt.NDArray[Any], float]:
    """Open the model on CPU and run the reference. Raises ModelUnusable."""
    try:
        cpu = session_for(ort, model, CPU, home=home, fixed={})
    except Exception as exc:
        raise ModelUnusable(f"can't open the model: {first_line(exc)}") from exc
    fixed = fixed_dims(cpu)
    try:
        ref, seconds = _timed_runs(cpu, batch, clock)
    except Exception as exc:
        raise ModelUnusable(f"the model failed on CPU: {first_line(exc)}") from exc
    if ref.ndim == 0 or ref.shape[0] != BATCH:
        raise ModelUnusable(f"the model's output {tuple(ref.shape)} isn't one row per photo")
    if not np.isfinite(ref).all():
        raise ModelUnusable("the model's output on CPU is not finite")
    return fixed, ref, seconds


def _try(
    ort: OrtLike,
    model: Path,
    provider: str,
    *,
    home: Path,
    fixed: dict[str, int],
    batch: npt.NDArray[np.float32],
    ref: npt.NDArray[Any],
    clock: Callable[[], float],
) -> Outcome:
    """One accelerated provider: start, compile run, timed run, CPU match. Never raises."""

    def failed(reason: str, speed: float | None = None, match: float | None = None) -> Outcome:
        return Outcome(provider, "failed", reason, speed, match)

    try:
        session = session_for(ort, model, provider, home=home, fixed=fixed)
    except ProviderFellBack:
        return failed("started on CPU instead")
    except Exception as exc:
        return failed(f"could not start: {first_line(exc)}")
    try:
        out, seconds = _timed_runs(session, batch, clock)
    except Exception as exc:
        return failed(f"warm-up failed: {first_line(exc)}")
    try:
        match = cpu_match(ref, out)
    except WrongOutput as exc:
        return failed(str(exc))
    except Exception:  # output numpy can't check (not numbers, an odd dtype): R6's reason
        return failed("output is not finite")
    speed = _speed(seconds)
    if match < MATCH_AT_LEAST:
        return failed(f"doesn't match CPU ({match:.4f})", speed, match)
    return Outcome(provider, "chosen", "first in Culler's order to pass warm-up", speed, match)


def probe(
    ort: OrtLike,
    model: Path,
    *,
    home: Path,
    packages: tuple[tuple[str, str], ...],
    fresh: bool = False,
    on_try: Callable[[str], None] = lambda _: None,
    clock: Callable[[], float] = time.perf_counter,
    avoid: Mapping[str, str] | None = None,
) -> Probe:
    """Pick the provider for `model`, or reuse the cached pick. Raises ModelUnusable if the model
    can't be read, opened or run on CPU. `on_try(short name)` is called before each real run.
    `avoid` maps full provider names Culler stopped using to the reason; they aren't run."""
    avoid = avoid or {}
    key = _key(ort, model, packages, avoid)
    path = probe_path(home)
    if not fresh and (cached := _read_cache(path, key)) is not None:
        return cached

    batch = warm_up_batch()
    on_try(SHORT[CPU])
    fixed, ref, cpu_seconds = _reference(ort, model, home, batch, clock)

    to_try, unavailable = candidates(ort)
    found: dict[str, Outcome] = {
        p: Outcome(p, "unavailable", "not in this onnxruntime", None, None) for p in unavailable
    }
    chosen: str | None = None
    for provider in to_try:
        if provider == CPU:
            continue
        if chosen is not None:
            found[provider] = Outcome(provider, "not_tried", "an earlier one passed", None, None)
            continue
        if provider in avoid:
            found[provider] = Outcome(
                provider, "failed", f"not used: {avoid[provider]}", None, None
            )
            continue
        on_try(SHORT[provider])
        outcome = _try(
            ort, model, provider, home=home, fixed=fixed, batch=batch, ref=ref, clock=clock
        )
        found[provider] = outcome
        if outcome.state == "chosen":
            chosen = provider
    cpu_speed = _speed(cpu_seconds)
    if chosen is None:
        chosen = CPU
        found[CPU] = Outcome(CPU, "chosen", "no faster provider passed", cpu_speed, None)
    else:
        found[CPU] = Outcome(CPU, "passed", "fallback", cpu_speed, None)

    result = Probe(
        chosen=chosen,
        outcomes=tuple(found[p] for p in PROVIDER_ORDER),
        tested_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        cached=False,
        note=None,
    )
    note = _write_cache(path, key, result)
    return result if note is None else replace(result, note=note)


def open_chosen(
    ort: OrtLike,
    model: Path,
    chosen: str,
    *,
    home: Path,
    on_try: Callable[[str], None] = lambda _: None,
) -> tuple[SessionLike, str, str | None]:
    """A session on the probe's `chosen` provider, with the model's free dimensions pinned, the
    provider actually running and why it isn't `chosen` (None when it is). A CPU session is
    opened first to read those dimensions; it is the answer when `chosen` is CPU or the chosen
    provider won't start. `on_try(full name)` is called right before each session opens, so a
    native crash there is blamed on the provider it was opening. Raises ModelUnusable if the
    model can't be opened on CPU or its input isn't what Culler feeds."""
    on_try(CPU)
    try:
        cpu = session_for(ort, model, CPU, home=home, fixed={})
    except Exception as exc:
        raise ModelUnusable(f"can't open the model: {first_line(exc)}") from exc
    fixed = fixed_dims(cpu)
    if chosen == CPU:
        return cpu, CPU, None
    on_try(chosen)
    try:
        return session_for(ort, model, chosen, home=home, fixed=fixed), chosen, None
    except Exception as exc:
        return cpu, CPU, f"{SHORT.get(chosen, chosen)} wouldn't start: {first_line(exc)}"
