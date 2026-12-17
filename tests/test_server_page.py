"""The page and the web files: what is served, how, and what they may never contain."""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Final, get_args

import pytest
from PIL import ImageColor

import culler
from culler.catalog.db import Catalog
from culler.catalog.preferences import Theme
from culler.server.app import create_app
from culler.server.page import WebFiles, render_page
from tests.server_client import RUN, TOKEN, client, make_ctx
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


def test_a_file_that_is_really_elsewhere_is_not_listed(tmp_path: Path) -> None:
    web = tmp_path / "web"
    web.mkdir()
    (tmp_path / "secret.js").write_text("x", encoding="utf-8")
    (web / "a.js").write_text("x", encoding="utf-8")
    try:
        (web / "link.js").symlink_to(tmp_path / "secret.js")
        (web / "inside.js").symlink_to(web / "a.js")
    except OSError:
        pytest.skip("links need extra rights on this computer")
    files = WebFiles(web)
    assert files.find("link.js") is None
    assert files.find("a.js") == web / "a.js"
    assert files.find("inside.js") == web / "inside.js"


def test_a_file_that_has_gone_is_not_found(
    catalog: Catalog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.js").write_text("x", encoding="utf-8")
    monkeypatch.setattr("culler.server.app.WEB", tmp_path)
    http = client(make_ctx(catalog))
    assert http.get("/app/a.js").status_code == 200
    (tmp_path / "a.js").unlink()
    _assert_error(http.get("/app/a.js"), 404, "not_found")


def test_the_folder_itself_is_not_found(catalog: Catalog) -> None:
    http = client(make_ctx(catalog))
    _assert_error(http.get("/app", follow_redirects=False), 404, "not_found")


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


def test_page_loads_when_the_preferences_cannot_be_read(
    catalog: Catalog, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(catalog: Catalog) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr("culler.catalog.preferences.load", fail)
    response = client(make_ctx(catalog)).get("/")
    assert response.status_code == 200
    assert '<html lang="en">' in response.text
    [record] = caplog.records
    assert record.levelname == "ERROR"
    assert record.exc_info is not None


def test_token_and_run_id_are_escaped() -> None:
    page = render_page(WEB, "\"'><script>&", "\"'<b>", "dark")
    meta = '<meta name="culler-token" content="&quot;&#x27;&gt;&lt;script&gt;&amp;">'
    assert meta in page
    assert '<meta name="culler-run" content="&quot;&#x27;&lt;b&gt;">' in page


def test_the_page_has_the_run_id_of_the_api(catalog: Catalog) -> None:
    http = client(make_ctx(catalog))
    meta = f'<meta name="culler-run" content="{http.get("/api/job").json()["run"]}">'
    assert meta in http.get("/").text


def test_nothing_is_left_to_fill_in() -> None:
    page = render_page(WEB, TOKEN, RUN, "system")
    assert page.count(TOKEN) == 1
    assert "{" not in page


# --- What the web files may never contain ----------------------------------------------

# Every name CSS has for a colour. `transparent` and `currentColor` are not among them.
NAMED: Final = "|".join(ImageColor.colormap)
UNIT: Final = r"\d(?:px|r?em|pt|pc|in|cm|mm|q|ex|ch|vw|vh|vmin|vmax|%)"
COLOUR = re.compile(
    r"#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b"
    r"|(?<![\w-])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color|color-mix)\("
    # A colour by name, in CSS, in an SVG attribute or set from a script.
    r"|(?:(?<![a-z])(?:color|background|border|outline|shadow|fill|stroke)[a-z-]*|--[\w-]+)"
    rf"[\"'`]?\s*[:=,][^;}}]*?(?<![\w/-])(?:{NAMED})(?![\w(-])",
    re.I,
)
FONT_SIZE = re.compile(
    # A size is always one of the tokens, so no other variable can bring one in.
    r"font-?size[\"'`]?\s*[:=,]\s*(?![\s\"'`]*(?:var\(--fs-[\w-]+\)|inherit\b))"
    rf"|(?<![\w-])font[\"'`]?\s*[:=,][^;}}]*?(?:{UNIT}|var\(--(?!fs-|fw-|lh-|font\)))"
    r"|--fs-[\w-]+[\"'`]?\s*[:,]",
    re.I,
)
OTHER_ORIGIN = re.compile(
    # The name of SVG, which `createElementNS` needs. Nothing is ever loaded from it.
    r"(?!(?-i:http://www\.w3\.org/2000/svg)[\"'`])\b[a-z][a-z0-9+.-]*://"
    r"|[\"'`(=,]\s*//[^\s/]",
    re.I,
)
UNSAFE = re.compile(
    r"innerHTML|outerHTML|insertAdjacentHTML|document\s*\.\s*write|\beval\b"
    r"|HTMLUnsafe|createContextualFragment|DOMParser|\bFunction\s*\("
    r"|setAttribute\(\s*[\"'`](?:style|on)"
    r"|(?i:srcdoc|<style\b|<script\b(?![^>]*\ssrc\s*=)|<[a-z][^<>]*\s(?:style|on[a-z]+)\s*=)"
)


def _text(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def test_tokens_are_a_copy_of_the_design() -> None:
    design = REPO / "docs" / "design" / "tokens.css"
    assert (WEB / "tokens.css").read_bytes() == design.read_bytes()


def test_only_the_tokens_have_colours_and_font_sizes() -> None:
    assert [n for n in TEXTS if COLOUR.search(_text(n))] == ["tokens.css"]
    assert [n for n in TEXTS if FONT_SIZE.search(_text(n))] == ["tokens.css"]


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
        (COLOUR, "color: hsl(0 0% 0%);", "color: inherit;"),
        (COLOUR, "color: oklch(40% 0.1 20);", "color: currentColor;"),
        (COLOUR, "color: white;", "white-space: nowrap;"),
        (COLOUR, "border-top: 1px solid\n  Red;", "border-top: 1px solid var(--line);"),
        (COLOUR, "--mine: tomato;", "--mine: var(--keep);"),
        (COLOUR, '<path fill="black"/>', '<path fill="none"/>'),
        (COLOUR, 'el.style.color = "red";', 'el.textContent = "Hundred";'),
        (FONT_SIZE, "font-size: 14.5px;", "font-size: var(--fs-body);"),
        (FONT_SIZE, "font-size: 1rem;", "font-size: inherit;"),
        (FONT_SIZE, "font-size: 11pt;", "padding: 11pt;"),
        (FONT_SIZE, "font-size: var(--mine);", "gap: var(--mine);"),
        (FONT_SIZE, "font-size: var(--fs-body, 13px);", "font-weight: 700; gap: 6px;"),
        (FONT_SIZE, "font: 700 13px/1.3 x;", "border: 1px solid var(--line);"),
        (FONT_SIZE, "font: 700\n  13px/1.3 x;", "font: 700\n  var(--fs-body)/1.3 var(--font);"),
        (FONT_SIZE, "font: 700 var(--mine) x;", "font: inherit;\n  padding: 6px;"),
        (FONT_SIZE, "--fs-mine: 1em;", "--mine: 1em;"),
        (FONT_SIZE, 'el.style.fontSize = "13px";', 'el.style.fontSize = "var(--fs-body)";'),
        (FONT_SIZE, "el.style.fontSize = size;", "const size = entries.length;"),
        (FONT_SIZE, 'el.style.setProperty("font-size", x);', 'el.style.setProperty("width", x);'),
        (FONT_SIZE, 'el.style.setProperty("--fs-body", x);', 'el.style.setProperty("--at", x);'),
        (OTHER_ORIGIN, "@import url(//example.com/a.css);", "// a comment"),
        (OTHER_ORIGIN, 'fetch("https://example.com")', 'fetch("/api/status")'),
        (OTHER_ORIGIN, "fetch(`//example.com`)", "fetch(`/api/piles/${id}`)"),
        (OTHER_ORIGIN, '<img srcset="/a.png 1x, //example.com/b.png 2x">', "go(a, // first\n b)"),
        (OTHER_ORIGIN, "<img src=//example.com/a.png>", "const a = // a comment\n  1;"),
        (OTHER_ORIGIN, '"http://www.w3.org/2000/svg/x"', '"http://www.w3.org/2000/svg"'),
        (OTHER_ORIGIN, '"https://www.w3.org/2000/svg"', "'http://www.w3.org/2000/svg'"),
        (UNSAFE, "el.innerHTML = name;", "el.textContent = name;"),
        (UNSAFE, "document.write(name);", "document.body.append(name);"),
        (UNSAFE, "eval(name);", "evaluate(name);"),
        (UNSAFE, "el.setHTMLUnsafe(name);", "el.setAttribute('title', name);"),
        (UNSAFE, "range.createContextualFragment(name);", "document.createDocumentFragment();"),
        (UNSAFE, "new DOMParser();", "new Parser();"),
        (UNSAFE, "frame.srcdoc = name;", "frame.src = name;"),
        (UNSAFE, "new Function(name);", "function (name) {}"),
        (UNSAFE, "<style>", '<link rel="stylesheet" href="/app/app.css">'),
        (UNSAFE, '<script type="module">', '<script type="module" src="/app/js/main.js">'),
        (UNSAFE, '<p class="a" style="color: red">', 'const style = "a";'),
        (UNSAFE, '<img src="x"\n onerror="go()">', "if (i < n) { one = 1; }"),
        (UNSAFE, 'el.setAttribute("onclick", name);', "button.onclick = close;"),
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
