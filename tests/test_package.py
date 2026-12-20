from __future__ import annotations

import ast
import importlib
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

import culler
from culler.cli import main

SUBPACKAGES = (
    "catalog",
    "scan",
    "analyze",
    "ai",
    "group",
    "safety",
    "sidecar",
    "sources",
    "server",
)
WEB_MODULES = {"fastapi", "starlette", "uvicorn", "jinja2"}


@pytest.mark.parametrize("name", SUBPACKAGES)
def test_subpackage_imports(name: str) -> None:
    importlib.import_module(f"culler.{name}")


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"culler {culler.__version__}"


def test_cli_no_args(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[int | None, bool]] = []

    def fake_serve(port: int | None, *, open_browser: bool) -> int:
        calls.append((port, open_browser))
        return 0

    monkeypatch.setattr("culler.server.run.serve", fake_serve)
    assert main([]) == 0
    assert calls == [(None, True)]


def test_engine_has_no_web_imports() -> None:
    """docs/CONTRIBUTING.md §2: the engine never imports web code; only culler/server may."""
    pkg = Path(culler.__file__).parent
    offenders: list[str] = []
    for py in pkg.rglob("*.py"):
        if "server" in py.relative_to(pkg).parts:
            continue
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            offenders += [f"{py.name}: {n}" for n in names if n.split(".")[0] in WEB_MODULES]
    assert offenders == []


def _pyproject() -> dict[str, Any]:
    root = Path(__file__).resolve().parent.parent
    data: dict[str, Any] = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    return data


def _req_name(requirement: str) -> str:
    return re.split(r"[ ;<>=!~\[]", requirement.strip(), maxsplit=1)[0]


def test_ai_extras_exist() -> None:
    extras = _pyproject()["project"]["optional-dependencies"]
    expected = {
        "cpu": "onnxruntime",
        "cuda": "onnxruntime-gpu",
        "directml": "onnxruntime-directml",
        "openvino": "onnxruntime-openvino",
    }
    assert set(expected) <= set(extras)
    for extra, name in expected.items():
        assert len(extras[extra]) == 1
        assert _req_name(extras[extra][0]) == name


def test_ai_extras_conflict() -> None:
    conflicts = [
        {frozenset(item.items()) for item in group}
        for group in _pyproject()["tool"]["uv"]["conflicts"]
    ]
    four = {frozenset({("extra", e)}) for e in ("cpu", "cuda", "directml", "openvino")}
    assert four in conflicts
    for extra in ("cuda", "directml", "openvino"):
        assert {frozenset({("group", "dev")}), frozenset({("extra", extra)})} in conflicts


def test_dev_runtime_is_skipped_where_it_has_no_wheel() -> None:
    """onnxruntime 1.32 has no wheel for Python 3.15, Intel Macs or macOS before 14."""
    dev = _pyproject()["dependency-groups"]["dev"]
    runtime = [d for d in dev if _req_name(d).startswith("onnxruntime")]
    assert len(runtime) == 1 and _req_name(runtime[0]) == "onnxruntime"
    marker = runtime[0].split(";", 1)[1]
    assert "python_version < '3.15'" in marker
    assert "sys_platform != 'darwin'" in marker
    assert "platform_machine == 'arm64'" in marker
    assert "platform_release >= '23'" in marker


def test_onnxruntime_is_not_a_base_dependency() -> None:
    deps = _pyproject()["project"]["dependencies"]
    assert not [d for d in deps if _req_name(d).startswith("onnxruntime")]


def test_importing_culler_ai_does_not_import_onnxruntime() -> None:
    code = (
        "import culler.ai, culler.cli, culler.doctor, culler.ai.probe, culler.server.app\n"
        "import sys\n"
        "print('onnxruntime' in sys.modules)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert out.strip() == "False"


def test_cli_port_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[int | None, bool]] = []

    def fake_serve(port: int | None, *, open_browser: bool) -> int:
        calls.append((port, open_browser))
        return 0

    monkeypatch.setattr("culler.server.run.serve", fake_serve)
    assert main(["--port", "5000", "--no-browser"]) == 0
    assert calls == [(5000, False)]


def test_cli_help_shows_doctor_and_its_model_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "doctor" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["doctor", "--help"])
    out = capsys.readouterr().out
    assert "--model PATH" in out
    assert "--fresh" in out
    assert "--json" in out


def test_server_starts_without_onnxruntime() -> None:
    code = (
        "import sys\n"
        "sys.modules['onnxruntime'] = None\n"
        "import culler.cli\n"
        "culler.cli.build_parser()\n"
        "import culler.server.run, culler.server.app, culler.doctor\n"
        "print('ok')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert out.strip() == "ok"


NETWORK_MODULES = (
    "urllib.request",
    "urllib3",
    "http.client",
    "requests",
    "httpx",
    "ssl",
    "socket",
)
NETWORK_ALLOWED = {
    "ai/download.py": set(NETWORK_MODULES),
    "server/run.py": {"socket"},
}


def network_imports(root: Path, allowed: dict[str, set[str]] | None = None) -> list[str]:
    """Every `file: module` under `root` that imports a networking module it may not."""
    allowed = NETWORK_ALLOWED if allowed is None else allowed
    found: list[str] = []
    for py in sorted(root.rglob("*.py")):
        rel = py.relative_to(root).as_posix()
        names: list[str] = []
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names.append(node.module)
                names += [f"{node.module}.{a.name}" for a in node.names]
        for name in sorted(set(names)):
            for bad in NETWORK_MODULES:
                if (name == bad or name.startswith(bad + ".")) and bad not in allowed.get(
                    rel, set()
                ):
                    found.append(f"{rel}: {bad}")
    return sorted(set(found))


def test_only_download_reaches_the_network() -> None:
    """M12: no other module imports a networking library."""
    assert network_imports(Path(culler.__file__).parent) == []


def test_network_import_check_names_an_offender(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    (pkg / "sub").mkdir(parents=True)
    (pkg / "sub" / "bad.py").write_text("import urllib.request\n", encoding="utf-8")
    (pkg / "sub" / "bad2.py").write_text("from http import client\n", encoding="utf-8")
    (pkg / "fine.py").write_text("import urllib.parse\n", encoding="utf-8")
    assert network_imports(pkg, {}) == ["sub/bad.py: urllib.request", "sub/bad2.py: http.client"]
