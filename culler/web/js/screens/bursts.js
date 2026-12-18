// The Bursts screen: one pile at a time. The bursts and lookalikes of every sorted library are
// one list, the libraries in the order they were added, their piles in id order (B3). Each
// request asks for the pile on screen and the one after it, no more.

import { ApiError, get, LIMIT } from "../api.js";
import { el } from "../dom.js";
import { progressCard } from "../hill.js";
import { onKeys } from "../keys.js";
import { announce } from "../live.js";
import { number } from "../text.js";
import * as cards from "./pile_cards.js";
import { problem } from "./problem.js";

const AGAIN = 1000; // ms, before a preview that was refused as busy is asked for again (B6)
const TRIES = 10; // times a preview is asked for, at most

const thumbUrl = (id) => `/api/photos/${id}/thumb`;
const previewUrl = (id) => `/api/photos/${id}/preview`;

/**
 * Opens the screen. `render(cards)` puts cards on it. `update({libraries, job})` gives it the
 * libraries as libraries.js has them, each time they are loaded: the pile on screen is loaded
 * again only when a library was added, sorted or looked through since. `close()` stops its keys
 * and timers; nothing is drawn after it.
 */
export function openBursts({ render, showKeys = () => {} }) {
  let all = []; // every library
  let libs = []; // the sorted ones: only their piles are final (U12)
  let seen = null; // what of the libraries decides which piles there are
  let counted = null; // what of them the cards show: a running job's polls change neither
  let place = null; // {library, after}: the pile on screen is the first after `after`
  const history = []; // {library, after, id} of the piles shown before, in this visit
  let pile = null; // on screen: {pile, place, total}, `place` counted over every library
  let next = null; // {pile, library, after}, or null if there is no other pile
  let shown = null; // the id of the photo on the big card
  let sharp = false; // sharp areas are on (B9); stays as set while the screen is open
  let review = false; // going through every pile, decided or not, since "Go through them again"
  let state = null; // "pile", "not known", "none", "done" or "problem"; null until loaded
  let failure = null; // the ApiError of "problem"
  let turn = 0; // counts loads: only the last one counts
  let moving = false; // Back or Next pile is under way
  let closed = false;
  let big = null; // {id, img}: the big picture, kept while the same photo is on show
  let shotsKept = null; // {key, card}: the shots card, kept while the pile looks the same
  const details = new Map(); // photo id -> GET /api/photos/{id}
  // photo id -> {state: "loading" | "shown" | "failed", tries, message, there}
  const previews = new Map();
  const timers = new Set();
  const stopKeys = onKeys({});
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
    details.clear();
    previews.clear(); // a file that couldn't be read may have been put right
    if (before === null) load(null);
    else load(place, { again: true });
  }

  function close() {
    closed = true;
    stopKeys();
    timers.forEach(clearTimeout);
    timers.clear();
  }

  // --- Finding piles ---------------------------------------------------------------------

  const sum = (name, of = libs) => of.reduce((total, library) => total + library[name], 0);

  function ask(library, after, leftOnly) {
    const query = `left_only=${leftOnly}&after=${after}&limit=2`;
    return get(`/api/libraries/${library.id}/piles?${query}`, LIMIT);
  }

  /** Where to look, in turn, from `after` in the library at `index` of `list`: on to its end,
   * then the libraries after it, then round again from the first. */
  function stepsFrom(list, index, after) {
    const steps = [[index, after]];
    for (let k = 1; k < list.length; k += 1) steps.push([(index + k) % list.length, 0]);
    if (after > 0) steps.push([index, 0]);
    return steps;
  }

  /** The first step with a pile other than `skip`: {index, after, page}. */
  async function first(list, steps, leftOnly, skip = null) {
    for (const [index, after] of steps) {
      const page = await ask(list[index], after, leftOnly);
      if (page.piles.some((one) => one.id !== skip)) return { index, after, page };
    }
    return null;
  }

  /** The pile at `target`, or the first one after it, and the one after that. */
  async function find(target, exact) {
    const list = libs; // as they are now, whatever comes meanwhile
    if (!list.length) return null;
    let index = target ? list.findIndex((library) => library.id === target.library) : -1;
    let after = target?.after ?? 0;
    if (index < 0) [index, after] = [0, 0];
    let hit = null;
    if (exact) {
      // Back: the very pile, decided or not. If it is gone, the one that took its place.
      const page = await ask(list[index], after, false);
      if (page.piles[0]?.id === target.id) hit = { index, after, page };
    }
    hit ??= await first(list, stepsFrom(list, index, after), !review);
    if (!hit) return null;
    const [current, second] = hit.page.piles;
    let later = null;
    if (second && (review || second.left)) {
      later = { index: hit.index, after: current.id, pile: second };
    } else {
      const steps = stepsFrom(list, hit.index, current.id);
      if (!second) steps.shift(); // nothing after it in its library
      const found = await first(list, steps, !review, current.id);
      const one = found?.page.piles.find((other) => other.id !== current.id);
      later = found && { index: found.index, after: found.after, pile: one };
    }
    const before = sum("piles", list.slice(0, hit.index));
    const others = sum("piles", list) - list[hit.index].piles;
    return {
      place: { library: list[hit.index].id, after: hit.after },
      pile: { pile: current, place: before + current.place, total: others + hit.page.total },
      next: later && { ...later, library: list[later.index].id },
    };
  }

  /** Shows the pile at `target`. `again`: the same place, after the libraries changed. */
  async function load(target, { exact = false, again = false, from = null } = {}) {
    turn += 1;
    const mine = turn;
    let found;
    try {
      found = await find(target, exact);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (mine !== turn || closed) return;
      state = "problem";
      failure = error;
      draw();
      return;
    }
    if (mine !== turn || closed) return;
    const before = pile;
    if (!found) {
      pile = null;
      next = null;
      state = emptyState();
      draw();
      return;
    }
    ({ place, pile, next } = found);
    if (from) history.push(from); // only once the pile it leads from is really left
    state = "pile";
    const same = before?.pile.id === pile.pile.id;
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
    if (moving || !next) return;
    const from = { library: place.library, after: pile.pile.id - 1, id: pile.pile.id };
    move({ library: next.library, after: next.after }, { from });
  }

  function back() {
    if (moving || !history.length) return;
    move(history.pop(), { exact: true });
  }

  function goThroughAgain() {
    review = true;
    history.length = 0;
    return load(null);
  }

  function choose(id) {
    shown = id;
    draw();
    lookCloser(id);
  }

  // --- The photo on show -----------------------------------------------------------------

  function lookCloser(id) {
    loadDetails(id);
    loadPreview(id);
  }

  async function loadDetails(id) {
    if (details.has(id)) return;
    details.set(id, null);
    try {
      details.set(id, await get(`/api/photos/${id}`, LIMIT));
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      details.delete(id); // the next time it is on show
      return;
    }
    if (!closed && shown === id) draw();
  }

  /** B6: the thumbnail at once, the preview once it is there. */
  function bigPicture(photo) {
    if (big?.id !== photo.id) {
      const img = el("img", { onerror: () => (img.hidden = true) });
      if (previews.get(photo.id)?.state === "shown") img.src = previewUrl(photo.id);
      else if (photo.has_thumb) img.src = thumbUrl(photo.id);
      else img.hidden = true;
      big = { id: photo.id, img };
    }
    big.img.alt = cards.altText(photo, pile.pile.pick_photo_id);
    return big.img;
  }

  function loadPreview(id) {
    if (previews.has(id)) return;
    const entry = { state: "loading", tries: 0, message: null, there: false };
    previews.set(id, entry);
    attempt(id, entry);
  }

  function attempt(id, entry) {
    if (closed || previews.get(id) !== entry) return; // left behind by a new scan
    entry.tries += 1;
    const probe = new Image();
    probe.onload = () => {
      entry.state = "shown";
      if (big?.id !== id) return;
      big.img.src = previewUrl(id);
      big.img.hidden = false;
    };
    probe.onerror = () => why(id, entry);
    probe.src = previewUrl(id);
  }

  /** A picture says nothing of why it failed: the same request does. */
  async function why(id, entry) {
    try {
      await get(previewUrl(id), LIMIT);
      entry.state = "failed"; // an answer, but no picture
      return;
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (closed) return;
      // A picture now (status 200): it may have come between the two requests, so it is asked
      // for once more. Twice is a picture the browser can't show; asking again won't help.
      const busy = error.status === 503 && error.code === "busy_pictures";
      const there = error.status === 200 && !entry.there;
      if (error.status === 200) entry.there = true;
      if (there) {
        attempt(id, entry);
      } else if (busy && entry.tries < TRIES) {
        const timer = setTimeout(() => {
          timers.delete(timer);
          attempt(id, entry);
        }, AGAIN);
        timers.add(timer);
      } else {
        entry.state = "failed";
        if (error.status === 422) {
          entry.message = error.message;
          if (shown === id) draw();
        }
      }
    }
  }

  // --- Drawing ---------------------------------------------------------------------------

  function draw() {
    if (closed) return;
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
    return [
      cards.photoCard({
        photo,
        pick: current.pick_photo_id,
        picture: bigPicture(photo),
        message: previews.get(shown)?.message,
      }),
      cards.titleCard({
        place: at,
        total,
        words: cards.pileWords(current, thisYear),
        onBack: history.length > 0 && back,
        onNext: next && nextPile,
      }),
      shotsCard(current),
      cards.decideCard(),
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
      cards.aboutCard(details.get(shown) ?? photo),
      cards.upNextCard(next?.pile),
    ];
  }

  /**
   * The same card while the pile and its marks and notes are the same, so the shots stay where
   * they were scrolled to and keep the pointer: only which one is on show changes.
   */
  function shotsCard(current) {
    const look = current.photos.map(({ id, mark, note, has_thumb }) => [id, mark, note, has_thumb]);
    const key = JSON.stringify([current.id, look]);
    if (shotsKept?.key !== key) {
      shotsKept = { key, card: cards.shotsCard({ pile: current, shown, onChoose: choose }) };
    }
    for (const button of shotsKept.card.querySelectorAll(".pile-shot")) {
      button.setAttribute("aria-pressed", String(button.id === `shot-${shown}`));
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
    return cards.stateCard({
      title: "Every pile is decided",
      text: `${decided} ${cards.REASSURE}`,
      action: again,
    });
  }
  return { update, close };
}
