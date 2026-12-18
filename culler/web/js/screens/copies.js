// The Copies screen: one set of copies at a time. The sets of every sorted library are one list,
// the libraries in the order they were added, their sets in id order (C4). Each request asks
// for the set on screen and the one after it, no more. Deciding makes marks only: nothing moves
// on disk.

import { ApiError, post } from "../api.js";
import { el } from "../dom.js";
import { onKeys } from "../keys.js";
import { announce } from "../live.js";
import { openMotion } from "../motion.js";
import { openPreviews } from "../previews.js";
import { count, number } from "../text.js";
import { toast } from "../ui.js";
import { openWalk } from "../walk.js";
import * as copyCards from "./copy_cards.js";
import * as cards from "./pile_cards.js";
import { problem } from "./problem.js";

const LABELS = { primary: "Keep this copy, set the others aside" };
const PHOTO_GONE = "This photo isn't here any more.";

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
  let deciding = null; // the id of the decide button whose action runs, by button or by key
  let slid = null; // performance.now() when the set on screen began to slide in
  let marked = null; // {id, at}: the copy marked last, and when (performance.now())
  let closed = false;
  const moves = openMotion(); // a mark animates in, the next one slides in
  // The big picture (B6). A file that can't be read says why, if it is on show.
  const previews = openPreviews({ onMessage: (id) => shown === id && draw() });
  const walk = openWalk({ list: "sets", libraries: () => libs });
  const stopKeys = onKeys({ p: keepShown, x: setShownAside, a: keepThisCopy });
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
    if (moving || deciding || !next) return;
    const { from, to } = walk.next();
    move(to, { from });
  }

  function back() {
    if (moving || deciding || !walk.history.length) return;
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

  // --- Deciding: marks only, nothing moves on disk -----------------------------------------

  /** C7: the copy on show is kept, and the next one without a mark is shown. P does this. */
  function keepShown() {
    return decide("keep-one", () => markShown("keep"));
  }

  /** The copy on show is set aside, and the next one without a mark is shown. X does this. */
  function setShownAside() {
    return decide("set-aside-one", () => markShown("set_aside"));
  }

  /** The copy on show is kept and the others set aside, then the next set slides in. A does
   * this. */
  function keepThisCopy() {
    return decide("keep-pick", keepCopy);
  }

  /**
   * One decision at a time, whether by button or by key (U10), and only for the set on screen:
   * not while another set is on its way. What is refused shows as a toast.
   */
  async function decide(id, action) {
    if (deciding || moving || closed || state !== "set") return;
    deciding = id;
    setBusy(id, "true");
    try {
      await action();
    } catch (error) {
      if (!(error instanceof ApiError)) throw error; // a mistake in Culler: to the console
      if (!closed) toast(error.message);
    } finally {
      deciding = null;
      setBusy(id, null);
    }
  }

  function setBusy(id, value) {
    const button = document.getElementById(id);
    if (button) button.ariaDisabled = value;
  }

  /**
   * True if the set on screen may be older than the mark just made: another one came while it
   * was made, or one is still on its way, asked for before. A new scan does that (update()).
   */
  const overtaken = (at) => current !== at || loaded !== turn;

  /** "the copy in 2024/Wedding": copies are told apart by their folder (Review Focus 1). */
  const theCopy = (photo, library) => `the copy in ${copyCards.folderOf(photo, nameOf(library))}`;

  async function markShown(mark) {
    const at = current;
    const id = shown;
    const photo = at.set.photos.find((one) => one.id === id);
    try {
      await post("/api/photos/mark", { photo_ids: [id], mark });
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404) || closed) throw error;
      toast(PHOTO_GONE);
      changed();
      await load(place, { again: true });
      return;
    }
    if (closed) return;
    changed();
    toast(`${mark === "keep" ? "Kept" : "Set aside"} ${theCopy(photo, at.library)}`);
    if (overtaken(at)) {
      // Asked for again now, it has the mark: whatever was asked for before is left behind.
      await load(place, { again: true });
      if (closed || state !== "set") return;
      marked = { id, at: performance.now() };
      if (shown === id) shown = nextWithoutMark(current.set.photos, id);
      draw();
      loadPreview(shown);
      return;
    }
    const photos = at.set.photos.map((one) => (one.id === id ? { ...one, mark } : one));
    current = { ...at, set: { ...at.set, photos } };
    marked = { id, at: performance.now() };
    if (shown === id) shown = nextWithoutMark(photos, id);
    draw();
    loadPreview(shown);
  }

  /** The first copy after `id` without a mark, round again from the first; else `id`. */
  function nextWithoutMark(photos, id) {
    const from = photos.findIndex((one) => one.id === id);
    const order = [...photos.slice(from + 1), ...photos.slice(0, from)];
    return order.find((one) => one.mark === "none")?.id ?? id;
  }

  async function keepCopy() {
    const at = current;
    const { set } = at;
    const photo = set.photos.find((one) => one.id === shown);
    const { from, to } = walk.next();
    const target = to ?? place;
    let result;
    try {
      result = await post(`/api/copy-sets/${set.id}/keep`, {
        photo_id: photo.id,
        photo_ids: set.photos.map((one) => one.id),
      });
    } catch (error) {
      // Changed since it was loaded (Review Focus 2): nothing was marked. Look again.
      if (!(error instanceof ApiError && error.code === "copies_changed") || closed) throw error;
      toast(error.message);
      changed();
      await load(place, { again: true });
      return;
    }
    if (closed) return;
    changed();
    const words = keptWords(photo, at.library, result);
    if (words) toast(words);
    // On to the set that was next when the user decided, even if this one was loaded again
    // meanwhile: this load comes last, so it is the one shown.
    moving = true;
    try {
      await load(target, { from, slide: true });
    } finally {
      moving = false;
    }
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

  // --- Drawing ---------------------------------------------------------------------------

  function draw() {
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
        busy: deciding,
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
    return cards.stateCard({
      title: "Every copy is decided",
      text: `${decided} ${cards.REASSURE}`,
      action: again,
    });
  }

  return { update, close };
}
