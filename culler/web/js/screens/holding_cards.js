// The cards of the Holding area (sketches M, Q and R), one function each. They only draw what
// they are given: the requests are in holding.js. The server's words reach the page as text.

import { el } from "../dom.js";
import { batchTitle } from "../removal.js";
import { count, size } from "../text.js";
import { pager } from "./grid_cards.js";
import { buttonName, REASSURE, stem } from "./pile_cards.js";

export const BUSY = "Culler is busy with something else. Wait for it to finish.";
const EMPTY = "The Holding area is empty";
const EMPTY_TEXT =
  "Photos you set aside come here when you move them. Nothing is deleted until you say so.";
const NOTHING_SET_ASIDE = "Nothing is set aside yet.";
const MOVE = "Move them to the Holding area";
const HOW =
  "Photos you move wait in a folder named .culler-holding inside the library. Put them back " +
  "returns them to exactly where they were. Send to Trash moves them to your computer's " +
  "Trash. Nothing is deleted until you say so.";

/** "312 photos · 4.1 GB" */
export const photosLine = (n, bytes) => `${count(n, "photo")} · ${size(bytes)}`;

const LOOK = "card span-7 rows-2 photo-grid holding-grid";

/**
 * The batch shown: its title, the library, the tiles (a list kept by the screen) and the pager
 * (`place` and the moves, as grid_cards.pager has them). Without a batch, sketch Q's words.
 * `chosen`, the photo of the tile chosen, if any: its name and Put this one back under the
 * pager (H3), `putOne` its onclick, off while `off` (H12).
 */
export function gridCard({
  batch,
  libraryName,
  tileList,
  place,
  onPrevious,
  onNext,
  now,
  chosen = null,
  putOne,
  off = false,
}) {
  if (!batch) {
    return el(
      "section",
      { class: LOOK },
      el("h1", {}, EMPTY),
      el("p", { class: "note nothing" }, EMPTY_TEXT),
    );
  }
  const head = el(
    "div",
    { class: "grid-head" },
    el("h1", {}, `Batch of ${batchTitle(batch.created_at, now)}`),
    el("span", { class: "grid-library" }, libraryName),
  );
  const line =
    chosen &&
    el(
      "div",
      { class: "chosen-line" },
      el("span", { class: "chosen-name" }, stem(chosen.name)),
      actionButton({ id: "put-this-back", label: "Put this one back", onclick: putOne, off }),
    );
  return el(
    "section",
    { class: LOOK },
    head,
    tileList,
    pager({ ...place, onPrevious, onNext }),
    line,
  );
}

/**
 * A small button of a removal: aria-disabled while `off`, never `disabled` (the focus).
 * `kind` "set-aside" for one that sends photos away (§7).
 */
function actionButton({ id, label, onclick, off, describedBy = null, kind = null }) {
  return el(
    "button",
    {
      class: `btn btn-small${kind ? ` btn-${kind}` : ""}${off ? " off" : ""}`,
      id,
      type: "button",
      onclick,
      ariaDisabled: off ? "true" : null,
      "aria-describedby": describedBy,
    },
    label,
  );
}

/**
 * Set aside, not moved (sketches M and Q): the Library select with two or more, how many
 * photos are set aside, and the Move button. `move` is its onclick; it is off with nothing set
 * aside or while `busy`, and says "Checking {n} photos…" while `checking`.
 */
export function setAsideCard({ libraries, library, onLibrary, busy, checking, move }) {
  const n = library.set_aside;
  const off = busy || checking || n === 0;
  const label = checking ? `Checking ${count(n, "photo")}\u2026` : MOVE;
  const button = el(
    "button",
    {
      class: `btn btn-set-aside wide${off && !checking ? " off" : ""}`,
      id: "move-to-holding",
      type: "button",
      onclick: move,
      ariaDisabled: off ? "true" : null,
    },
    label,
  );
  const what =
    n > 0
      ? [el("p", { class: "set-aside-line" }, photosLine(n, library.set_aside_bytes))]
      : [
          el("p", { class: "set-aside-line" }, NOTHING_SET_ASIDE),
          el("a", { class: "set-aside-link", href: "#/bursts" }, "Go through bursts"),
        ];
  return el(
    "section",
    { class: "card span-5 half stack set-aside-card" },
    el("h2", {}, "Set aside, not moved"),
    libraries.length > 1 && librarySelect(libraries, library.id, onLibrary),
    ...what,
    button,
    busy && el("p", { class: "note" }, BUSY),
    el("p", { class: "reassure" }, REASSURE),
  );
}

/** A native select with its label above it, as Every photo's filters. */
function librarySelect(libraries, chosen, onLibrary) {
  const onchange = () => onLibrary(libraries[select.selectedIndex].id);
  const select = el(
    "select",
    { id: "holding-library", onchange },
    ...libraries.map(({ name }) => el("option", {}, name)),
  );
  select.selectedIndex = Math.max(0, libraries.findIndex(({ id }) => id === chosen));
  const label = el("label", { htmlFor: "holding-library" }, "Library");
  return el("div", { class: "filter" }, label, select);
}

/**
 * In the Holding area (sketch M): the batches, newest first, each a button that shows it in the
 * grid, with the 3 px bar on the one shown. `onChoose(id)` on a press. Under each, Put them
 * back and Send to Trash: `putBack(batch)` and `sendToTrash(batch)` give their onclick; off
 * while `off` (H12).
 */
export function batchCard({ batches, shown, onChoose, now, putBack, sendToTrash, off = false }) {
  const rows = batches.map((batch) => {
    const title = batchTitle(batch.created_at, now);
    const line = photosLine(batch.photo_count, batch.total_bytes);
    return el(
      "li",
      { class: "batch-row" },
      el(
        "button",
        {
          class: "batch-title",
          id: `batch-${batch.id}`,
          type: "button",
          "aria-pressed": String(batch.id === shown),
          "aria-label": buttonName([title, line], []),
          onclick: () => onChoose(batch.id),
        },
        el("span", { class: "batch-title-text" }, title),
        el("span", { class: "batch-line" }, line),
      ),
      el(
        "div",
        { class: "batch-actions" },
        actionButton({
          id: `put-back-${batch.id}`,
          label: "Put them back",
          onclick: putBack(batch),
          off,
          describedBy: `batch-${batch.id}`,
        }),
        actionButton({
          id: `trash-${batch.id}`,
          label: "Send to Trash",
          onclick: sendToTrash(batch),
          off,
          describedBy: `batch-${batch.id}`,
          kind: "set-aside",
        }),
      ),
    );
  });
  return el(
    "section",
    { class: "card span-5 half batch-card" },
    el("h2", {}, "In the Holding area"),
    el("ul", { class: "batch-list" }, ...rows),
  );
}

/** How the Holding area works: across the bottom, or beside the notices. */
export function explainerCard({ beside }) {
  return el(
    "section",
    { class: `card ${beside ? "span-7" : "span-12"}` },
    el("h2", {}, "How the Holding area works"),
    el("p", {}, HOW),
  );
}

/** Needs a look (sketch R): each notice's words, in the server's order. */
export function noticesCard(notices) {
  return el(
    "section",
    { class: "card span-5 full stack holding-notices" },
    el("h2", {}, "Needs a look"),
    ...notices.map(({ message }) => el("p", {}, message)),
  );
}
