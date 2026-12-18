// Home: what Culler found, in all libraries together, and how far you are.

import { el, svg } from "../dom.js";
import { count, number, size } from "../text.js";
import { oneAtATime } from "../ui.js";

const NOT_KNOWN = "Not known yet. Culler hasn't finished looking.";
const BUSY = "Culler is busy with something else. You can go on when it's done.";
const SOON = "You can go through them here soon.";
const SHOTS = 4; // photos on each large card, at most (U14)
/** Said and shown when finishing a move that was cut short failed as Culler started. */
export const RECOVERY_FAILED =
  "Culler couldn't finish a move that was cut short. It tries again the next time Culler " +
  "starts or looks through that folder.";

/**
 * `libraries` are from libraries.js and `job` is the running job or the last one, or null.
 * `onLook(library)` looks through a library again, `onAdd()` lets the user choose a folder.
 * While `busy`, neither can start.
 *
 * Only the numbers of a library that is sorted are final (U12). The others aren't counted:
 * "Not known yet" if no library is sorted, and ", so far" if only some are.
 */
export function home({ libraries, job, busy, onLook, onAdd }) {
  const sorted = libraries.filter((library) => library.sorted);
  const sum = (name, of = sorted) => of.reduce((total, library) => total + library[name], 0);
  // The first photos of a kind, from the sorted libraries in order.
  const shots = (kind) => sorted.flatMap((library) => library.shots[kind] ?? []).slice(0, SHOTS);
  const finished = sorted.length === libraries.length;
  const known = finished ? "final" : sorted.length > 0 ? "so far" : "not known";
  const title = el("h1", { class: "visually-hidden" }, "Home");
  // Only if Culler could look everywhere.
  const noPhotos =
    finished && sum("photos") === 0 && sum("held") === 0 && sum("closed_folders") === 0;
  const list = librariesCard({ libraries, job, busy, onLook, width: noPhotos ? "full" : "half" });
  if (noPhotos) return [title, noPhotosCard({ libraries, busy, onAdd }), list];
  return [
    title,
    el(
      "div",
      { class: "hero span-7 rows-2 roomy" },
      countCard("Copies", sum("copy_sets"), known, shots("copies"), [
        "photo you have more than once",
        "photos you have more than once",
      ]),
      countCard("Bursts", sum("bursts"), known, shots("burst"), [
        "time you took several shots in a row",
        "times you took several shots in a row",
      ]),
      countCard("Lookalikes", sum("lookalikes"), known, shots("lookalikes"), [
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
    progressCard(sum("piles"), sum("left"), known),
    spaceCard(sum("bytes_back"), known),
  ];
}

/** Whether to show the number `n`: there is one, and it means something. */
const shows = (n, known) => known === "final" || (known === "so far" && n > 0);
const soFar = (known) => (known === "so far" ? ", so far" : "");

function countCard(title, n, known, photos, [one, many]) {
  const shown = shows(n, known);
  const pictures = shown ? photos : [];
  return el(
    "section",
    { class: pictures.length ? "card count with-shots" : "card count" },
    el(
      "div",
      { class: "count-text" },
      el("h2", {}, title),
      shown && el("p", { class: "big" }, number(n)),
      el("p", {}, shown ? `${n === 1 ? one : many}${soFar(known)}` : NOT_KNOWN),
      el("p", { class: "note" }, SOON),
    ),
    pictures.length > 0 && el("ul", { class: "shots" }, ...pictures.map(thumbnail)),
  );
}

/** A small photo (docs/DESIGN.md §7, shot thumbnail). One that can't be had leaves no trace. */
function thumbnail({ id, name }) {
  const item = el("li", { class: "shot" });
  const img = el("img", {
    alt: name,
    loading: "lazy",
    onerror: () => item.remove(),
    src: `/api/photos/${id}/thumb`,
  });
  item.append(img);
  return item;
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
    const { id, name, root, last_scan, sorted } = library;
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
      last_scan === null ? "Look now" : sorted ? "Look again" : "Go on",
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
    job?.kind === "recover" &&
      job.state === "failed" &&
      el("p", { class: "note trouble" }, RECOVERY_FAILED),
    el("ul", { class: "libraries" }, ...rows),
    busy && el("p", { class: "note" }, BUSY),
  );
}

/** What there is to say about one library, a line each. Trouble stands out. */
function stateOf(library, job) {
  const { id, photos, held, reachable, last_scan, waiting, sorted } = library;
  const lines = [];
  let trouble = null;
  if (last_scan !== null) {
    lines.push(photos === 0 && held === 0 ? "No photos found" : count(photos, "photo"));
  }
  lines.push(...unopenedLines(library));
  // Whether the drive is there now decides about the drive. The last update's own words, for
  // any other failure, until the next update.
  if (!reachable) {
    trouble = "Can't reach its drive";
  } else if (
    job?.library_id === id &&
    job.kind === "update" &&
    job.state === "failed" &&
    !job.unreachable
  ) {
    trouble = job.error;
  }
  if (last_scan === null) lines.push("Not looked at yet");
  else if (waiting > 0) lines.push(`${count(waiting, "file")} still to look at`);
  else if (!sorted) lines.push("Not finished yet");
  return [
    ...lines.map((line) => el("p", { class: "note" }, line)),
    trouble && el("p", { class: "note trouble" }, trouble),
  ];
}

/** What Culler couldn't open (U13), a line each, only when there is any. A photo is in one. */
function unopenedLines({ unopened, closed_folders: closed, heic }) {
  return [
    unopened > 0 && `${count(unopened, "photo")} Culler can't open`,
    closed > 0 && `${count(closed, "folder")} Culler isn't allowed to open`,
    heic > 0 &&
      (heic === 1
        ? "1 iPhone photo (HEIC) needs an add-on Culler doesn't have yet"
        : `${number(heic)} iPhone photos (HEIC) need an add-on Culler doesn't have yet`),
  ].filter(Boolean);
}

function progressCard(piles, left, known) {
  const final = known === "final";
  if (piles === 0) {
    return el(
      "section",
      { class: "card span-7 half" },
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

function spaceCard(bytes, known) {
  const shown = shows(bytes, known);
  return el(
    "section",
    { class: "card span-5 half" },
    el("h2", {}, "Space you'll get back"),
    shown && bytes > 0 && el("p", { class: "big" }, size(bytes)),
    el("p", {}, shown ? spaceText(bytes, known) : NOT_KNOWN),
  );
}

function spaceText(bytes, known) {
  if (bytes === 0) return "None: there are no extra copies.";
  return `from extra copies${soFar(known)}. Nothing is deleted until you say so.`;
}
