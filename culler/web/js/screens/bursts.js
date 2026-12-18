// The Bursts screen: one pile at a time. The bursts and lookalikes of every sorted library are
// one list, the libraries in the order they were added, their piles in id order (B3). Each
// request asks for the pile on screen and the one after it, no more.

import { ApiError, get, LIMIT, post } from "../api.js";
import { el } from "../dom.js";
import { progressCard } from "../hill.js";
import { onKeys } from "../keys.js";
import { announce } from "../live.js";
import { fitFrame, hasSharpAreas, sharpAreas } from "../sharp.js";
import { count, number } from "../text.js";
import { toast } from "../ui.js";
import * as cards from "./pile_cards.js";
import { problem } from "./problem.js";

const AGAIN = 1000; // ms, before a preview that was refused as busy is asked for again (B6)
const TRIES = 10; // times a preview is asked for, at most
const PHOTO_GONE = "This photo isn't here any more.";
const NO_SHARP_AREAS = "Culler has no sharp areas for this photo.";

const thumbUrl = (id) => `/api/photos/${id}/thumb`;
const previewUrl = (id) => `/api/photos/${id}/preview`;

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
  const history = []; // {library, after, id} of the piles shown before, in this visit
  let pile = null; // on screen: {pile, place, total}, `place` counted over every library
  let next = null; // {pile, library, after}, or null if there is no other pile
  let shown = null; // the id of the photo on the big card
  let sharp = false; // sharp areas are on (B9); stays as set while the screen is open
  let review = false; // going through every pile, decided or not, since "Go through them again"
  let state = null; // "pile", "not known", "none", "done" or "problem"; null until loaded
  let failure = null; // the ApiError of "problem"
  let turn = 0; // counts loads: only the last one counts
  let loaded = 0; // the turn of the last load that ended: below `turn`, one is under way
  let moving = false; // Back or Next pile is under way
  let deciding = null; // the id of the decide button whose action runs, by button or by key
  let slid = null; // performance.now() when the pile on screen began to slide in
  let marked = null; // {id, at}: the photo marked last, and when (performance.now())
  let durations = null; // the motion tokens in ms, read once per drawing
  let closed = false;
  let big = null; // {id, img}: the big picture, kept while the same photo is on show
  let shotsKept = null; // {key, card}: the shots card, kept while the pile looks the same
  let areas = null; // {id, tiles, node, stop}: the sharp areas on the big picture, while on
  const details = new Map(); // photo id -> GET /api/photos/{id}, as last answered
  const asking = new Set(); // photo ids whose details are on their way
  const stale = new Set(); // photo ids whose details are from before the last new scan
  const unread = new Set(); // photo ids whose details couldn't be had, the last time
  let scans = 0; // counts new scans: details asked for before one are stale when they come
  // photo id -> {state: "loading" | "shown" | "failed", tries, message, there}
  const previews = new Map();
  const timers = new Set();
  const stopKeys = onKeys({ p: keepShown, x: setShownAside, a: keepOurPick, s: toggleSharp });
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
    // Shown until new ones come, so that sharp areas that are on don't blink (lookCloser).
    scans += 1;
    for (const id of details.keys()) stale.add(id);
    previews.clear(); // a file that couldn't be read may have been put right
    if (before === null) load(null);
    else load(place, { again: true });
  }

  function close() {
    closed = true;
    stopKeys();
    areas?.stop();
    areas = null;
    timers.forEach(clearTimeout);
    timers.clear();
  }

  // --- Finding piles ---------------------------------------------------------------------

  const sum = (name, of = libs) => of.reduce((total, library) => total + library[name], 0);

  /** From the start of the library when `after` is 0: the server takes only ids there. */
  function ask(library, after, leftOnly) {
    const query = `left_only=${leftOnly}${after > 0 ? `&after=${after}` : ""}&limit=2`;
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

  /**
   * Shows the pile at `target`. `again`: the same place, after the libraries changed. `from`:
   * the pile to go Back to once another one is on screen. `slide`: it slides in.
   */
  async function load(target, { exact = false, again = false, from = null, slide = false } = {}) {
    turn += 1;
    const mine = turn;
    let found;
    try {
      found = await find(target, exact);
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
    ({ place, pile, next } = found);
    // Only once the pile it leads from is really left.
    if (from && from.id !== pile.pile.id) history.push(from);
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
    if (moving || deciding || !next) return;
    const from = { library: place.library, after: pile.pile.id - 1, id: pile.pile.id };
    move({ library: next.library, after: next.after }, { from });
  }

  function back() {
    if (moving || deciding || !history.length) return;
    move(history.pop(), { exact: true });
  }

  function goThroughAgain() {
    review = true;
    history.length = 0;
    return load(null);
  }

  /** B9: on or off for every shot and pile while the screen is open. S does this. */
  function toggleSharp() {
    if (closed || state !== "pile" || noSharpAreas(shown)) return;
    sharp = !sharp;
    draw();
  }

  /** Known to have none, or they couldn't be had. Until GET /api/photos/{id} has answered,
   * that isn't known. */
  function noSharpAreas(id) {
    if (unread.has(id)) return true;
    const photo = details.get(id);
    return Boolean(photo) && !hasSharpAreas(photo.sharp_tiles);
  }

  /** The grid on the big picture, kept while the same photo is on show. Null while off. */
  function sharpOverlay(id) {
    const tiles = details.get(id)?.sharp_tiles;
    if (!sharp || !hasSharpAreas(tiles)) {
      areas?.stop();
      areas = null;
      return null;
    }
    if (areas?.id !== id || areas.tiles !== tiles) {
      areas?.stop();
      const node = sharpAreas(tiles);
      areas = { id, tiles, node, stop: fitFrame(node, big.img) };
    }
    return areas.node;
  }

  function choose(id) {
    shown = id;
    draw();
    lookCloser(id);
  }

  // --- Deciding: marks only, nothing moves on disk -----------------------------------------

  /** B5: the shot on show is kept, and the next one without a mark is shown. P does this. */
  function keepShown() {
    return decide("keep-one", () => markShown("keep"));
  }

  /** The shot on show is set aside, and the next one without a mark is shown. X does this. */
  function setShownAside() {
    return decide("set-aside-one", () => markShown("set_aside"));
  }

  /** Our pick is kept and the rest set aside, then the next pile slides in. A does this. */
  function keepOurPick() {
    return decide("keep-pick", keepPick);
  }

  /**
   * One decision at a time, whether by button or by key (U10), and only for the pile on screen:
   * not while another pile is on its way (B11). What is refused shows as a toast.
   */
  async function decide(id, action) {
    if (deciding || moving || closed || state !== "pile") return;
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
   * True if the pile on screen may be older than the mark just made: another one came while it
   * was made, or one is still on its way, asked for before. A new scan does that (update()).
   */
  const overtaken = (at) => pile !== at || loaded !== turn;

  async function markShown(mark) {
    const at = pile;
    const id = shown;
    const photo = at.pile.photos.find((one) => one.id === id);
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
    toast(`${mark === "keep" ? "Kept" : "Set aside"} ${cards.stem(photo.name)}`);
    if (overtaken(at)) {
      // Asked for again now, it has the mark: whatever was asked for before is left behind.
      await load(place, { again: true });
      if (closed || state !== "pile") return;
      marked = { id, at: performance.now() };
      if (shown === id) shown = nextWithoutMark(pile.pile.photos, id);
      draw();
      lookCloser(shown);
      return;
    }
    const photos = at.pile.photos.map((one) => (one.id === id ? { ...one, mark } : one));
    pile = { ...at, pile: { ...at.pile, photos } };
    marked = { id, at: performance.now() };
    if (shown === id) shown = nextWithoutMark(photos, id);
    draw();
    lookCloser(shown);
  }

  /** The first shot after `id` without a mark, round again from the first; else `id`. */
  function nextWithoutMark(photos, id) {
    const from = photos.findIndex((one) => one.id === id);
    const order = [...photos.slice(from + 1), ...photos.slice(0, from)];
    return order.find((one) => one.mark === "none")?.id ?? id;
  }

  async function keepPick() {
    const at = pile;
    const current = at.pile;
    const from = { library: place.library, after: current.id - 1, id: current.id };
    const target = next ? { library: next.library, after: next.after } : place;
    let result;
    try {
      result = await post(`/api/piles/${current.id}/keep-pick`, {
        pick_photo_id: current.pick_photo_id,
        photo_ids: current.photos.map((one) => one.id),
      });
    } catch (error) {
      // Regrouped since it was loaded (Review Focus 1): nothing was marked. Look again.
      if (!(error instanceof ApiError && error.code === "pile_changed") || closed) throw error;
      toast(error.message);
      changed();
      await load(place, { again: true });
      return;
    }
    if (closed) return;
    changed();
    const words = keptWords(current, result);
    if (words) toast(words);
    // On to the pile that was next when the user decided, even if this one was loaded again
    // meanwhile: this load comes last, so it is the one shown.
    moving = true;
    try {
      await load(target, { from, slide: true });
    } finally {
      moving = false;
    }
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
    loadDetails(id);
    loadPreview(id);
  }

  /** Asked for when the photo comes on show, unless they are there and not stale. What was
   * there stays until the answer comes. If they can't be had, they are asked for again the next
   * time it is on show, and meanwhile it has no sharp areas (B9). */
  async function loadDetails(id) {
    if (asking.has(id) || (details.has(id) && !stale.has(id))) return;
    asking.add(id);
    const scan = scans;
    let photo;
    try {
      photo = await get(`/api/photos/${id}`, LIMIT);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      asking.delete(id);
      details.delete(id);
      stale.delete(id);
      unread.add(id);
      if (!closed && shown === id) draw();
      return;
    }
    asking.delete(id);
    details.set(id, photo);
    unread.delete(id);
    if (scan === scans) stale.delete(id);
    if (closed || shown !== id) return;
    draw();
    if (stale.has(id)) loadDetails(id); // a new scan came while it was on its way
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
    durations = null; // read again: less motion may have been asked for since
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
    const none = noSharpAreas(shown);
    const picture = bigPicture(photo);
    const photoCard = cards.photoCard({
      photo,
      pick: current.pick_photo_id,
      picture,
      overlay: sharpOverlay(shown),
      message: previews.get(shown)?.message,
      more: none && NO_SHARP_AREAS,
      tools: [cards.sharpButton({ on: sharp && !none, off: none, onToggle: toggleSharp })],
    });
    const pill = photoCard.querySelector(".pill-mark");
    if (pill) inMotion(pill, "just-marked", marked?.id === shown ? marked.at : null, "--t-mark");
    const pileOnly = [
      photoCard,
      cards.titleCard({
        place: at,
        total,
        words: cards.pileWords(current, thisYear),
        onBack: history.length > 0 && back,
        onNext: next && nextPile,
      }),
      shotsCard(current),
      cards.aboutCard(details.get(shown) ?? photo),
      cards.upNextCard(next?.pile),
    ];
    for (const card of pileOnly) inMotion(card, "slide-in", slid, "--t-next");
    const [, title, shots, about, upNext] = pileOnly;
    return [
      photoCard,
      title,
      shots,
      cards.decideCard({
        keepPick: keepOurPick,
        keep: keepShown,
        setAside: setShownAside,
        busy: deciding,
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
   * Motion that began at `since` (performance.now(), or null) and lasts the duration token
   * `token`, as `look` on `node`. It goes on from where it was however often the screen is
   * drawn meanwhile, because an element put back on the page starts its animation again. With
   * less motion asked for, the token is 0 and nothing moves.
   */
  function inMotion(node, look, since, token) {
    const took = since === null ? Infinity : performance.now() - since;
    if (!durations) {
      const style = getComputedStyle(document.documentElement);
      const ms = (name) => Number.parseFloat(style.getPropertyValue(name));
      durations = { "--t-mark": ms("--t-mark"), "--t-next": ms("--t-next") };
    }
    const on = took < durations[token];
    node.classList.toggle(look, on);
    if (on) node.style.setProperty("--since", `${-Math.round(took)}ms`);
    else node.style.removeProperty("--since");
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
      const fresh = marked && button.id === `shot-${marked.id}`;
      if (fresh || button.classList.contains("just-marked")) {
        inMotion(button, "just-marked", fresh ? marked.at : null, "--t-mark");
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
    return cards.stateCard({
      title: "Every pile is decided",
      text: `${decided} ${cards.REASSURE}`,
      action: again,
    });
  }
  return { update, close };
}
