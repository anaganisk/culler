// The Bursts screen: one pile at a time. The bursts and lookalikes of every sorted library are
// one list, the libraries in the order they were added, their piles in id order (B3). Each
// request asks for the pile on screen and the one after it, no more.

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

const NO_SHARP_AREAS = "Culler has no sharp areas for this photo.";
const REST = 200; // ms without an arrow before the shot moved to is looked at closer (K7)
const ARROWS = ["arrowleft", "arrowright"];

/**
 * Opens the screen. `render(cards)` puts cards on it. `update({libraries, job})` gives it the
 * libraries as libraries.js has them, each time they are loaded: the pile on screen is loaded
 * again only when a library was added, sorted or looked through since. `close()` stops its keys
 * and timers; nothing is drawn after it. `showKeys(on)` says whether the shortcut keys have
 * something to do: only with a pile on screen. `changed()` is called after each mark, so that
 * the libraries are loaded again with their new counts.
 */
export function openBursts({ render, showKeys = () => {}, changed = () => {} }) {
  let all = []; // every library
  let libs = []; // the sorted ones: only their piles are final (U12)
  let seen = null; // what of the libraries decides which piles there are
  let counted = null; // what of them the cards show: a running job's polls change neither
  let place = null; // {library, after}: the pile on screen is the first after `after`
  let pile = null; // on screen: {pile, place, total}, `place` counted over every library
  let next = null; // {pile, library, after}, or null if there is no other pile
  let shown = null; // the id of the photo on the big card
  let state = null; // "pile", "not known", "none", "done" or "problem"; null until loaded
  let failure = null; // the ApiError of "problem"
  let turn = 0; // counts loads: only the last one counts
  let loaded = 0; // the turn of the last load that ended: below `turn`, one is under way
  let moving = false; // Back or Next pile is under way
  let slid = null; // performance.now() when the pile on screen began to slide in
  let marked = null; // {id, at}: the photo marked last, and when (performance.now())
  let closed = false;
  let shotsKept = null; // {key, card}: the shots card, kept while the pile looks the same
  let resting = 0; // the timer of an arrow's rest (K7)
  // The sharp areas (B9), off at the start, and the details of the photo on show.
  const sharp = openSharpView({ isShown: (id) => shown === id, redraw: () => draw() });
  const moves = openMotion(); // a mark animates in, the next one slides in
  // The big picture (B6). A file that can't be read says why, if it is on show.
  const previews = openPreviews({ onMessage: (id) => shown === id && draw() });
  // Back goes to the piles shown before, in this visit.
  const walk = openWalk({ list: "piles", libraries: () => libs });
  // One decision at a time, for the pile on screen (B5, B11).
  const decisions = openDeciding({
    closed: () => closed,
    moving: () => moving,
    showing: () => state === "pile",
    item: () => pile,
    photos: (item) => item.pile.photos,
    setPhotos: (item, photos) => (pile = { ...item, pile: { ...item.pile, photos } }),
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
      lookCloser(shown);
    },
    changed,
  });
  const stopKeys = onKeys(
    {
      p: keepShown,
      x: setShownAside,
      u: clearShown,
      ...cards.starKeys(rateShown),
      a: keepOurPick,
      s: toggleSharp,
      space: fullScreen,
      c: compareShown,
      arrowleft: () => step(-1),
      arrowright: () => step(1),
    },
    { repeat: ARROWS },
  );
  const thisYear = new Date().getFullYear();

  render([el("h1", { class: "visually-hidden" }, "Bursts")]);

  function update({ libraries }) {
    all = libraries ?? [];
    libs = all.filter((library) => library.sorted);
    const now = JSON.stringify(all.map(({ id, sorted, last_scan }) => [id, sorted, last_scan]));
    const counts = JSON.stringify(
      libs.map((one) => [one.keep, one.set_aside, one.set_aside_bytes, one.piles, one.left]),
    );
    const newCounts = counts !== counted;
    counted = counts;
    if (now === seen) {
      if (state && newCounts) draw();
      return;
    }
    const before = seen;
    seen = now;
    sharp.newScan(); // the details there are stay shown until new ones come
    previews.clear(); // a file that couldn't be read may have been put right
    if (before === null) load(null);
    else load(place, { again: true });
  }

  function close() {
    closed = true;
    stopKeys();
    clearTimeout(resting);
    sharp.close();
    previews.close();
  }

  // --- Loading piles: walk.js finds them --------------------------------------------------

  const sum = (name, of = libs) => of.reduce((total, library) => total + library[name], 0);

  /**
   * Shows the pile at `target`. `again`: the same place, after the libraries changed. `from`:
   * the pile to go Back to once another one is on screen. `slide`: it slides in.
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
    const before = pile;
    if (!found) {
      pile = null;
      next = null;
      state = emptyState();
      draw();
      return;
    }
    place = found.place;
    pile = { pile: found.item.one, place: found.item.place, total: found.item.total };
    next = found.next && { ...found.next, pile: found.next.one };
    walk.show(found, from); // Back goes to `from` only once the pile it leads from is really left
    state = "pile";
    const same = before?.pile.id === pile.pile.id;
    if (slide && !same) slid = performance.now();
    const ids = pile.pile.photos.map((photo) => photo.id);
    if (!(again && same && ids.includes(shown))) shown = pile.pile.pick_photo_id;
    draw();
    if (before && !same) {
      const { title } = cards.pileWords(pile.pile, thisYear);
      announce(`Pile ${number(pile.place)} of ${number(pile.total)}. ${title}.`);
    }
    lookCloser(shown);
    if (next) loadPreview(next.pile.pick_photo_id); // so that it is there at once
  }

  function emptyState() {
    if (!libs.length) return "not known";
    if (sum("piles") > 0) return "done";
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

  function nextPile() {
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

  /** B9: on or off for every shot and pile while the screen is open. S does this. */
  function toggleSharp() {
    if (closed || state !== "pile" || sharp.noSharpAreas(shown)) return;
    sharp.toggle();
    draw();
  }

  function choose(id) {
    shown = id;
    draw();
    lookCloser(id);
  }

  /**
   * K7: the shot before (-1) or after (1) in the shots card's order, none past either end. It
   * is drawn at once with its thumbnail; its preview and details are asked for once no arrow
   * has come for REST ms, so a held arrow asks for those of one shot. ← and → do this.
   */
  function step(direction) {
    if (closed || state !== "pile" || moving || decisions.busy() || loaded !== turn) return;
    const { photos, pick_photo_id: pick } = pile.pile;
    const at = photos.findIndex((one) => one.id === shown);
    const to = at < 0 ? null : photos[at + direction];
    if (!to) return;
    const followed = document.activeElement?.id === `shot-${shown}`;
    shown = to.id;
    draw();
    const place = `${number(at + direction + 1)} of ${number(photos.length)}`;
    arrived(`shot-${to.id}`, followed, `${cards.altText(to, pick)}. ${place}.`);
    clearTimeout(resting);
    resting = setTimeout(() => !closed && shown === to.id && lookCloser(to.id), REST);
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

  /** B5: the shot on show is kept, and the next one without a mark is shown. P does this. */
  function keepShown() {
    return decisions.decide("keep-one", () => markShown("keep"));
  }

  /** The shot on show is set aside, and the next one without a mark is shown. X does this. */
  function setShownAside() {
    return decisions.decide("set-aside-one", () => markShown("set_aside"));
  }

  /** K11: the shot on show has no mark again, and stays on show. U and Clear mark do this; for
   * a shot without a mark they do nothing and say nothing. */
  async function clearShown() {
    const photo = state === "pile" ? pile.pile.photos.find((one) => one.id === shown) : null;
    if (!photo || photo.mark === "none") return;
    await decisions.decide("clear-mark", () =>
      decisions.markShown("none", cards.clearedWords, { stay: true }),
    );
    draw(); // Clear mark is off again, now that the shot has no mark
  }

  /** K12: `n` stars for the shot on show, none if it has `n` already. 1 to 5 do this. */
  function rateShown(n) {
    return decisions.decide(`stars-${n}`, () => decisions.rateShown(n, cards.starsSaid));
  }

  /** Our pick is kept and the rest set aside, then the next pile slides in. A does this. */
  function keepOurPick() {
    return decisions.decide("keep-pick", keepPick);
  }

  /** P and X: "Kept DSCF2042", "Set aside DSCF2042". */
  function markShown(mark) {
    return decisions.markShown(
      mark,
      (photo) => `${mark === "keep" ? "Kept" : "Set aside"} ${cards.stem(photo.name)}`,
    );
  }

  function keepPick() {
    const current = pile.pile;
    return decisions.keepAll({
      path: `/api/piles/${current.id}/keep-pick`,
      body: {
        pick_photo_id: current.pick_photo_id,
        photo_ids: current.photos.map((one) => one.id),
      },
      changed: "pile_changed", // regrouped since it was loaded (Review Focus 1)
      words: (result) => keptWords(current, result),
    });
  }

  /** B10: "Kept DSCF2042, set aside 2 photos", "Set aside 2 photos", or nothing. */
  function keptWords(current, { kept, set_aside: aside }) {
    const pick = current.photos.find((one) => one.id === current.pick_photo_id);
    const photos = count(aside.length, "photo");
    if (kept.length) {
      const name = cards.stem(pick.name);
      return aside.length ? `Kept ${name}, set aside ${photos}` : `Kept ${name}`;
    }
    return aside.length ? `Set aside ${photos}` : null;
  }

  // --- The photo on show -----------------------------------------------------------------

  function lookCloser(id) {
    sharp.load(id);
    loadPreview(id);
  }

  /** B6: the thumbnail at once, the preview once it is there. */
  function bigPicture(photo) {
    return previews.bigPicture(photo, cards.altText(photo, pile.pile.pick_photo_id));
  }

  function loadPreview(id) {
    previews.load(id);
  }

  // --- Full screen and Compare (F12, F13) -------------------------------------------------

  /** Full screen: the shot on show, with the rest of the pile to add from. Space does this;
   * with no pile on show it is the page's own Space (false: keys.js lets it through). */
  function fullScreen() {
    return openPile(() => [shown]);
  }

  /** Compare: our pick, the shot on show, then the pile's order, up to 4. */
  function compare() {
    openPile((photos) => photos.slice(0, 4).map((photo) => photo.id));
  }

  /** K10: C is Compare where its pill is, with two shots or more. */
  function compareShown() {
    if (state === "pile" && pile.pile.photos.length > 1) compare();
  }

  /** The viewer on the pile on screen. With one shot shown, the keys decide there (K13).
   * False with no pile on screen. */
  function openPile(choose) {
    if (closed || state !== "pile") return false;
    openViewer({
      ...pileView(choose),
      keys: {
        p: keepShown,
        x: setShownAside,
        u: clearShown,
        ...cards.starKeys(rateShown),
        arrowleft: () => step(-1),
        arrowright: () => step(1),
      },
      current: () => (state === "pile" ? pileView(() => [shown]) : null),
    });
    return true;
  }

  /** The pile on screen as the viewer has it: its photos in that order, B4's captions. */
  function pileView(choose) {
    const { pile: current, place: at, total } = pile;
    const first = new Set([current.pick_photo_id, shown]);
    const photos = [
      ...[...first].map((id) => current.photos.find((photo) => photo.id === id)).filter(Boolean),
      ...current.photos.filter((photo) => !first.has(photo.id)),
    ];
    return {
      photos,
      chosen: choose(photos),
      title: {
        place: `Pile ${number(at)} of ${number(total)}`,
        text: cards.pileWords(current, thisYear).title,
      },
      captions: (photo) => cards.captionOf(photo, current),
      alt: (photo) => cards.altText(photo, current.pick_photo_id),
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
    showKeys(state === "pile"); // with no pile on screen the keys have nothing to do
    if (state === "problem") {
      render(problem({ message: failure.message, onRetry: () => load(place) }));
    } else if (state === "pile") {
      // Taken off the page and put back, a list forgets how far it was scrolled.
      const kept = shotsKept?.card.querySelector(".pile-shots");
      const top = kept?.scrollTop ?? 0;
      render(pileCards());
      if (kept?.isConnected && top) kept.scrollTop = top;
    } else if (state) {
      render([stateCard()]);
    }
  }

  function pileCards() {
    const { pile: current, place: at, total } = pile;
    const photo = current.photos.find((one) => one.id === shown);
    const none = sharp.noSharpAreas(shown);
    const picture = bigPicture(photo);
    const photoCard = cards.photoCard({
      photo,
      pick: current.pick_photo_id,
      picture,
      overlay: sharp.overlay(shown, picture),
      message: previews.message(shown),
      more: none && NO_SHARP_AREAS,
      tools: [
        el(
          "div",
          { class: "reason-tools" },
          cards.sharpButton({ on: sharp.isOn() && !none, off: none, onToggle: toggleSharp }),
          cards.fullScreenButton(fullScreen),
          current.photos.length > 1 && cards.compareButton(compare),
        ),
      ],
      onOpen: fullScreen,
    });
    const pill = photoCard.querySelector(".pill-mark");
    const since = marked?.id === shown ? marked.at : null;
    if (pill) moves.inMotion(pill, "just-marked", since, "--t-mark");
    const pileOnly = [
      photoCard,
      cards.titleCard({
        place: at,
        total,
        words: cards.pileWords(current, thisYear),
        onBack: walk.history.length > 0 && back,
        onNext: next && nextPile,
      }),
      shotsCard(current),
      cards.aboutCard(sharp.details(shown) ?? photo),
      cards.upNextCard(next?.pile),
    ];
    for (const card of pileOnly) moves.inMotion(card, "slide-in", slid, "--t-next");
    const [, title, shots, about, upNext] = pileOnly;
    return [
      photoCard,
      title,
      shots,
      cards.decideCard({
        keepPick: keepOurPick,
        keep: keepShown,
        setAside: setShownAside,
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
        piles: sum("piles"),
        left: sum("left"),
        known: libs.length === all.length ? "final" : "so far",
        span: 4,
      }),
      cards.soFarCard({
        kept: sum("keep"),
        setAside: sum("set_aside"),
        bytes: sum("set_aside_bytes"),
      }),
      about,
      upNext,
    ];
  }

  /**
   * The same card while the pile and its marks, stars and notes are the same, so the shots stay where
   * they were scrolled to and keep the pointer: only which one is on show changes.
   */
  function shotsCard(current) {
    const look = current.photos.map(({ id, mark, rating, note, has_thumb }) => [
      id,
      mark,
      rating,
      note,
      has_thumb,
    ]);
    const key = JSON.stringify([current.id, look]);
    if (shotsKept?.key !== key) {
      shotsKept = { key, card: cards.shotsCard({ pile: current, shown, onChoose: choose }) };
    }
    for (const button of shotsKept.card.querySelectorAll(".pile-shot")) {
      button.setAttribute("aria-pressed", String(button.id === `shot-${shown}`));
      const fresh = marked && button.id === `shot-${marked.id}`;
      if (fresh || button.classList.contains("just-marked")) {
        moves.inMotion(button, "just-marked", fresh ? marked.at : null, "--t-mark");
      }
    }
    return shotsKept.card;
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
        title: "No bursts or lookalikes",
        text: "Culler found no bursts or lookalikes.",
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
      title: "Every pile is decided",
      text: `${decided} ${cards.REASSURE}`,
      action: held ? el("div", { class: "state-actions" }, again, held) : again,
    });
  }
  function holdingLink() {
    return el("a", { class: "btn", href: "#/holding" }, "Go to the Holding area");
  }

  return { update, close, step };
}
