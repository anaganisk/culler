"""User-facing text says "Holding area" (DESIGN.md §9), never "holding area" in lower case.

Only string literals are checked: comments and docstrings may say what they like.
"""

import ast
import re
from pathlib import Path

CULLER = Path(__file__).resolve().parent.parent / "culler"
LOWER = re.compile(r"\bholding area\b")
# A quoted JS string: '...', "..." or `...` (no escapes across lines).
JS_STRING = re.compile(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|`(?:[^`\\]|\\.)*`")
JS_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.DOTALL)


def _docstrings(tree: ast.Module) -> set[int]:
    """The ids of every docstring node in the module."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _python_strings(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    skip = _docstrings(tree)
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip
    ]


def _js_strings(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    found: list[str] = []
    # Strings first, so `//` inside a string isn't taken for a comment; then drop comments.
    pattern = re.compile(f"{JS_STRING.pattern}|{JS_COMMENT.pattern}", re.DOTALL)
    for m in pattern.finditer(text):
        if m.group(0)[0] in "'\"`":
            found.append(m.group(0))
    return found


def test_no_lower_case_holding_area_in_user_facing_strings() -> None:
    bad: list[str] = []
    for path in sorted(CULLER.rglob("*.py")):
        bad += [
            f"{path.relative_to(CULLER)}: {s!r}" for s in _python_strings(path) if LOWER.search(s)
        ]
    for path in sorted(CULLER.rglob("*.js")):
        bad += [f"{path.relative_to(CULLER)}: {s}" for s in _js_strings(path) if LOWER.search(s)]
    assert bad == []


def test_the_scan_sees_strings_and_skips_comments(tmp_path: Path) -> None:
    py = tmp_path / "m.py"
    py.write_text('"""the holding area"""\n# the holding area\nX = "in the holding area"\n')
    assert _python_strings(py) == ["in the holding area"]
    js = tmp_path / "m.js"
    js.write_text('// the holding area\n/* "the holding area" */\nconst x = "the holding area";\n')
    assert _js_strings(js) == ['"the holding area"']
