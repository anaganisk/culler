from __future__ import annotations

import ast
import importlib
from pathlib import Path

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
    """docs/CONTRIBUTING.md §3: the engine never imports web code; only culler/server may."""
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
