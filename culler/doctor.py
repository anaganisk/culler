"""`culler doctor`: the add-ons, the model and the provider Culler would use, and why.

It never takes the instance lock, never opens the catalog and never creates the data folder,
so it works while Culler is open and before Culler ever ran. Only a probe (`--model`) writes,
under `home/ai/`. It makes no network call.
"""

from __future__ import annotations

import argparse
import io
import json
import platform
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from typing import Final, Literal

from culler import __version__
from culler.ai.probe import Outcome, Probe, model_sha256, probe
from culler.ai.runtime import (
    CPU,
    PACKAGES,
    PROVIDER_ORDER,
    SHORT,
    AddOn,
    ModelUnusable,
    first_line,
    load_ort,
)
from culler.paths import data_dir

_PAD: Final = 13
_MB: Final = 1_000_000


@dataclass(frozen=True)
class ModelInfo:
    state: Literal["not_downloaded", "ok", "unusable"]
    path: Path | None
    size: int | None
    sha256: str | None
    error: str | None


@dataclass(frozen=True)
class Report:
    culler: str
    python: str
    os: str
    arch: str
    data_folder: Path
    data_folder_exists: bool
    heic: str | None
    addon: AddOn
    model: ModelInfo
    available: tuple[str, ...]
    probe: Probe | None


def version_of(dist: str) -> str | None:
    """An installed distribution's version, or None. Broken metadata counts as missing."""
    try:
        return version(dist)
    except Exception:  # PackageNotFoundError, or metadata too broken to read
        return None


def _os_name() -> str:
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}".strip()
    if sys.platform == "win32":
        return f"Windows {platform.release()}".strip()
    if sys.platform.startswith("linux"):
        try:
            pretty = platform.freedesktop_os_release().get("PRETTY_NAME", "")
        except OSError:
            pretty = ""
        return pretty or f"Linux {platform.release()}".strip()
    return f"{platform.system()} {platform.release()}".strip()


def _exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _model_info(
    model: Path,
    addon: AddOn,
    home: Path,
    fresh: bool,
    on_try: Callable[[str], None],
) -> tuple[ModelInfo, Probe | None]:
    def unusable(error: str, size: int | None = None, sha: str | None = None) -> ModelInfo:
        return ModelInfo("unusable", model, size, sha, error)

    try:
        size = model.stat().st_size
        sha = model_sha256(model)
    except FileNotFoundError:
        return unusable("the file isn't there"), None
    except OSError as exc:
        return unusable(first_line(exc)), None
    if addon.ort is None:
        reason = "the AI add-on can't start" if addon.error else "the AI add-on isn't installed"
        return unusable(reason, size, sha), None
    try:
        result = probe(
            addon.ort, model, home=home, packages=addon.packages, fresh=fresh, on_try=on_try
        )
    except ModelUnusable as exc:
        return unusable(str(exc), size, sha), None
    except Exception as exc:  # anything else the runtime throws: report it, never a traceback
        return unusable(first_line(exc), size, sha), None
    return ModelInfo("ok", model, size, sha, None), result


def gather(
    *,
    model: Path | None = None,
    fresh: bool = False,
    home: Path | None = None,
    addon: AddOn | None = None,
    on_try: Callable[[str], None] = lambda _: None,
) -> Report:
    """Everything the doctor reports. Probes only when a model is given."""
    home = data_dir() if home is None else home
    addon = load_ort() if addon is None else addon
    available: tuple[str, ...] = ()
    if addon.ort is not None:
        have = set(addon.ort.get_available_providers())
        available = tuple(p for p in PROVIDER_ORDER if p in have)
    if model is None:
        info, result = ModelInfo("not_downloaded", None, None, None, None), None
    else:
        info, result = _model_info(model, addon, home, fresh, on_try)
    return Report(
        culler=__version__,
        python=platform.python_version(),
        os=_os_name(),
        arch=platform.machine(),
        data_folder=home,
        data_folder_exists=_exists(home),
        heic=version_of("pillow-heif"),
        addon=addon,
        model=info,
        available=available,
        probe=result,
    )


def _line(label: str, value: str) -> str:
    return f"{label:<{_PAD}}{value}"


def _speed(photos_per_s: float | None) -> str:
    return "speed unknown" if photos_per_s is None else f"{photos_per_s:.1f} photos/s"


def _addon_text(addon: AddOn) -> str:
    if addon.ort is not None:
        if addon.packages:
            dist, v = addon.packages[0]
            return f"{dist} {v} ({PACKAGES[dist]} package)"
        return f"onnxruntime {addon.ort.__version__}"
    if addon.error:
        return f"can't start: {addon.error}"
    return "not installed (the cpu, cuda, directml or openvino extra adds it)"


def _model_text(model: ModelInfo) -> str:
    if model.state == "not_downloaded" or model.path is None:
        return "not downloaded"
    name = model.path.name
    if model.state == "unusable":
        return f"can't use {name}: {model.error}"
    size = (model.size or 0) / _MB
    return f"{name}, {size:.1f} MB, sha256 {(model.sha256 or '')[:12]}…"


