// The Soft screen: one soft photo at a time. The soft photos of every sorted library are one
// list, the libraries in the order they were added, their photos in id order (S5). Each
// request asks for the photo on screen and the one after it, no more.

import { ApiError } from "../api.js";
import { openDeciding } from "../deciding.js";
import { el } from "../dom.js";
import { progressCard } from "../hill.js";
import { onKeys } from "../keys.js";
import { announce } from "../live.js";
import { openMotion } from "../motion.js";
import { openPreviews } from "../previews.js";
import { openSharpView } from "../sharp_view.js";
import { drawWhenFree } from "../shell.js";
import { count, number } from "../text.js";
import { openViewer } from "../viewer.js";
import { openWalk } from "../walk.js";
import * as cards from "./pile_cards.js";
import { problem } from "./problem.js";
import * as softCards from "./soft_cards.js";

const NO_SHARP_AREAS = "Culler has no sharp areas for this photo.";
const LABELS = { primary: null, keep: "Keep anyway", setAside: "Set aside" };

/**
 * Opens the screen, as openBursts does. `render(cards)` puts cards on it. `update({libraries,
 * job})` gives it the libraries as libraries.js has them: the photo on screen is loaded again
 * only when a library was added, sorted or looked through since. `close()` stops its keys and
 * timers; nothing is drawn after it. `showKeys(on)`: whether the shortcut keys have something
 * to do, only with a photo on screen. `changed()` is called after each mark, so that the counts
 * are loaded again.
 */
