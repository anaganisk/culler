// Home: what Culler found, in all libraries together, and how far you are.

import { el, svg } from "../dom.js";
import { count, number, size } from "../text.js";
import { oneAtATime } from "../ui.js";

const NOT_KNOWN = "Not known yet. Culler hasn't finished looking.";
const BUSY = "Culler is busy with something else. You can go on when it's done.";

/**
 * `libraries` are from libraries.js and `job` is the running job or the last one, or null.
 * `onLook(library)` looks through a library again, `onAdd()` lets the user choose a folder.
 * While `busy`, neither can start.
 */
export function home({ libraries, job, busy, onLook, onAdd }) {
  const sum = (name) => libraries.reduce((total, library) => total + library[name], 0);
  const finished = libraries.every((library) => !isUnfinished(library, job));
  const title = el("h1", { class: "visually-hidden" }, "Home");
  const noPhotos = finished && sum("photos") === 0 && sum("held") === 0;
  const list = librariesCard({ libraries, job, busy, onLook, width: noPhotos ? "full" : "half" });
  if (noPhotos) return [title, noPhotosCard({ libraries, busy, onAdd }), list];
  return [
    title,
    el(
      "div",
      { class: "hero span-7 rows-2 roomy" },
      countCard("Copies", sum("copy_sets"), finished, [
        "photo you have more than once",
        "photos you have more than once",
      ]),
      countCard("Bursts", sum("bursts"), finished, [
        "time you took several shots in a row",
        "times you took several shots in a row",
      ]),
      countCard("Lookalikes", sum("lookalikes"), finished, [
        "pile of photos that look nearly the same",
        "piles of photos that look nearly the same",
      ]),
    ),
    list,
    el(
      "section",
      { class: "card span-5 half stack" },
      el("h2", {}, "More photos?"),
      el("p", {}, busy ? BUSY : "Culler can go through another folder too."),
      el("div", {}, addButton({ label: "Add a folder", look: "btn", busy, onAdd })),
    ),
    progressCard(sum("piles"), sum("left"), finished),
    spaceCard(sum("bytes_back"), finished),
  ];
}

/** Whether Culler hasn't seen everything yet, so that there may be more than it knows of. */
function isUnfinished({ id, last_scan, waiting }, job) {
  if (last_scan === null || waiting > 0) return true;
  // Every file is looked at, but the piles weren't put together.
  if (job?.library_id !== id || job.kind !== "update" || job.result?.group) return false;
  return job.state === "stopped" || (job.state === "failed" && job.step === "group");
}

function countCard(title, n, finished, [one, many]) {
  const known = n > 0 || finished;
  return el(
    "section",
    { class: "card count" },
    el("h2", {}, title),
    known && el("p", { class: "big" }, number(n)),
    el("p", {}, known ? `${n === 1 ? one : many}${finished ? "" : ", so far"}` : NOT_KNOWN),
    el("p", { class: "note" }, "Coming soon"),
  );
}

function noPhotosCard({ libraries, busy, onAdd }) {
  const [only] = libraries;
  const where = libraries.length === 1 ? only.name : "your folders";
  return el(
    "section",
    { class: "card span-7 stack middle" },
    el("h2", { class: "big" }, "No photos here"),
    el("p", {}, `Culler found no photos in ${where}. Try another folder.`),
    addButton({ label: "Choose another folder", look: "btn btn-primary", busy, onAdd }),
    busy && el("p", { class: "note" }, BUSY),
  );
}

function addButton({ label, look, busy, onAdd }) {
  return offIf(
    busy,
    el("button", { class: look, id: "add", type: "button", onclick: oneAtATime(onAdd) }, label),
  );
}

/** A button that does nothing now. The words beside it say why. It can still have the focus. */
function offIf(off, button) {
  button.classList.toggle("off", off);
  if (off) button.ariaDisabled = "true";
  return button;
}

/** `width` is the one for windows of 900 to 1279 px: "half", or "full" if nothing is beside it. */
function librariesCard({ libraries, job, busy, onLook, width }) {
  const names = libraries.map((library) => library.name);
  const rows = libraries.map((library) => {
    const { id, name, root, last_scan } = library;
    const sameName = names.filter((other) => other === name).length > 1;
    const look = el(
      "button",
      {
        class: "btn btn-small",
        id: `look-${id}`,
        type: "button",
        "aria-describedby": `library-${id}`,
        onclick: oneAtATime(() => onLook(library)),
      },
      last_scan === null ? "Look now" : "Look again",
    );
    return el(
      "li",
      { class: "library" },
      el(
        "div",
        {},
        el("p", { class: "library-name", id: `library-${id}` }, name),
        sameName && el("p", { class: "note" }, root),
        ...stateOf(library, job),
      ),
      offIf(busy, look),
    );
  });
  return el(
    "section",
    { class: `card span-5 ${width}` },
    el("h2", {}, "Libraries"),
    el("ul", { class: "libraries" }, ...rows),
    busy && el("p", { class: "note" }, BUSY),
  );
}

/** What there is to say about one library, a line each. Trouble stands out. */
function stateOf(library, job) {
  const { id, photos, held, reachable, last_scan, waiting } = library;
  const lines = [];
  let trouble = null;
  if (last_scan !== null) {
    lines.push(photos === 0 && held === 0 ? "No photos found" : count(photos, "photo"));
  }
  if (job?.library_id === id && job.kind === "update" && job.state === "failed") {
    trouble = job.error;
  } else if (!reachable) {
    trouble = "Can't reach its drive";
  }
  if (last_scan === null) lines.push("Not looked at yet");
  else if (waiting > 0) lines.push(`${count(waiting, "file")} still to look at`);
  else if (isUnfinished(library, job)) lines.push("Not finished yet");
  return [
    ...lines.map((line) => el("p", { class: "note" }, line)),
    trouble && el("p", { class: "note trouble" }, trouble),
  ];
}

function progressCard(piles, left, finished) {
  if (piles === 0) {
    return el(
      "section",
      { class: "card span-7 half" },
      el("h2", {}, finished ? "No piles to go through" : "No piles yet"),
      el(
        "p",
        {},
        finished
          ? "Culler found no bursts or lookalikes."
          : "Culler puts them together once it has looked at every file.",
      ),
    );
  }
  const share = (piles - left) / piles;
  const heading = share < 0.5 ? "Still climbing" : "Over the hill";
  return el(
    "section",
    { class: "card span-7 half progress" },
    hill(share, heading),
    el(
      "div",
      {},
      el("h2", {}, heading),
      el("p", { class: "note" }, `${percent(share)}% done. ${whatIsLeft(share, left)}`),
    ),
  );
}

function whatIsLeft(share, left) {
  if (left === 0) return "Every pile is decided.";
  return share < 0.5 ? `${count(left, "pile")} to go.` : "Mostly quick calls from here.";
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

function spaceCard(bytes, finished) {
  const known = bytes > 0 || finished;
  return el(
    "section",
    { class: "card span-5 half" },
    el("h2", {}, "Space you'll get back"),
    bytes > 0 && el("p", { class: "big" }, size(bytes)),
    el("p", {}, known ? spaceText(bytes, finished) : NOT_KNOWN),
  );
}

function spaceText(bytes, finished) {
  if (bytes === 0) return "None: there are no extra copies.";
  return `from extra copies${finished ? "" : ", so far"}. Nothing is deleted until you say so.`;
}
