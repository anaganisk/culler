// Show sharp areas (B9): the picture split 6 across and 4 down, the three sharpest tiles in a
// box, and a tile's score, as a share of the sharpest one, only while the pointer is on it.

import { el } from "./dom.js";

const COLUMNS = 6;
const TILES = COLUMNS * 4; // as Culler measures them, row by row
const BOXED = 3;

/** True for scores Culler can show: one per tile, and something sharp among them. */
export function hasSharpAreas(tiles) {
  return (
    Array.isArray(tiles) &&
    tiles.length === TILES &&
    tiles.every((score) => Number.isFinite(score) && score >= 0) &&
    Math.max(...tiles) > 0
  );
}

/** The grid of tiles for `tiles` (see hasSharpAreas). A tie goes to the earlier tile. */
export function sharpAreas(tiles) {
  const best = tiles
    .map((score, n) => [score, n])
    .sort(([a, m], [b, n]) => b - a || m - n)
    .slice(0, BOXED)
    .map(([, n]) => n);
  const most = Math.max(...tiles);
  // Two boxed tiles side by side share one 3 px edge: the later one leaves that side out.
  const look = (n) => {
    if (!best.includes(n)) return "sharp-cell";
    const joins = [];
    if (n % COLUMNS > 0 && best.includes(n - 1)) joins.push("joins-left");
    if (n >= COLUMNS && best.includes(n - COLUMNS)) joins.push("joins-top");
    return ["sharp-cell", "sharpest", ...joins].join(" ");
  };
  const cells = tiles.map((score, n) =>
    el(
      "span",
      { class: look(n) },
      el("span", { class: "sharp-score" }, `${Math.round((score / most) * 100)}%`),
    ),
  );
  // Seen, not read out: the button says it is on, and the reason line says why in words.
  return el("div", { class: "sharp-areas", "aria-hidden": "true", hidden: true }, ...cells);
}

/**
 * Keeps `frame` on the picture `img` draws, not on the mat around it: the img fills its box
 * and the picture is as big as fits in it, in the middle (object-fit: contain). `frame` and
 * `img` are in the same positioned box. Fitted again when the img changes size or picture.
 * Returns the function that stops that.
 */
export function fitFrame(frame, img) {
  const fit = () => {
    const box = img.offsetParent; // null while the img is hidden
    const { naturalWidth: wide, naturalHeight: high } = img;
    const shown = img.getBoundingClientRect();
    if (!box || !wide || !high || !shown.width || !shown.height) {
      frame.hidden = true;
      return;
    }
    const scale = Math.min(shown.width / wide, shown.height / high);
    const width = wide * scale;
    const height = high * scale;
    const outer = box.getBoundingClientRect();
    const left = shown.left - outer.left - box.clientLeft + (shown.width - width) / 2;
    const top = shown.top - outer.top - box.clientTop + (shown.height - height) / 2;
    frame.style.setProperty("left", `${left}px`);
    frame.style.setProperty("top", `${top}px`);
    frame.style.setProperty("width", `${width}px`);
    frame.style.setProperty("height", `${height}px`);
    frame.hidden = false;
  };
  const watch = new ResizeObserver(fit);
  watch.observe(img);
  img.addEventListener("load", fit);
  fit();
  return () => {
    watch.disconnect();
    img.removeEventListener("load", fit);
  };
}
