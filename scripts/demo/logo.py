"""The Culler logo as one self-contained SVG, docs/images/logo.svg (Ruling D10).

It draws what the app's top bar draws (`.logo` and `.logo-dot` in culler/web/app.css), scaled
up: an ink dot with a sun crescent at its lower right, then "Culler" in Nunito Sans. Colours and
type come from culler/web/tokens.css; the bundled font is embedded, so the file has no outside
reference and works inside GitHub's <img>. One file serves both themes: a
`prefers-color-scheme: dark` rule swaps the ink.
"""

from __future__ import annotations

import base64
import re
from pathlib import Path
from xml.sax.saxutils import escape

SCALE = 3.2
DOT = 20.0  # .logo-dot width and height, px
CRESCENT = 5.0  # .logo-dot inset shadow offset, px (inset -5px -5px)
# Nunito Sans metrics in em, measured once in Chromium (canvas measureText at 100 px, the
# bundled font): the advance width of "Culler" at weight 900, and the font's ascent and descent.
# Flex centres the line box on the dot, so the baseline sits half of (ascent - descent) below
# the dot's centre.
TEXT_EM = 2.9531
ASCENT_EM = 1.011
DESCENT_EM = 0.353

_THEME = re.compile(r'\[data-theme="(light|dark)"\]\s*\{([^}]*)\}')
_ROOT = re.compile(r":root\s*\{([^}]*)\}")
_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_DECL = re.compile(r"(--[\w-]+)\s*:\s*([^;]+);")


def _decls(block: str) -> dict[str, str]:
    return {k: v.strip() for k, v in _DECL.findall(_COMMENT.sub("", block))}


def read_tokens(css: str) -> dict[str, dict[str, str]]:
    """The custom properties of the `[data-theme="light"]` and `[data-theme="dark"]` blocks."""
    found = {theme: _decls(block) for theme, block in _THEME.findall(css)}
    missing = {"light", "dark"} - set(found)
    if missing:
        raise ValueError(f"tokens.css has no [data-theme] block for {sorted(missing)}")
    return {"light": found["light"], "dark": found["dark"]}


def _type_tokens(css: str) -> dict[str, str]:
    """The theme-free custom properties (type, space) from the plain `:root { … }` blocks."""
    out: dict[str, str] = {}
    for block in _ROOT.findall(css):
        out.update(_decls(block))
    return out


def _px(value: str) -> float:
    if not value.endswith("px"):
        raise ValueError(f"expected a px value, got {value!r}")
    return float(value[:-2])


def _n(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def render_logo(tokens_css: Path, font: Path) -> str:
    css = tokens_css.read_text(encoding="utf-8")
    colours = read_tokens(css)
    sizes = _type_tokens(css)
    ink, ink_dark = colours["light"]["--ink"], colours["dark"]["--ink"]
    sun = colours["light"]["--sun"]
    size = _px(sizes["--fs-logo"]) * SCALE
    weight = sizes["--fw-logo"]
    gap = _px(sizes["--gap-8"]) * SCALE
    dot = DOT * SCALE
    shift = CRESCENT * SCALE

    line = (ASCENT_EM + DESCENT_EM) * size
    height = float(round(max(dot, line)))
    cy = height / 2
    r = dot / 2
    baseline = cy + (ASCENT_EM - DESCENT_EM) * size / 2
    text_x = dot + gap
    width = round(text_x + TEXT_EM * size + 0.5)

    font_b64 = base64.b64encode(font.read_bytes()).decode("ascii")
    licence = (font.parent / "OFL.txt").read_text(encoding="utf-8").strip()
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{_n(height)}" \
viewBox="0 0 {width} {_n(height)}" role="img" aria-label="Culler">
<title>Culler</title>
<metadata>The text uses the Nunito Sans font, embedded below, under its licence:

{escape(licence)}
</metadata>
<style>
@font-face {{
  font-family: "Nunito Sans";
  src: url(data:font/woff2;base64,{font_b64}) format("woff2");
  font-weight: 200 1000;
}}
.ink {{ fill: {ink}; }}
.sun {{ fill: {sun}; }}
text {{ font-family: "Nunito Sans", sans-serif; font-weight: {weight}; font-size: {_n(size)}px; }}
@media (prefers-color-scheme: dark) {{
  .ink {{ fill: {ink_dark}; }}
}}
</style>
<defs><clipPath id="dot"><circle cx="{_n(r)}" cy="{_n(cy)}" r="{_n(r)}"/></clipPath></defs>
<g clip-path="url(#dot)">
<rect class="sun" x="0" y="{_n(cy - r)}" width="{_n(dot)}" height="{_n(dot)}"/>
<circle class="ink" cx="{_n(r - shift)}" cy="{_n(cy - shift)}" r="{_n(r)}"/>
</g>
<text class="ink" x="{_n(text_x)}" y="{_n(baseline)}">Culler</text>
</svg>
"""
