// The Copies screen: one set of copies at a time. The sets of every sorted library are one list,
// the libraries in the order they were added, their sets in id order (C4). Each request asks
// for the set on screen and the one after it, no more. Deciding makes marks only: nothing moves
// on disk.

import { ApiError } from "../api.js";
import { openDeciding } from "../deciding.js";
import { el } from "../dom.js";
import { onKeys } from "../keys.js";
import { announce } from "../live.js";
import { openMotion } from "../motion.js";
import { openPreviews } from "../previews.js";
import { drawWhenFree } from "../shell.js";
import { count, number } from "../text.js";
import { openViewer } from "../viewer.js";
import { openWalk } from "../walk.js";
import * as copyCards from "./copy_cards.js";
import * as cards from "./pile_cards.js";
import { problem } from "./problem.js";

const LABELS = { primary: "Keep this copy, set the others aside" };
const REST = 200; // ms without an arrow before the copy moved to is looked at closer (K7)

/**
 * Opens the screen, as openBursts does. `render(cards)` puts cards on it. `update({libraries,
 * job})` gives it the libraries as libraries.js has them: the set on screen is loaded again
 * only when a library was added, sorted or looked through since. `close()` stops its keys and
 * timers; nothing is drawn after it. `showKeys(on)`: whether the shortcut keys have something
 * to do, only with a set on screen. `changed()` is called after each mark, so that the counts
 * are loaded again.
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
  let loaded = 0; // the turn of the last load that ended: below `turn`, one is under way
  let moving = false; // Back or Next set is under way
  let slid = null; // performance.now() when the set on screen began to slide in
  let marked = null; // {id, at}: the copy marked last, and when (performance.now())
  let closed = false;
  let resting = 0; // the timer of an arrow's rest (K7)
  const moves = openMotion(); // a mark animates in, the next one slides in
  // The big picture (B6). A file that can't be read says why, if it is on show.
  const previews = openPreviews({ onMessage: (id) => shown === id && draw() });
  const walk = openWalk({ list: "sets", libraries: () => libs });
  // One decision at a time, for the set on screen (C7).
  const decisions = openDeciding({
    closed: () => closed,
    moving: () => moving,
    showing: () => state === "set",
    item: () => current,
    photos: (item) => item.set.photos,
    setPhotos: (item, photos) => (current = { ...item, set: { ...item.set, photos } }),
    shown: () => shown,
    show: (id) => (shown = id),
    marked: (id) => (marked = { id, at: performance.now() }),
    settled: () => loaded === turn,
    reload: () => load(place, { again: true }),
    leaving: () => {
      const { from, to } = walk.next();
      return { from, target: to ?? place };
    },
    moveOn: (target, from) => move(target, { from, slide: true }),
    redraw: () => {
      draw();
      loadPreview(shown);
    },
    changed,
  });
  const stopKeys = onKeys(
    {
      p: keepShown,
      x: setShownAside,
      u: clearShown,
      a: keepThisCopy,
      space: fullScreen,
      arrowleft: () => step(-1),
      arrowright: () => step(1),
    },
    { repeat: ["arrowleft", "arrowright"] },
  );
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
    stopKeys();
    clearTimeout(resting);
    previews.close();
  }

  // --- Loading sets: walk.js finds them ---------------------------------------------------

  const sum = (name) => libs.reduce((total, library) => total + library[name], 0);
  const nameOf = (id) => all.find((library) => library.id === id)?.name ?? "";

  /**
   * Shows the set at `target`. `again`: the same place, after the libraries changed. `from`:
   * the set to go Back to once another one is on screen. `slide`: it slides in.
   */
  async function load(target, { exact = false, again = false, from = null, slide = false } = {}) {
    turn += 1;
    const mine = turn;
    let found;
    try {
      found = await walk.find(target, exact);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (mine !== turn || closed) return;
      loaded = mine;
      state = "problem";
      failure = error;
      draw();
      return;
    }
    if (mine !== turn || closed) return;
    loaded = mine;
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
    if (slide && !same) slid = performance.now();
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
    if (moving || decisions.busy() || !next) return;
    const { from, to } = walk.next();
    move(to, { from });
  }

  function back() {
    if (moving || decisions.busy() || !walk.history.length) return;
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

  /**
   * K7: the copy before (-1) or after (1) in the copies card's order, none past either end,
   * drawn at once; its preview is asked for once no arrow has come for REST ms. ← and → do
   * this.
   */
  function step(direction) {
    if (closed || state !== "set" || moving || decisions.busy() || loaded !== turn) return;
    const { set, library } = current;
    const at = set.photos.findIndex((one) => one.id === shown);
    const to = at < 0 ? null : set.photos[at + direction];
    if (!to) return;
    const followed = document.activeElement?.id === `copy-${shown}`;
    shown = to.id;
    draw();
    const alt = copyCards.altText(to, set, nameOf(library));
    const place = `${number(at + direction + 1)} of ${number(set.photos.length)}`;
    arrived(`copy-${to.id}`, followed, `${alt}. ${place}.`);
    clearTimeout(resting);
    resting = setTimeout(() => !closed && shown === to.id && loadPreview(to.id), REST);
  }

  /**
   * K7: after a move by arrow the focus goes along to `id`, the new photo's button, if it was
   * on the old one's (`followed`); otherwise it stays and the move is said in `words` (K16).
   * The button is scrolled into view at once, never smoothly.
   */
  function arrived(id, followed, words) {
    const button = document.getElementById(id);
    if (followed && button) button.focus({ preventScroll: true });
    else announce(words);
    button?.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "auto" });
  }

  // --- Deciding: marks only, nothing moves on disk -----------------------------------------

  /** C7: the copy on show is kept, and the next one without a mark is shown. P does this. */
  function keepShown() {
    return decisions.decide("keep-one", () => markShown("keep"));
  }

  /** The copy on show is set aside, and the next one without a mark is shown. X does this. */
  function setShownAside() {
    return decisions.decide("set-aside-one", () => markShown("set_aside"));
  }

  /** K11: the copy on show has no mark again, and stays on show. U and Clear mark do this; for
   * a copy without a mark they do nothing and say nothing. */
  async function clearShown() {
    const photo = state === "set" ? current.set.photos.find((one) => one.id === shown) : null;
    if (!photo || photo.mark === "none") return;
    await decisions.decide("clear-mark", () =>
      decisions.markShown("none", cards.clearedWords, { stay: true }),
    );
    draw(); // Clear mark is off again, now that the copy has no mark
  }

  /** The copy on show is kept and the others set aside, then the next set slides in. A does
   * this. */
  function keepThisCopy() {
    return decisions.decide("keep-pick", keepCopy);
  }

  /** "the copy in 2024/Wedding": copies are told apart by their folder (Review Focus 1). */
  const theCopy = (photo, library) => `the copy in ${copyCards.folderOf(photo, nameOf(library))}`;

  /** P and X: "Kept the copy in 2024/Wedding", "Set aside the copy in 2024/Wedding". */
  function markShown(mark) {
    const { library } = current;
    return decisions.markShown(
      mark,
      (photo) => `${mark === "keep" ? "Kept" : "Set aside"} ${theCopy(photo, library)}`,
    );
  }

  function keepCopy() {
    const { set, library } = current;
    const photo = set.photos.find((one) => one.id === shown);
    return decisions.keepAll({
      path: `/api/copy-sets/${set.id}/keep`,
      body: { photo_id: photo.id, photo_ids: set.photos.map((one) => one.id) },
      changed: "copies_changed", // changed since it was loaded (Review Focus 2)
      words: (result) => keptWords(photo, library, result),
    });
  }

  /** C7: "Kept the copy in 2024/Wedding, set aside 2 copies", "Set aside 2 copies", or
   * nothing. */
  function keptWords(photo, library, { kept, set_aside: aside }) {
    const copies = count(aside.length, "copy", "copies");
    if (kept.length) {
      const words = `Kept ${theCopy(photo, library)}`;
      return aside.length ? `${words}, set aside ${copies}` : words;
    }
    return aside.length ? `Set aside ${copies}` : null;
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

  /** F12: the copy on show alone, "Our pick" on our pick (F13); the keys decide there (K13).
   * Space does this; with no set on show it is the page's own Space (false: keys.js lets it
   * through). */
  function fullScreen() {
    if (state !== "set") return false;
    openViewer({
      ...copyView(),
      keys: {
        p: keepShown,
        x: setShownAside,
        u: clearShown,
        arrowleft: () => step(-1),
        arrowright: () => step(1),
      },
      current: () => (state === "set" ? copyView() : null),
    });
    return true;
  }

  /** The copy on show as the viewer has it. */
  function copyView() {
    const { set, place: at, total, library } = current;
    const photo = set.photos.find((one) => one.id === shown);
    const pick = (one) => one.id === set.keeper_photo_id;
    const marks = { keep: "kept", set_aside: "set-aside" };
    return {
      photos: [photo],
      chosen: [photo.id],
      title: { place: `${number(at)} of ${number(total)}`, text: copyCards.titleOf(set) },
      captions: (one) => ({
        text: pick(one) ? "Our pick" : "",
        kind: pick(one) ? "pick" : "note",
        mark: marks[one.mark] ?? null,
      }),
      alt: (one) => copyCards.altText(one, set, nameOf(library)),
    };
  }

  // --- Drawing ---------------------------------------------------------------------------

  /** Draws the screen, once no control on it is held down (shell.js). */
  function draw() {
    drawWhenFree(drawNow);
  }

  function drawNow() {
    if (closed) return;
    moves.fresh(); // less motion may have been asked for since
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
    const photoCard = cards.photoCard({
      photo: { ...photo, line: copyCards.reasonLine(photo, set, name) },
      pick: set.keeper_photo_id,
      picture: bigPicture(photo),
      message: previews.message(shown),
      name: photo.name,
      tools: [cards.fullScreenButton(fullScreen)],
      onOpen: fullScreen,
    });
    const pill = photoCard.querySelector(".pill-mark");
    const since = marked?.id === shown ? marked.at : null;
    if (pill) moves.inMotion(pill, "just-marked", since, "--t-mark");
    const copies = copyCards.copiesCard({ set, library: name, shown, onChoose: choose });
    const caption = marked && copies.querySelector(`#copy-${marked.id} .copy-caption`);
    if (caption) moves.inMotion(caption, "just-marked", marked.at, "--t-mark");
    const setOnly = [
      photoCard,
      copyCards.titleCard({
        set,
        place: at,
        total,
        thisYear,
        onBack: walk.history.length > 0 && back,
        onNext: next && nextSet,
      }),
      copies,
      copyCards.upNextCard(next?.set, nameOf(next?.library)),
    ];
    for (const card of setOnly) moves.inMotion(card, "slide-in", slid, "--t-next");
    const [, title, , upNext] = setOnly;
    return [
      photoCard,
      title,
      copies,
      cards.decideCard({
        labels: LABELS,
        keepPick: keepThisCopy,
        keep: keepShown,
        setAside: setShownAside,
        busy: decisions.busy(),
        row: cards.starsRow({
          onClear: clearShown,
          hasMark: photo.mark !== "none",
          stars: false, // copies are the same bytes: which file to keep is the decision there
          busy: decisions.busy(),
        }),
      }),
      copyCards.spaceCard({
        these,
        every: sum("bytes_back"),
        setAside: sum("set_aside_bytes"),
      }),
      upNext,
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
    // Sketch S: photos set aside wait to be moved there.
    const held = libs.some((library) => library.set_aside > 0) && holdingLink();
    return cards.stateCard({
      title: "Every copy is decided",
      text: `${decided} ${cards.REASSURE}`,
      action: held ? el("div", { class: "state-actions" }, again, held) : again,
    });
  }

  function holdingLink() {
    return el("a", { class: "btn", href: "#/holding" }, "Go to the Holding area");
  }

  return { update, close, step };
}