def _outcome_text(o: Outcome) -> str:
    short = SHORT.get(o.provider, o.provider)
    if o.provider == CPU:
        if o.state == "chosen":
            return _line(short, f"chosen: {o.reason} ({_speed(o.photos_per_s)})")
        return _line(short, f"fallback, {_speed(o.photos_per_s)}")
    if o.state == "chosen":
        match = "" if o.cpu_match is None else f", matches CPU {o.cpu_match:.4f}"
        return _line(short, f"chosen: {o.reason} ({_speed(o.photos_per_s)}{match})")
    return _line(short, f"failed: {o.reason}")


def _tested_text(result: Probe) -> str:
    try:
        when = datetime.fromisoformat(result.tested_at).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        when = result.tested_at
    if result.cached:
        when += ", saved result"
    if result.note:
        when += f"; {result.note}"
    return _line("Tested", f"{when} (--fresh tests again)")


def _probe_lines(result: Probe) -> list[str]:
    run = [o for o in result.outcomes if o.provider != CPU and o.state in ("chosen", "failed")]
    lines = [_outcome_text(o) for o in run]
    lines += [_outcome_text(o) for o in result.outcomes if o.provider == CPU]
    for state, label, why in (
        ("unavailable", "Skipped", "not in this onnxruntime"),
        ("not_tried", "Not tried", "an earlier one passed"),
    ):
        names = [SHORT.get(o.provider, o.provider) for o in result.outcomes if o.state == state]
        if names:
            lines.append(_line(label, f"{', '.join(names)}: {why}"))
    lines.append(_tested_text(result))
    return lines


def to_text(report: Report) -> str:
    heic = (
        f"pillow-heif {report.heic}" if report.heic else "not installed (iPhone photos wait for it)"
    )
    folder = str(report.data_folder) + ("" if report.data_folder_exists else " (not made yet)")
    lines = [
        f"Culler {report.culler} · Python {report.python} · {report.os} {report.arch}",
        _line("Data folder", folder),
        _line("HEIC add-on", heic),
        _line("AI add-on", _addon_text(report.addon)),
    ]
    if len(report.addon.packages) > 1:
        names = ", ".join(dist for dist, _ in report.addon.packages)
        lines.append(
            _line("Warning", f"{names} are both installed and overwrite each other. Keep one.")
        )
    lines.append(_line("Model", _model_text(report.model)))
    if report.probe is not None:
        lines += _probe_lines(report.probe)
    elif report.addon.ort is not None and report.model.state == "not_downloaded":
        shorts = ", ".join(SHORT[p] for p in report.available)
        lines.append(_line("Providers", f"{shorts}; tested once there is a model"))
    return "\n".join(lines)


def to_json(report: Report) -> dict[str, object]:
    result = report.probe
    model = report.model
    return {
        "culler": report.culler,
        "python": report.python,
        "os": report.os,
        "arch": report.arch,
        "data_folder": str(report.data_folder),
        "data_folder_exists": report.data_folder_exists,
        "heic": report.heic,
        "ai": {
            "installed": report.addon.ort is not None,
            "packages": [[dist, v] for dist, v in report.addon.packages],
            "error": report.addon.error,
        },
        "model": {
            "state": model.state,
            "path": None if model.path is None else str(model.path),
            "size": model.size,
            "sha256": model.sha256,
            "error": model.error,
        },
        "providers": {
            "available": list(report.available),
            "chosen": None if result is None else result.chosen,
            "tested_at": None if result is None else result.tested_at,
            "cached": None if result is None else result.cached,
            "note": None if result is None else result.note,
            "outcomes": [
                {
                    "provider": o.provider,
                    "short": SHORT.get(o.provider, o.provider),
                    "state": o.state,
                    "reason": o.reason,
                    "photos_per_s": o.photos_per_s,
                    "cpu_match": o.cpu_match,
                }
                for o in (() if result is None else result.outcomes)
            ],
        },
    }


def exit_code(report: Report) -> int:
    """0 when the report is done (no add-on and no model included); 1 when a model was given
    and can't be used, or the add-on failed while a model was given."""
    return 1 if report.model.state == "unusable" else 0


def _say_testing(short: str) -> None:
    print(f"Testing {short} (the first time can take a minute)…", file=sys.stderr, flush=True)


def _utf8_output() -> None:
    """Windows gives redirected output the locale code page, which can't spell every path."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")


def run(argv_ns: argparse.Namespace) -> int:
    _utf8_output()
    model: Path | None = argv_ns.model
    report = gather(model=model, fresh=bool(argv_ns.fresh), on_try=_say_testing)
    if argv_ns.json:
        print(json.dumps(to_json(report), indent=2, ensure_ascii=False))
    else:
        print(to_text(report))
    return exit_code(report)
