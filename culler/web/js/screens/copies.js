// The Copies screen: one set of copies at a time. The sets of every sorted library are one list,
// the libraries in the order they were added, their sets in id order (C4). Each request asks
// for the set on screen and the one after it, no more.

import { ApiError } from "../api.js";
import { el } from "../dom.js";
import { announce } from "../live.js";
import { openPreviews } from "../previews.js";
import { number } from "../text.js";
import { openWalk } from "../walk.js";
import * as copyCards from "./copy_cards.js";
import * as cards from "./pile_cards.js";
import { problem } from "./problem.js";

const LABELS = { primary: "Keep this copy, set the others aside" };

/**
 * Opens the screen, as openBursts does. `render(cards)` puts cards on it. `update({libraries,
 * job})` gives it the libraries as libraries.js has them: the set on screen is loaded again
 * only when a library was added, sorted or looked through since. `close()` stops its timers;
 * nothing is drawn after it. `showKeys(on)`: whether the shortcut keys have something to do,
 * only with a set on screen. `changed()` is for after a mark, so that the counts are loaded
 * again.
 */
export function openCopies({ render, showKeys = () => {}, changed = () => {} }) {
  let all = []; // every library
  let libs = []; // the sorted ones: only their copies are final (U12)
  let seen = null; // what of the libraries decides which sets there are
  let counted = null; // what of them the cards show
  let place = null; // {library, after}: the set on screen is the first after `after`
  let current = null; // on screen: {set, place, total, library}, `place` over every library
  let next = null; // {set, library, after}, or null if there is no other set
  let shown = null; // the id of the copy on the big card
  let state = null; // "set", "not known", "none", "done" or "problem"; null until loaded
  let failure = null; // the ApiError of "problem"
  let turn = 0; // counts loads: only the last one counts
  let moving = false; // Back or Next set is under way
  let closed = false;
  // The big picture (B6). A file that can't be read says why, if it is on show.
  const previews = openPreviews({ onMessage: (id) => shown === id && draw() });
  const walk = openWalk({ list: "sets", libraries: () => libs });
  const thisYear = new Date().getFullYear();

  render([el("h1", { class: "visually-hidden" }, "Copies")]);

  function update({ libraries }) {
    all = libraries ?? [];
    libs = all.filter((library) => library.sorted);
    const now = JSON.stringify(all.map(({ id, sorted, last_scan }) => [id, sorted, last_scan]));
    const counts = JSON.stringify(
      libs.map((one) => [one.keep, one.set_aside, one.set_aside_bytes, one.bytes_back, one.name]),
    );
    const newCounts = counts !== counted;
    counted = counts;
    if (now === seen) {
      if (state && newCounts) draw();
      return;
    }
    const before = seen;
    seen = now;
    previews.clear(); // a file that couldn't be read may have been put right
    if (before === null) load(null);
    else load(place, { again: true });
  }

  function close() {
    closed = true;
    previews.close();
  }

  // --- Loading sets: walk.js finds them ---------------------------------------------------

  const sum = (name) => libs.reduce((total, library) => total + library[name], 0);
  const nameOf = (id) => all.find((library) => library.id === id)?.name ?? "";

  /**
   * Shows the set at `target`. `again`: the same place, after the libraries changed. `from`:
   * the set to go Back to once another one is on screen.
   */
  async function load(target, { exact = false, again = false, from = null } = {}) {
    turn += 1;
    const mine = turn;
    let found;
    try {
      found = await walk.find(target, exact);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (mine !== turn || closed) return;
      state = "problem";
      failure = error;
      draw();
      return;
    }
    if (mine !== turn || closed) return;
    const before = current;
    if (!found) {
      current = null;
      next = null;
      state = emptyState();
      draw();
      return;
    }
    place = found.place;
    current = {
      set: found.item.one,
      place: found.item.place,
      total: found.item.total,
      library: found.place.library,
    };
    next = found.next && { ...found.next, set: found.next.one };
    walk.show(found, from); // Back goes to `from` only once the set it leads from is left
    state = "set";
    const same = before?.set.id === current.set.id;
    const ids = current.set.photos.map((photo) => photo.id);
    if (!(again && same && ids.includes(shown))) shown = current.set.keeper_photo_id;
    draw();
    if (before && !same) {
      const title = copyCards.titleOf(current.set);
      announce(`${number(current.place)} of ${number(current.total)}. ${title}.`);
    }
    loadPreview(shown);
    if (next) loadPreview(next.set.keeper_photo_id); // so that it is there at once
  }

  function emptyState() {
    if (!libs.length) return "not known";
    if (sum("copy_sets") > 0) return "done";
    return libs.length === all.length ? "none" : "not known";
  }

  // --- Moving ----------------------------------------------------------------------------

  async function move(target, how) {
    if (moving) return;
    moving = true;
    try {
      await load(target, how);
    } finally {
      moving = false;
    }
  }

  function nextSet() {
    if (moving || !next) return;
    const { from, to } = walk.next();
    move(to, { from });
  }

  function back() {
    if (moving || !walk.history.length) return;
    move(walk.back(), { exact: true });
  }

  function goThroughAgain() {
    walk.review(true);
    return load(null);
  }

  function choose(id) {
    shown = id;
    draw();
    loadPreview(id);
  }

  // --- The copy on show (B6) -------------------------------------------------------------

  function bigPicture(photo) {
    return previews.bigPicture(
      photo,
      copyCards.altText(photo, current.set, nameOf(current.library)),
    );
  }

  function loadPreview(id) {
    previews.load(id);
  }

  // --- Drawing ---------------------------------------------------------------------------

  function draw() {
    if (closed) return;
    showKeys(state === "set"); // with no set on screen the keys have nothing to do
    if (state === "problem") {
      render(problem({ message: failure.message, onRetry: () => load(place) }));
    } else if (state === "set") {
      const list = document.querySelector("main .copy-list");
      const top = list?.scrollTop ?? 0;
      render(setCards());
      const again = document.querySelector("main .copy-list");
      if (again && top) again.scrollTop = top;
    } else if (state) {
      render([stateCard()]);
    }
  }

  function setCards() {
    const { set, place: at, total, library } = current;
    const name = nameOf(library);
    const photo = set.photos.find((one) => one.id === shown);
    const these = set.photos.reduce((all, one) => all + (one.id === shown ? 0 : one.bytes), 0);
    return [
      cards.photoCard({
        photo: { ...photo, line: copyCards.reasonLine(photo, set, name) },
        pick: set.keeper_photo_id,
        picture: bigPicture(photo),
        message: previews.message(shown),
        name: photo.name,
      }),
      copyCards.titleCard({
        set,
        place: at,
        total,
        thisYear,
        onBack: walk.history.length > 0 && back,
        onNext: next && nextSet,
      }),
      copyCards.copiesCard({ set, library: name, shown, onChoose: choose }),
      cards.decideCard({ labels: LABELS }),
      copyCards.spaceCard({
        these,
        every: sum("bytes_back"),
        setAside: sum("set_aside_bytes"),
      }),
      copyCards.upNextCard(next?.set, nameOf(next?.library)),
    ];
  }

  function stateCard() {
    const home = el("a", { class: "btn", href: "#/home" }, "Go to Home");
    if (state === "not known") {
      return cards.stateCard({
        title: "Not known yet",
        text: "Not known yet. Culler hasn't finished looking.",
        action: home,
      });
    }
    if (state === "none") {
      return cards.stateCard({
        title: "No copies",
        text: "Culler found no photos you have more than once.",
        action: home,
      });
    }
    const decided = `Kept ${number(sum("keep"))}, set aside ${number(sum("set_aside"))}.`;
    const again = el(
      "button",
      { class: "btn", id: "again", type: "button", onclick: () => goThroughAgain() },
      "Go through them again",
    );
    return cards.stateCard({
      title: "Every copy is decided",
      text: `${decided} ${cards.REASSURE}`,
      action: again,
    });
  }

  return { update, close };
}
