"""The page and the web files: what is served, how, and what they may never contain."""

from __future__ import annotations

import os
import re
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Final, get_args

import pytest

import culler
from culler.catalog.db import Catalog
from culler.catalog.preferences import Theme
from culler.server.app import create_app
from culler.server.page import WebFiles, render_page
from tests.server_client import TOKEN, client, make_ctx
from tests.test_server_guard import _assert_error, _assert_safe_headers, asyncio_call

REPO: Final = Path(__file__).parent.parent
WEB: Final = Path(culler.__file__).parent / "web"
TYPES: Final = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}
NOSCRIPT: Final = "<noscript>Culler needs JavaScript. Nothing leaves your computer.</noscript>"


def _names() -> list[str]:
    """Every file under culler/web, as it would be asked for."""
    return sorted(p.relative_to(WEB).as_posix() for p in WEB.rglob("*") if p.is_file())


SERVED: Final = [name for name in _names() if Path(name).suffix in TYPES]
TEXTS: Final = [name for name in _names() if Path(name).suffix in {".html", ".css", ".js", ".svg"}]


# --- Files ---------------------------------------------------------------------------


def test_the_files_the_page_needs_are_there() -> None:
    assert {"app.css", "tokens.css", "js/main.js", "fonts/NunitoSans.woff2"} <= set(SERVED)


@pytest.mark.parametrize("name", SERVED)
def test_files_are_served(catalog: Catalog, name: str) -> None:
    response = client(make_ctx(catalog)).get(f"/app/{name}")
    assert response.status_code == 200
    assert response.content == (WEB / name).read_bytes()
    assert response.headers["content-type"] == TYPES[Path(name).suffix]
    assert response.headers["cache-control"] == "no-cache"
    _assert_safe_headers(response)


NOT_SERVED = [
    "",
    "index.html",
    "fonts",
    "fonts/",
    "fonts/OFL.txt",
    ".gitkeep",
    "nothing.js",
    "TOKENS.CSS",
    "tokens.css/",
    "./tokens.css",
    "/tokens.css",
    "js/../tokens.css",
    "js\\main.js",
    "../server/app.py",
    "../web/tokens.css",
    "..\\web\\tokens.css",
    "tokens.css\0",
    "/etc/passwd",
    "C:\\Windows\\win.ini",
    str(WEB / "tokens.css"),
    (WEB / "tokens.css").as_uri(),
]


@pytest.mark.parametrize("name", NOT_SERVED)
def test_anything_else_is_not_found(catalog: Catalog, name: str) -> None:
    """Straight to the app, because a client may tidy the path before sending it."""
    app = create_app(make_ctx(catalog))
    _assert_error(asyncio_call(app, path=f"/app/{name}"), 404, "not_found")
    assert WebFiles(WEB).find(name) is None


@pytest.mark.parametrize(
    "name",
    [
        "%2e%2e/server/app.py",
        "%2E%2E%2Fweb%2Ftokens.css",
        "js/%2e%2e/tokens.css",
        "..%5cweb%5ctokens.css",
        "%252e%252e/web/tokens.css",
        "%2Fetc%2Fpasswd",
    ],
)
def test_encoded_paths_are_not_found(catalog: Catalog, name: str) -> None:
    _assert_error(client(make_ctx(catalog)).get(f"/app/{name}"), 404, "not_found")


