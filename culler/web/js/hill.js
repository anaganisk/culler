// The progress hill: how far through the piles you are. Used on Home and the culling screens.

import { el, svg } from "./dom.js";
import { count } from "./text.js";

/** How far through the piles you are: the hill, a heading and what is left. `span` is the
 * number of grid columns the card takes; `unit` what is counted, such as "soft photo". The
 * empty state (`piles` is 0) speaks of piles whatever `unit` says: a screen counting something
 * else says its own empty words instead. */
export function progressCard({ piles, left, known, span = 7, unit = "pile" }) {
  const final = known === "final";
  if (piles === 0) {
    return el(
      "section",
      { class: `card span-${span} half` },
      el("h2", {}, final ? "No piles to go through" : "No piles yet"),
      el(
        "p",
        {},
        final
          ? "Culler found no bursts or lookalikes."
          : "Culler puts them together once it has looked at every file.",
      ),
    );
  }
  const share = (piles - left) / piles;
  const heading = share < 0.5 ? "Still climbing" : "Over the hill";
  return el(
    "section",
    { class: `card span-${span} half progress` },
    hill(share, heading),
    el(
      "div",
      {},
      el("h2", {}, heading),
      el("p", { class: "note" }, `${percent(share)}% done. ${whatIsLeft(share, left, unit)}`),
    ),
  );
}

function whatIsLeft(share, left, unit) {
  if (left === 0) return `Every ${unit} is decided.`;
  return share < 0.5 ? `${count(left, unit)} to go.` : "Mostly quick calls from here.";
}

/** Never 0 or 100 unless that is exactly so. */
function percent(share) {
  if (share === 0 || share === 1) return share * 100;
  return Math.min(Math.max(Math.round(share * 100), 1), 99);
}

// The hill: two curves that meet at the top. The same points draw it and place the dot on it.
const CLIMB = [[4, 62], [40, 62], [52, 10], [80, 10]];
const DESCENT = [[80, 10], [108, 10], [120, 62], [156, 62]];

function hill(share, heading) {
  const [cx, cy] = share < 0.5 ? along(CLIMB, share * 2) : along(DESCENT, share * 2 - 1);
  const curve = ([from, ...rest]) => `M${from} C${rest.join(" ")}`;
  return svg(
    "svg",
    { class: "hill", viewBox: "0 0 160 70", role: "img", "aria-label": `Progress: ${heading}` },
    svg("path", { class: "hill-line", d: `${curve(CLIMB)} ${curve(DESCENT)}` }),
    svg("line", { class: "hill-middle", x1: 80, y1: 6, x2: 80, y2: 68 }),
    svg("circle", { class: "hill-dot", cx, cy, r: 7 }),
  );
}

/** The point at `t`, from 0 to 1, of a cubic Bézier curve. */
function along(points, t) {
  const s = 1 - t;
  const weights = [s ** 3, 3 * s ** 2 * t, 3 * s * t ** 2, t ** 3];
  return [0, 1].map((axis) => {
    const at = points.reduce((sum, point, i) => sum + point[axis] * weights[i], 0);
    return Math.round(at * 10) / 10;
  });
}