export function openSoft({ render, showKeys = () => {}, changed = () => {} }) {
  let all = []; // every library
  let libs = []; // the sorted ones: only their piles are final, so only theirs are asked (U12)
  let seen = null; // what of the libraries decides which soft photos there are
  let counted = null; // what of them the cards show: a running job's polls change neither
  let place = null; // {library, after}: the photo on screen is the first after `after`
  let current = null; // on screen: {photo, place, total, library}, `place` over every library
  let next = null; // {photo, library, after}, or null if there is no other one
  let state = null; // "photo", "not known", "none", "done" or "problem"; null until loaded
  let failure = null; // the ApiError of "problem"
  let turn = 0; // counts loads: only the last one counts
  let loaded = 0; // the turn of the last load that ended: below `turn`, one is under way
  let moving = false; // Back or Next photo is under way
  let slid = null; // performance.now() when the photo on screen began to slide in
  let closed = false;
  const shownId = () => current?.photo.id ?? null;
  // The sharp areas (B9), on at the start (question 5), and the details of the photo on show.
  const sharp = openSharpView({
    isShown: (id) => shownId() === id,
    redraw: () => draw(),
    on: true,
  });
  const moves = openMotion(); // the next one slides in
  // The big picture (B6). A file that can't be read says why, if it is on show.
  const previews = openPreviews({ onMessage: (id) => shownId() === id && draw() });
  // Back goes to the photos shown before, in this visit.
  const walk = openWalk({ list: "soft", libraries: () => libs });
  // One decision at a time, for the photo on show (S8). Its "item" is the photo itself.
  const decisions = openDeciding({
    closed: () => closed,
    moving: () => moving,
    showing: () => state === "photo",
    item: () => current?.photo ?? null,
    photos: (item) => [item],
    setPhotos: (item, [photo]) => (current = { ...current, photo }),
    shown: shownId,
    show: () => {}, // U and the stars leave the photo on show (K11, K12)
    marked: () => {},
    settled: () => loaded === turn,
    reload: () => load(place),
    leaving: () => {
      const { from, to } = walk.next();
      return { from, target: to ?? place };
    },
    moveOn: (target, from) => move(target, { from, slide: true }),
    redraw: () => draw(),
    changed,
  });
  const stopKeys = onKeys(
    {
      p: keepAnyway,
      x: setAside,
      u: clearShown,
      ...cards.starKeys(rateShown),
      s: toggleSharp,
      space: fullScreen,
      c: compare,
      arrowleft: () => step(-1),
      arrowright: () => step(1),
    },
    { repeat: ["arrowleft", "arrowright"] },
  );
  const thisYear = new Date().getFullYear();

  render([el("h1", { class: "visually-hidden" }, "Soft")]);

  function update({ libraries }) {
    all = libraries ?? [];
    libs = all.filter((library) => library.sorted);
    const now = JSON.stringify(all.map(({ id, sorted, last_scan }) => [id, sorted, last_scan]));
    const counts = JSON.stringify(
      libs.map((one) => [one.keep, one.set_aside, one.soft, one.soft_left, one.name]),
    );
    const newCounts = counts !== counted;
    counted = counts;
    if (now === seen) {
      // The counts say one is left after all (put back elsewhere): it loads, here (S13).
      if (newCounts && state === "done" && sum("soft_left") > 0) load(place);
      else if (state && newCounts) draw();
      return;
    }
    const before = seen;
    seen = now;
    sharp.newScan(); // the details there are stay shown until new ones come
    previews.clear(); // a file that couldn't be read may have been put right
    load(before === null ? null : place); // a library looked through again: the same place
  }

  function close() {
    closed = true;
    stopKeys();
    sharp.close();
    previews.close();
  }

  // --- Loading soft photos: walk.js finds them --------------------------------------------

  const sum = (name) => libs.reduce((total, library) => total + library[name], 0);
  const nameOf = (id) => all.find((library) => library.id === id)?.name ?? "";

  /**
   * Shows the photo at `target`, or the first one after it. `exact`: that very one (Back).
   * `from`: the photo to go Back to once another one is on screen. `slide`: it slides in.
   */
  async function load(target, { exact = false, from = null, slide = false } = {}) {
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
    const { one, place: at, total } = found.item;
    current = { photo: one, place: at, total, library: found.place.library };
    next = found.next && { ...found.next, photo: found.next.one };
    walk.show(found, from); // Back goes to `from` only once the one it leads from is left
    state = "photo";
    const same = before?.photo.id === one.id;
    if (slide && !same) slid = performance.now();
    draw();
    if (before && !same) {
      announce(`${number(at)} of ${number(total)}. ${softCards.titleOf(one)}.`);
    }
    lookCloser(one.id);
    if (next) previews.load(next.photo.id); // so that it is there at once
  }

  /**
   * None left to show. "done" only while the counts agree that none is left: counts older than
   * the list are loaded again by update(), which then loads the list again too.
   */
  function emptyState() {
    if (!libs.length) return "not known";
    if (sum("soft") > 0) return "done";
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

  function nextPhoto() {
    if (moving || decisions.busy() || !next) return undefined;
    const { from, to } = walk.next();
    return move(to, { from });
  }

  function back() {
    if (moving || decisions.busy() || !walk.history.length) return undefined;
    return move(walk.back(), { exact: true });
  }

  /** ← is Back and → is Next photo, as the two buttons: only with a photo on screen. Settles
   * once the photo is there (Full screen follows it, K13). */
  function step(direction) {
    if (state !== "photo") return undefined;
    return direction < 0 ? back() : nextPhoto();
  }

  function goThroughAgain() {
    walk.review(true);
    return load(null);
  }

  // --- Deciding: marks only, nothing moves on disk -----------------------------------------

  /** S8: the photo on show is kept, then the next one slides in. P does this. */
  function keepAnyway() {
    return decisions.decide("keep-one", () => mark("keep"));
  }

  /** S8: the photo on show is set aside, then the next one slides in. X does this. */
  function setAside() {
    return decisions.decide("set-aside-one", () => mark("set_aside"));
  }

  /** K11: the photo on show has no mark again, and stays on show. U and Clear mark do this;
   * for a photo without a mark they do nothing and say nothing. */
  async function clearShown() {
    if (state !== "photo" || current.photo.mark === "none") return;
    await decisions.decide("clear-mark", () =>
      decisions.markShown("none", cards.clearedWords, { stay: true }),
    );
    draw(); // Clear mark is off again, now that the photo has no mark
  }

  /** K12: `n` stars for the photo on show, none if it has `n` already. 1 to 5 do this. */
  function rateShown(n) {
    return decisions.decide(`stars-${n}`, () => decisions.rateShown(n, cards.starsSaid));
  }

  /** "Kept DSCF2041", "Set aside DSCF2041" (B10). */
  function mark(how) {
    return decisions.markAndMoveOn(
      how,
      (photo) => `${how === "keep" ? "Kept" : "Set aside"} ${cards.stem(photo.name)}`,
    );
  }

  /** B9: on or off while the screen is open. S does this. */
  function toggleSharp() {
    if (closed || state !== "photo" || sharp.noSharpAreas(shownId())) return;
    sharp.toggle();
    draw();
  }

  // --- The photo on show -----------------------------------------------------------------

  function lookCloser(id) {
    sharp.load(id);
    previews.load(id);
  }

  // --- Full screen and Compare (F12, F13) -------------------------------------------------

  /** S2: the sharpest of the soft photo's pile, or null when it is alone (or has none). */
  function sharpestOf(photo) {
    return photo.why === "pile" ? (photo.sharpest ?? null) : null;
  }

  /** Full screen: the soft photo alone; the keys decide there, and it follows the screen on
   * to the next one (K13). Space does this; with no photo on show it is the page's own Space
   * (false: keys.js lets it through). */
  function fullScreen() {
    if (closed || state !== "photo") return false;
    openViewer({
      ...softView([current.photo]),
      keys: {
        p: keepAnyway,
        x: setAside,
        u: clearShown,
        ...cards.starKeys(rateShown),
        arrowleft: () => step(-1),
        arrowright: () => step(1),
      },
      current: () => (state === "photo" ? softView([current.photo]) : null),
    });
    return true;
  }

  /** Compare: the soft photo beside the sharpest of its pile; no chooser. C does this, only
   * where the pill is (K10). */
  function compare() {
    if (closed || state !== "photo") return;
    const sharpest = sharpestOf(current.photo);
    if (sharpest) openViewer(softView([current.photo, sharpest]));
  }

  /** The soft photo on show, and the sharpest with it for Compare, as the viewer has them. */
  function softView(photos) {
    const { photo: soft, place: at, total } = current;
    const isSoft = (one) => one.id === soft.id;
    return {
      photos,
      chosen: photos.map((one) => one.id),
      title: { place: `${number(at)} of ${number(total)}`, text: softCards.titleOf(soft) },
      captions: (one) => ({
        ...cards.captionOf(one, { pick_photo_id: null }), // the mark, as the shots card has it
        text: isSoft(one) ? "Soft" : "The sharpest",
        kind: "note",
      }),
      alt: (one) => (isSoft(one) ? softCards.altText(one) : sharpestAlt(one)),
    };
  }

  /** "DSCF2042, the sharpest", as the why card says it, then ", kept" or ", set aside". */
  function sharpestAlt(photo) {
    return [`${cards.stem(photo.name)}, the sharpest`, ...cards.states(photo, null)].join(", ");
  }

  // --- Drawing ---------------------------------------------------------------------------

  /** Draws the screen, once no control on it is held down (shell.js). */
  function draw() {
    drawWhenFree(drawNow);
  }

  function drawNow() {
    if (closed) return;
    moves.fresh(); // less motion may have been asked for since
    showKeys(state === "photo"); // with no photo on screen the keys have nothing to do
    if (state === "problem") {
      render(problem({ message: failure.message, onRetry: () => load(place) }));
    } else if (state === "photo") {
      render(photoCards());
    } else if (state) {
      render([stateCard()]);
    }
  }

  function photoCards() {
    const { photo, place: at, total } = current;
    const id = photo.id;
    const none = sharp.noSharpAreas(id);
    const picture = previews.bigPicture(photo, softCards.altText(photo));
    const overlay = sharp.overlay(id, picture);
    const photoCard = cards.photoCard({
      photo,
      pick: null, // a soft photo is never our pick
      picture,
      overlay,
      message: previews.message(id),
      more: none && NO_SHARP_AREAS,
      tools: [
        el(
          "div",
          { class: "reason-tools" },
          cards.sharpButton({ on: sharp.isOn() && !none, off: none, onToggle: toggleSharp }),
          cards.fullScreenButton(fullScreen),
          sharpestOf(photo) && cards.compareButton(compare),
        ),
      ],
      onOpen: fullScreen,
    });
    const photoOnly = [
      photoCard,
      softCards.titleCard({
        photo,
        place: at,
        total,
        thisYear,
        onBack: walk.history.length > 0 && back,
        onNext: next && nextPhoto,
      }),
      softCards.whyCard(photo, { boxes: Boolean(overlay) }),
      softCards.upNextCard(next?.photo, nameOf(next?.library)),
    ];
    for (const card of photoOnly) moves.inMotion(card, "slide-in", slid, "--t-next");
    const [, title, why, upNext] = photoOnly;
    return [
      photoCard,
      title,
      why,
      cards.decideCard({
        labels: LABELS,
        keep: keepAnyway,
        setAside,
        busy: decisions.busy(),
        row: cards.starsRow({
          rating: photo.rating,
          onRate: rateShown,
          onClear: clearShown,
          hasMark: photo.mark !== "none",
          busy: decisions.busy(),
        }),
      }),
      progressCard({
        piles: sum("soft"),
        left: sum("soft_left"),
        known: libs.length === all.length ? "final" : "so far",
        span: 7,
        unit: "soft photo",
      }),
      upNext,
    ];
  }

  /** Sketch V. Its own words, not the hill's: the hill's empty state speaks of piles. */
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
        title: "No soft photos",
        text: "Culler found no photos that look soft.",
        action: home,
      });
    }
    // The soft photos decided, over the libraries shown: not every photo kept or set aside.
    const decided = `${count(sum("soft") - sum("soft_left"), "soft photo")} decided.`;
    const again = el(
      "button",
      { class: "btn", id: "again", type: "button", onclick: () => goThroughAgain() },
      "Go through them again",
    );
    // Sketch S: photos set aside wait to be moved there.
    const held = libs.some((library) => library.set_aside > 0) && holdingLink();
    return cards.stateCard({
      title: "Every soft photo is decided",
      text: `${decided} ${cards.REASSURE}`,
      action: held ? el("div", { class: "state-actions" }, again, held) : again,
    });
  }

  function holdingLink() {
    return el("a", { class: "btn", href: "#/holding" }, "Go to the Holding area");
  }

  return { update, close, step };
}
