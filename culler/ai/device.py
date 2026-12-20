"""What this computer's lookalike model last ran on: `home/ai/device.json`, beside `probe.json`.

It remembers the provider the last update used, the accelerators to avoid (one that stopped
Culler's lookalike process or wouldn't start) and the last run's problem. It belongs to the
computer, not to a catalog, so the doctor reads it without opening the catalog
(docs/CONTRIBUTING.md §2). The key is the model file's name and the installed onnxruntime
packages: a new model or onnxruntime reads as empty, so every provider is tried again. Reading
never creates a folder; a damaged, wrongly shaped or other-key file reads as empty; a failed write
is returned as a note and never raises.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import ClassVar, Final, Literal, get_args

from culler.ai.jsonfile import write_atomic
from culler.ai.runtime import installed_packages

CRASHED: Final = "it stopped Culler's lookalike process"
VERSION: Final = 1

Problem = Literal["model_unusable", "stopped_unexpectedly", "failed"]
_PROBLEMS: Final = frozenset(get_args(Problem))


@dataclass(frozen=True)
class Avoided:
    at: str
    why: str


@dataclass(frozen=True)
class Device:
    used: str | None
    ran_at: str | None
    avoid: Mapping[str, Avoided]
    problem: Problem | None
    problem_at: str | None
    EMPTY: ClassVar[Device]


Device.EMPTY = Device(None, None, MappingProxyType({}), None, None)


def _now() -> datetime:
    return datetime.now().astimezone()


def _stamp(now: Callable[[], datetime]) -> str:
    return now().isoformat(timespec="seconds")


def device_path(home: Path) -> Path:
    return home / "ai" / "device.json"


def key_for(model: Path, packages: tuple[tuple[str, str], ...] | None = None) -> dict[str, object]:
    """`packages` is what `installed_packages()` says; a caller that asks often passes its own."""
    found = installed_packages() if packages is None else packages
    return {
        "version": VERSION,
        "model": model.name,
        "packages": [[dist, v] for dist, v in found],
    }


def _opt_str(raw: object) -> str | Literal[False] | None:
    if raw is None or isinstance(raw, str):
        return raw
    return False


def _parse(data: object, key: dict[str, object]) -> Device | None:
    if not isinstance(data, dict) or data.get("key") != key:
        return None
    used, ran_at = _opt_str(data.get("used")), _opt_str(data.get("ran_at"))
    problem, problem_at = data.get("problem"), _opt_str(data.get("problem_at"))
    raw_avoid = data.get("avoid")
    if used is False or ran_at is False or problem_at is False or not isinstance(raw_avoid, dict):
        return None
    if problem is not None and problem not in _PROBLEMS:
        return None
    avoid: dict[str, Avoided] = {}
    for name, entry in raw_avoid.items():
        if not (
            isinstance(name, str)
            and isinstance(entry, dict)
            and isinstance(entry.get("at"), str)
            and isinstance(entry.get("why"), str)
        ):
            return None
        avoid[name] = Avoided(entry["at"], entry["why"])
    return Device(used, ran_at, MappingProxyType(avoid), problem, problem_at)


def load(home: Path, model: Path, packages: tuple[tuple[str, str], ...] | None = None) -> Device:
    """The saved memory, or EMPTY if there is none, it is damaged or its key differs."""
    try:
        data = json.loads(device_path(home).read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return Device.EMPTY
    return _parse(data, key_for(model, packages)) or Device.EMPTY


def avoid_reasons(d: Device) -> dict[str, str]:
    """What the probe is told to skip: full provider name -> why, with the day it was noted."""
    return {p: f"{a.why} ({a.at[:10]})" for p, a in d.avoid.items()}


def _save(home: Path, model: Path, d: Device) -> str | None:
    data = {
        "key": key_for(model),
        "used": d.used,
        "ran_at": d.ran_at,
        "avoid": {n: {"at": a.at, "why": a.why} for n, a in d.avoid.items()},
        "problem": d.problem,
        "problem_at": d.problem_at,
    }
    return write_atomic(device_path(home), data, prefix=".device-")


def record_run(
    home: Path,
    model: Path,
    *,
    used: str | None,
    problem: Problem | None,
    now: Callable[[], datetime] = _now,
) -> str | None:
    """Remember what the last run used and how it ended. Returns a note if it couldn't save."""
    stamp = _stamp(now)
    d = replace(
        load(home, model),
        used=used,
        ran_at=stamp,
        problem=problem,
        problem_at=stamp if problem else None,
    )
    return _save(home, model, d)


def avoid(
    home: Path,
    model: Path,
    provider: str,
    why: str,
    *,
    now: Callable[[], datetime] = _now,
) -> str | None:
    """Remember that `provider` should not be used. Returns a note if it couldn't save."""
    d = load(home, model)
    entries = {**d.avoid, provider: Avoided(_stamp(now), why)}
    return _save(home, model, replace(d, avoid=MappingProxyType(entries)))


def forget_avoided(home: Path, model: Path) -> str | None:
    """Clear the avoided providers (the doctor's `--fresh`); creates nothing if there is no file."""
    if not device_path(home).exists():
        return None
    return _save(home, model, replace(load(home, model), avoid=MappingProxyType({})))