def test_files_are_listed_once_at_the_start(tmp_path: Path) -> None:
    (tmp_path / "js").mkdir()
    (tmp_path / "folder.css").mkdir()
    for name in ("js/a.js", "notes.txt", "index.html"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    files = WebFiles(tmp_path)
    (tmp_path / "late.js").write_text("x", encoding="utf-8")
    assert files.find("js/a.js") == tmp_path / "js" / "a.js"
    for name in ("notes.txt", "index.html", "late.js", "folder.css", "js"):
        assert files.find(name) is None


# --- The page ------------------------------------------------------------------------


def test_page_loads_its_files(catalog: Catalog) -> None:
    page = client(make_ctx(catalog)).get("/").text
    assert '<link rel="stylesheet" href="/app/tokens.css">' in page
    assert '<link rel="stylesheet" href="/app/app.css">' in page
    assert '<script type="module" src="/app/js/main.js"></script>' in page
    assert NOSCRIPT in page


@pytest.mark.parametrize("theme", get_args(Theme))
def test_page_has_the_saved_theme(catalog: Catalog, theme: Theme) -> None:
    http = client(make_ctx(catalog))
    assert http.put("/api/preferences", json={"theme": theme}).status_code == 200
    page = http.get("/").text
    if theme == "system":  # tokens.css follows the computer
        assert '<html lang="en">' in page
        assert "data-theme" not in page
    else:
        assert f'<html lang="en" data-theme="{theme}">' in page
        assert page.count("data-theme") == 1


def test_page_follows_the_computer_until_a_theme_is_chosen(catalog: Catalog) -> None:
    assert "data-theme" not in client(make_ctx(catalog)).get("/").text


def test_token_is_escaped() -> None:
    page = render_page(WEB, "\"'><script>&", "dark")
    meta = '<meta name="culler-token" content="&quot;&#x27;&gt;&lt;script&gt;&amp;">'
    assert meta in page


def test_nothing_is_left_to_fill_in() -> None:
    page = render_page(WEB, TOKEN, "system")
    assert page.count(TOKEN) == 1
    assert "{" not in page


# --- What the web files may never contain ----------------------------------------------

COLOUR = re.compile(r"#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b|\brgba?\(", re.I)
FONT_PX = re.compile(r"(?:font(?:-?size)?[\"']?\s*[:=]|--fs-[\w-]+\s*:)[^;}\n]*\dpx", re.I)
OTHER_ORIGIN = re.compile(r"\b[a-z][a-z0-9+.-]*://|[\"'(=]\s*//", re.I)
UNSAFE = re.compile(
    r"innerHTML|outerHTML|insertAdjacentHTML|document\s*\.\s*write|\beval\b"
    r"|<[^>]*\sstyle\s*=|setAttribute\(\s*[\"']style"
)


def _text(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def test_tokens_are_a_copy_of_the_design() -> None:
    design = REPO / "docs" / "design" / "tokens.css"
    assert (WEB / "tokens.css").read_bytes() == design.read_bytes()


def test_only_the_tokens_have_colours_and_font_sizes() -> None:
    assert [n for n in TEXTS if COLOUR.search(_text(n))] == ["tokens.css"]
    assert [n for n in TEXTS if FONT_PX.search(_text(n))] == ["tokens.css"]


@pytest.mark.parametrize("name", TEXTS)
def test_no_other_origin_and_nothing_unsafe(name: str) -> None:
    for rule in (OTHER_ORIGIN, UNSAFE):
        assert rule.search(_text(name)) is None


@pytest.mark.parametrize(
    ("rule", "bad", "fine"),
    [
        (COLOUR, "color: #FFF;", 'location.hash = "#/home"'),
        (COLOUR, "color: #1f1f1d80;", "color: var(--ink);"),
        (COLOUR, "color: rgb(0 0 0);", "/* no. 12 */"),
        (FONT_PX, "font-size: 14.5px;", "font-size: var(--fs-body);"),
        (FONT_PX, "font: 700 13px/1.3 x;", "border: 1px solid var(--line);"),
        (FONT_PX, 'el.style.fontSize = "13px";', "font-weight: 700; gap: 6px;"),
        (OTHER_ORIGIN, "@import url(//example.com/a.css);", "// a comment"),
        (OTHER_ORIGIN, 'fetch("https://example.com")', 'fetch("/api/status")'),
        (UNSAFE, "el.innerHTML = name;", "el.textContent = name;"),
        (UNSAFE, "document.write(name);", "document.body.append(name);"),
        (UNSAFE, "eval(name);", "evaluate(name);"),
        (UNSAFE, '<p class="a" style="color: red">', 'const style = "a";'),
    ],
)
def test_the_rules_find_what_they_should(rule: re.Pattern[str], bad: str, fine: str) -> None:
    assert rule.search(bad)
    assert not rule.search(fine)


# --- The package ---------------------------------------------------------------------


def test_the_wheel_has_the_web_files(tmp_path: Path) -> None:
    uv = os.environ.get("UV", "uv")  # `uv run` says which one it is
    done: Any = subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(tmp_path), str(REPO)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    [wheel] = tmp_path.glob("*.whl")
    with zipfile.ZipFile(wheel) as built:
        inside = set(built.namelist())
        for name in {*SERVED, "index.html", "fonts/OFL.txt"}:
            assert f"culler/web/{name}" in inside
            assert built.read(f"culler/web/{name}") == (WEB / name).read_bytes()
