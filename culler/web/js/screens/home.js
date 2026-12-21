// Home: what Culler found, in all libraries together, and how far you are.

import { el } from "../dom.js";
import { progressCard } from "../hill.js";
import { count, number, size } from "../text.js";
import { oneAtATime } from "../ui.js";
import { modelCard } from "./model_card.js";

const NOT_KNOWN = "Not known yet. Culler hasn't finished looking.";
const BUSY = "Culler is busy with something else. You can go on when it's done.";
const NONE = "None found."; // a final 0: nothing to go through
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
      countCard(
        "Copies",
        sum("copy_sets"),
        known,
        shots("copies"),
        ["photo you have more than once", "photos you have more than once"],
        ["go-copies", "#/copies"],
      ),
      countCard(
        "Bursts",
        sum("bursts"),
        known,
        shots("burst"),
        ["time you took several shots in a row", "times you took several shots in a row"],
        ["go-bursts", "#/bursts"],
      ),
      countCard(
        "Lookalikes",
        sum("lookalikes"),
        known,
        shots("lookalikes"),
        ["pile of photos that look nearly the same", "piles of photos that look nearly the same"],
        ["go-lookalikes", "#/bursts"],
      ),
      countCard(
        "Soft",
        sum("soft"),
        known,
        shots("soft"),
        ["photo that looks soft", "photos that look soft"],
        ["go-soft", "#/soft"],
      ),
    ),
    list,
    el(
      "section",
      { class: "card span-5 half stack" },
      el("h2", {}, "More photos?"),
      el("p", {}, busy ? BUSY : "Culler can go through another folder too."),
      el("div", {}, addButton({ label: "Add a folder", look: "btn", busy, onAdd })),
    ),
    // The bottom row, a third each (docs/DESIGN.md §8 Home).
    progressCard({ piles: sum("piles"), left: sum("left"), known, span: 4 }),
    spaceCard(sum("bytes_back"), known),
    modelCard({ busy }),
  ];
}

/** Whether to show the number `n`: there is one, and it means something. */
const shows = (n, known) => known === "final" || (known === "so far" && n > 0);
const soFar = (known) => (known === "so far" ? ", so far" : "");

/** With a `link` ([id, address]), the card leads to its screen when there is something there. */
function countCard(title, n, known, photos, [one, many], link) {
  const shown = shows(n, known);
  const pictures = shown ? photos : [];
  const goes = link && shown && n > 0;
  const [id, href] = link ?? [];
  return el(
    "section",
    { class: pictures.length ? "card count with-shots" : "card count" },
    el(
      "div",
      { class: "count-text" },
      el("h2", {}, title),
      shown && el("p", { class: "big" }, number(n)),
      el("p", {}, shown ? `${n === 1 ? one : many}${soFar(known)}` : NOT_KNOWN),
      goes && el("p", { class: "note" }, el("a", { href, id }, "Go through them")),
      shown && n === 0 && el("p", { class: "note" }, NONE),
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

function spaceCard(bytes, known) {
  const shown = shows(bytes, known);
  return el(
    "section",
    { class: "card span-4 half" },
    el("h2", {}, "Space you'll get back"),
    shown && bytes > 0 && el("p", { class: "big" }, size(bytes)),
    el("p", {}, shown ? spaceText(bytes, known) : NOT_KNOWN),
  );
}

function spaceText(bytes, known) {
  if (bytes === 0) return "None: there are no extra copies.";
  return `from extra copies${soFar(known)}. Nothing is deleted until you say so.`;
}
