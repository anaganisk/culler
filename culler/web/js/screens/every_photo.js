// The Every photo screen (C8, sketches H, I and J) and Keepers (S9, sketches W and X): one
// library at a time, a page of 120 photos in the server's order (time taken, then id; photos
// without a time last), the selected photo, and filters. Keepers is the same grid with only the
// kept photos, no Show filter, and a note beside the filters. The screen never holds more than
// one page (C9): it keeps the cursors of the pages before, not their photos. Marks only:
// nothing moves on disk.

import { ApiError, get, LIMIT } from "../api.js";
import { openDeciding } from "../deciding.js";
import { el } from "../dom.js";
import { onKeys } from "../keys.js";
import { announce } from "../live.js";
import { openMotion } from "../motion.js";
import { openPreviews } from "../previews.js";
import { drawWhenFree } from "../shell.js";
import { count, number } from "../text.js";
import { toast } from "../ui.js";
import { openViewer } from "../viewer.js";
import { pager, pageWords, paintTile, photoTile } from "./grid_cards.js";
import * as cards from "./pile_cards.js";
import { problem } from "./problem.js";

const PAGE = 120; // photos a page
const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];
/** The Show filter: [show, its words]. */
const SHOWS = [
  ["all", "Everything"],
  ["keep", "Kept"],
  ["set_aside", "Set aside"],
  ["none", "No mark yet"],
];
const NOTHING = "No photos match these filters.";
const NONE = "No photos found.";
const CHOOSE = "Choose a photo to see it here.";
const REST = 200; // ms without an arrow before the photo moved to is looked at closer (K7)
const ARROWS = ["arrowleft", "arrowright", "arrowup", "arrowdown"];

/**
 * What tells Every photo and Keepers apart. `title`: the heading. `show`: the mark every
 * request asks for, without a Show filter; null for that filter. `countOf(library)`: the
 * photos on the nav pill. `empty()`: what the grid card says with no photo and no filter.
 * `note()`: a card beside the filters, or null.
 */
const EVERY_PHOTO = {
  title: "Every photo",
  show: null,
  countOf: (library) => library.photos,
  empty: () => [el("p", { class: "note nothing" }, NONE)],
  note: () => null,
};

const KEEPERS = {
  title: "Keepers",
  show: "keep",
  countOf: (library) => library.keep,
  // Sketch X.
  empty: () => [
    el("p", { class: "note nothing" }, "No photos kept yet."),
    el("p", { class: "note" }, "Photos you keep on Bursts, Copies, Soft or Every photo come here."),
    el("a", { class: "plain-link", href: "#/bursts" }, "Go through bursts"),
  ],
  note: () =>
    el(
      "section",
      { class: "card span-5 full lightroom-note" },
      el("h2", {}, "Using Lightroom or another editor?"),
      el(
        "p",
        {},
        "Culler keeps your marks in its own catalog for now. Lightroom, Capture One and " +
          "darktable can't see them until Culler writes XMP files, which comes in a later " +
          "version.",
      ),
    ),
};

/** "2024-06" -> "June 2024" */
function monthName(month) {
  const [year, n] = month.split("-");
  return `${MONTHS[Number(n) - 1]} ${year}`;
}

/** The Stars filter's words for `stars` (sketch AC): "5 stars", "4 stars or more", … */
function starsChoice(stars) {
  if (stars === 0) return "No stars";
  if (stars === 5) return "5 stars";
  return `${cards.starWords(stars)} or more`;
}

/** ["kept", "4 stars"]: the user's mark and stars, in words. */
function states(photo) {
  const mark = { keep: "kept", set_aside: "set aside" }[photo.mark];
  return [mark, cards.starWords(photo.rating)].filter(Boolean);
}

/** "DSCF2042.JPG, kept, 4 stars": the selected photo's picture, in words. */
function altOf(photo) {
  return [photo.name, ...states(photo)].join(", ");
}

/** Every photo: every photo of the library shown, with the Show filter. */
export function openEveryPhoto(options) {
  return openPhotoGrid({ ...options, view: EVERY_PHOTO });
}

/** Keepers: the kept photos of the library shown (S9, S10). */
export function openKeepers(options) {
  return openPhotoGrid({ ...options, view: KEEPERS });
}

/**
 * Opens the screen, as openBursts does. `render(cards)` puts cards on it. `update({libraries,
 * job})` gives it the libraries as libraries.js has them: the page on screen is loaded again
 * only when the library shown was looked through since. `close()` stops its keys and timers;
 * nothing is drawn after it. `showKeys(on)`: whether P and X have something to do, only with a
 * photo selected. `changed()` is called after each mark, so that the counts are loaded again.
 * `showCount(text)` puts "52,310 photos", those of the library shown, on the nav pill.
 * `view`: Every photo's or Keepers' (above).
 */
export function openPhotoGrid({
  render,
  showKeys = () => {},
  changed = () => {},
  showCount = () => {},
  view,
}) {
  let all = []; // every library
  let library = null; // the id of the one shown
  let seen = null; // its id and last scan, when its page was loaded: a new scan loads it again
  let named = null; // the libraries' ids and names, as the cards show them
  // null: any; "": none. `stars`: 0 none, 1 to 5 at least that many.
  let filters = { month: null, camera: null, stars: null, show: view.show ?? "all" };
  let found = null; // GET /photo-filters for the library shown, once it is there
  let cursors = [null]; // the `after` of every page up to the one on screen; null for the first
  let page = null; // on screen: {photos, next, total}, the same object until it changes
  let selected = null; // the id of the selected photo, or null
  let state = null; // "page" or "problem"; null until loaded
  let failure = null; // the ApiError of "problem"
  let turn = 0; // counts loads: only the last one counts
  let loaded = 0; // the turn of the last load that ended: below `turn`, one is under way
  let tileList = null; // the tiles of the page on screen, kept while it is (they change in place)
  let tiles = new Map(); // photo id -> its tile's list item
  let marked = null; // {id, at}: the photo marked last, and when (performance.now())
  let closed = false;
  let resting = 0; // the timer of an arrow's rest (K7)
  const details = new Map(); // photo id -> GET /api/photos/{id}, for B7's files
  const asking = new Set(); // photo ids whose details are on their way
  let scans = 0; // counts new scans and libraries: details asked for before one are left behind
  let counted = null; // Keepers: the library's kept photos when its filters were asked for
  let filterTurn = 0; // counts filter requests: only the last one counts
  let filtersKept = null; // {key, card}: the filters card, kept while its choices are the same
  const note = view.note(); // made once: it never changes
  const moves = openMotion(); // a mark animates in
  const previews = openPreviews({ onMessage: (id) => selected === id && draw() });
  // One mark at a time, for the selected photo, by button or key (U10).
  const decisions = openDeciding({
    closed: () => closed,
    moving: () => loaded !== turn,
    showing: () => state === "page" && selected !== null,
    item: () => page,
    photos: (item) => item.photos,
    setPhotos: (item, photos) => (page = { ...item, photos }),
    shown: () => selected,
    show: () => {}, // the selection stays on the photo just marked (Review Focus 5)
    marked: (id) => (marked = { id, at: performance.now() }),
    settled: () => loaded === turn,
    reload: () => load({ again: true }),
    redraw: draw,
    changed,
  });
  const stopKeys = onKeys(
    {
      p: keep,
      x: setAside,
      u: clearShown,
      ...cards.starKeys(rateShown),
      space: fullScreenSelected,
      arrowleft: () => step(-1),
      arrowright: () => step(1),
      arrowup: () => stepRow(-1),
      arrowdown: () => stepRow(1),
    },
    { repeat: ARROWS },
  );

  render([el("h1", { class: "visually-hidden" }, view.title)]);

  function update({ libraries }) {
    all = libraries ?? [];
    if (!all.some((one) => one.id === library)) {
      library = all[0]?.id ?? null;
      found = null; // the months and cameras of the library that has gone
      filters = { ...filters, month: null, camera: null };
      cursors = [null];
    }
    const shown = all.find((one) => one.id === library);
    showCount(shown ? count(view.countOf(shown), "photo") : null);
    if (!shown) return;
    const names = JSON.stringify(all.map(({ id, name }) => [id, name]));
    const newNames = names !== named;
    named = names;
    const now = JSON.stringify([shown.id, shown.last_scan]);
    if (now === seen) {
      // Keepers' filters count kept photos only, so a mark changes them; Every photo's don't.
      if (view.show && view.countOf(shown) !== counted) loadFilters();
      if (state && newNames) draw();
      return;
    }
    const again = seen !== null && JSON.parse(seen)[0] === shown.id;
    seen = now;
    scans += 1;
    details.clear(); // a new scan may have changed them
    previews.clear(); // a file that couldn't be read may have been put right
    loadFilters();
    load({ again });
  }

  function close() {
    closed = true;
    stopKeys();
    clearTimeout(resting);
    previews.close();
  }

  // --- Loading -----------------------------------------------------------------------------

  /** The page at the last cursor, with the filters. */
  function address() {
    const query = new URLSearchParams();
    if (filters.show !== "all") query.set("show", filters.show);
    if (filters.month !== null) query.set("month", filters.month);
    if (filters.camera !== null) query.set("camera", filters.camera);
    if (filters.stars !== null) query.set("stars", filters.stars);
    if (cursors.at(-1) !== null) query.set("after", cursors.at(-1));
    query.set("limit", PAGE);
    return `/api/libraries/${library}/photos?${query}`;
  }

  /**
   * Shows the page at the last cursor. `again`: the same page, after a scan or a mark, where
   * the list was scrolled to. `said(page)`: what is announced once it is there. A cursor that
   * has left the library, or a page that is now empty, goes back to page 1 (Review Focus 3).
   */
  async function load({ again = false, said = null } = {}) {
    turn += 1;
    const mine = turn;
    let answer;
    try {
      answer = await get(address(), LIMIT);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (mine !== turn || closed) return;
      if (error.status === 404 && cursors.length > 1) {
        cursors = [null];
        await load({ said });
        return;
      }
      loaded = mine;
      state = "problem";
      failure = error;
      draw();
      return;
    }
    if (mine !== turn || closed) return;
    if (!answer.photos.length && cursors.length > 1) {
      cursors = [null];
      await load({ said });
      return;
    }
    loaded = mine;
    page = answer;
    state = "page";
    if (!page.photos.some((photo) => photo.id === selected)) selected = page.photos[0]?.id ?? null;
    const top = again ? (tileList?.scrollTop ?? 0) : 0;
    tileList = makeTiles(page.photos);
    draw();
    tileList.scrollTop = top;
    if (said) announce(said(page));
    if (selected !== null) lookCloser(selected);
  }

  /** The months and cameras of the library shown. Without them, the filters offer "Any". */
  async function loadFilters() {
    filterTurn += 1;
    const mine = filterTurn;
    const shown = all.find((one) => one.id === library);
    counted = shown ? view.countOf(shown) : null;
    let answer;
    try {
      const only = view.show ? `?show=${view.show}` : "";
      answer = await get(`/api/libraries/${library}/photo-filters${only}`, LIMIT);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (!closed && mine === filterTurn) toast(error.message);
      return;
    }
    if (closed || mine !== filterTurn) return; // another library, scan or mark since
    found = answer;
    if (state === "page") draw();
  }

  function retry() {
    loadFilters();
    return load({ again: true });
  }

  /** The first and last photo of the page on screen, and how many there are. */
  function pagePlace() {
    const first = (cursors.length - 1) * PAGE + 1;
    return { first, last: first + page.photos.length - 1, total: page.total };
  }

  /** "Photos 121–240 of 52,310" */
  const countLine = () => pageWords(pagePlace());

  // --- Moving: pages, filters, libraries ---------------------------------------------------

  const settled = () => loaded === turn && !decisions.busy();

  function nextPage() {
    if (!settled() || page.next === null) return;
    cursors = [...cursors, page.next];
    load({ said: countLine });
  }

  function previousPage() {
    if (!settled() || cursors.length < 2) return;
    cursors = cursors.slice(0, -1);
    load({ said: countLine });
  }

  /** A changed filter starts again at page 1, and says how many photos there are (C8). */
  function filter(change) {
    filters = { ...filters, ...change };
    cursors = [null];
    load({ said: (answer) => count(answer.total, "photo") });
  }

  /** Another library: its own months and cameras, so those filters are "Any" again. */
  function chooseLibrary(id) {
    const chosen = all.find((one) => one.id === id);
    if (!chosen || id === library) return;
    library = id;
    seen = JSON.stringify([chosen.id, chosen.last_scan]);
    found = null;
    scans += 1;
    details.clear();
    showCount(count(view.countOf(chosen), "photo"));
    loadFilters();
    filter({ month: null, camera: null });
  }

  // --- The selected photo ------------------------------------------------------------------

  function choose(id) {
    selected = id;
    draw();
    lookCloser(id);
  }

  function lookCloser(id) {
    loadDetails(id);
    previews.load(id);
  }

  /** K8: the photo before (-1) or after (1) on the page. ← and → do this. */
  function step(direction) {
    moveBy(direction);
  }

  /** K8: the photo a row up (-1) or down (1), the row as the tiles are laid out. ↑ and ↓ do
   * this. */
  function stepRow(direction) {
    if (state !== "page" || !page.photos.length) return;
    const items = [...tileList.children];
    const row = items.filter((item) => item.offsetTop === items[0].offsetTop).length;
    moveBy(direction * Math.max(1, row));
  }

  /**
   * K7, K8: the photo `by` places on, on this page only: none before its first or after its
   * last, and no page turn. With none selected, the first. It is drawn at once with its
   * thumbnail; its preview and details are asked for once no arrow has come for REST ms, so a
   * held arrow asks for those of one photo. While a page loads or a mark is made, nothing.
   */
  function moveBy(by) {
    if (closed || state !== "page" || loaded !== turn || decisions.busy()) return;
    const photos = page.photos;
    const at = photos.findIndex((one) => one.id === selected);
    const to = at < 0 ? photos[0] : photos[at + by];
    if (!to) return;
    const followed = document.activeElement?.id === `tile-${selected}`;
    selected = to.id;
    draw();
    const place = `${number(photos.indexOf(to) + 1)} of ${number(photos.length)}`;
    arrived(`tile-${to.id}`, followed, `${altOf(to)}. ${place}.`);
    clearTimeout(resting);
    resting = setTimeout(() => !closed && selected === to.id && lookCloser(to.id), REST);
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
    button?.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
  }

  /** B7's files come with the photo on its own. Until then, or if it can't be had, the lines
   * are those the page has. An answer asked for before a new scan is left behind, and the
   * files are asked for again if the photo is still selected (as bursts.js does). */
  async function loadDetails(id) {
    if (asking.has(id) || details.has(id)) return;
    asking.add(id);
    const scan = scans;
    let answer;
    try {
      answer = await get(`/api/photos/${id}`, LIMIT);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      return;
    } finally {
      asking.delete(id);
    }
    if (closed) return;
    if (scan !== scans) {
      if (selected === id) loadDetails(id);
      return;
    }
    details.set(id, answer);
    if (selected === id) draw();
  }

  // --- Marking: marks only, nothing moves on disk ------------------------------------------

  /** "Kept DSCF2042", "Set aside DSCF2042" (B10). */
  const words = (photo, mark) =>
    `${mark === "keep" ? "Kept" : "Set aside"} ${cards.stem(photo.name)}`;

  /** The selected photo is kept. P does this. */
  function keep() {
    return decisions.decide("keep-one", () => decisions.markShown("keep", words));
  }

  /** The selected photo is set aside. X does this. */
  function setAside() {
    return decisions.decide("set-aside-one", () => decisions.markShown("set_aside", words));
  }

  /** K11: the selected photo has no mark again, and stays selected. U and Clear mark do this;
   * for a photo without a mark they do nothing and say nothing. */
  async function clearShown() {
    const photo = state === "page" ? page.photos.find((one) => one.id === selected) : null;
    if (!photo || photo.mark === "none") return;
    await decisions.decide("clear-mark", () =>
      decisions.markShown("none", cards.clearedWords, { stay: true }),
    );
    draw(); // Clear mark is off again, now that the photo has no mark
  }

  /** K12: `n` stars for the selected photo, none if it has `n` already. 1 to 5 do this. The
   * Stars filter's counts are asked for again (`filterTurn` leaves an older answer behind). */
  function rateShown(n) {
    return decisions.decide(`stars-${n}`, async () => {
      await decisions.rateShown(n, cards.starsSaid);
      if (!closed) loadFilters();
    });
  }

  // --- Drawing -----------------------------------------------------------------------------

  /** Draws the screen, once no control on it is held down (shell.js). */
  function draw() {
    drawWhenFree(drawNow);
  }

  function drawNow() {
    if (closed) return;
    moves.fresh(); // less motion may have been asked for since
    showKeys(state === "page" && selected !== null);
    if (state === "problem") {
      render(problem({ message: failure.message, onRetry: retry }));
    } else if (state === "page") {
      // The tiles go into the new grid card, off the page for a moment: where the list was
      // scrolled to and the tile with the focus are lost, unless they are put back.
      const top = tileList.scrollTop;
      const focused = tileList.contains(document.activeElement) ? document.activeElement : null;
      paintTiles();
      render([gridCard(), selectedCard(), filtersCard(), note].filter(Boolean));
      tileList.scrollTop = top;
      focused?.focus({ preventScroll: true });
    }
  }

  /** The tile of `photo` as it is now: the marks as in §7, named as shown (C11). */
  const tileLook = (photo) => ({ photo, pressed: photo.id === selected, extra: states(photo) });

  /** Sketch H's tiles (grid_cards.js). They are made once a page, and paintTiles gives them
   * their marks. */
  function makeTiles(photos) {
    tiles = new Map();
    const items = photos.map((photo) => {
      const item = photoTile({ ...tileLook(photo), onChoose: choose });
      tiles.set(photo.id, item);
      return item;
    });
    return el("ul", { class: "photo-tiles" }, ...items);
  }

  function paintTiles() {
    for (const photo of page.photos) {
      const item = tiles.get(photo.id);
      paintTile(item, tileLook(photo));
      const since = marked?.id === photo.id ? marked.at : null;
      moves.inMotion(item.firstElementChild, "just-marked", since, "--t-mark");
    }
  }

  const nameOf = (id) => all.find((one) => one.id === id)?.name ?? "";
  const isFiltered = () =>
    filters.month !== null ||
    filters.camera !== null ||
    filters.stars !== null ||
    filters.show !== (view.show ?? "all");

  function gridCard() {
    const head = el(
      "div",
      { class: "grid-head" },
      el("h1", {}, view.title),
      el("span", { class: "grid-library" }, nameOf(library)),
    );
    const look = "card span-7 rows-3 photo-grid";
    if (!page.photos.length) {
      const nothing = isFiltered() ? [el("p", { class: "note nothing" }, NOTHING)] : view.empty();
      return el("section", { class: look }, head, ...nothing);
    }
    return el(
      "section",
      { class: look },
      head,
      tileList,
      pager({
        ...pagePlace(),
        onPrevious: cursors.length > 1 && previousPage,
        onNext: page.next !== null && nextPage,
      }),
    );
  }

  /** Sketch I: the picture (never dimmed), the mark, the name and folder, B7, Keep, Set aside. */
  function selectedCard() {
    const heading = el("h2", { class: "visually-hidden" }, "Selected photo");
    const look = "card span-5 rows-3 full selected-photo";
    const photo = page.photos.find((one) => one.id === selected);
    if (!photo) {
      return el("section", { class: look }, heading, el("p", { class: "note" }, CHOOSE));
    }
    const alt = altOf(photo);
    const pill = cards.markPill(photo);
    const since = marked?.id === photo.id ? marked.at : null;
    if (pill) moves.inMotion(pill, "just-marked", since, "--t-mark");
    const message = previews.message(photo.id);
    const button = (id, kind, label, onclick) => {
      const busy = decisions.busy() === id ? "true" : null;
      return el("button", { class: kind, id, type: "button", onclick, ariaDisabled: busy }, label);
    };
    const open = () => fullScreen(photo);
    return el(
      "section",
      { class: look },
      heading,
      el(
        "div",
        { class: "photo-frame opens", onclick: open },
        previews.bigPicture(photo, alt),
        pill,
      ),
      el(
        "div",
        { class: "selected-text" },
        el(
          "div",
          { class: "selected-name-row" },
          el("p", { class: "selected-name" }, photo.name),
          cards.fullScreenButton(open),
        ),
        el("p", { class: "selected-folder" }, photo.folder || nameOf(library)),
        message && el("p", { class: "note" }, message),
      ),
      cards.aboutLines({ ...photo, files: details.get(photo.id)?.files }),
      cards.starsRow({
        rating: photo.rating,
        onRate: rateShown,
        onClear: clearShown,
        hasMark: photo.mark !== "none",
        busy: decisions.busy(),
      }),
      el(
        "div",
        { class: "decide-pair" },
        button("keep-one", "btn", "Keep", keep),
        button("set-aside-one", "btn btn-set-aside", "Set aside", setAside),
      ),
      el("p", { class: "reassure" }, cards.REASSURE),
    );
  }

  function selectedPhoto() {
    return state === "page" ? (page.photos.find((one) => one.id === selected) ?? null) : null;
  }

  /** K9: Space opens Full screen on the selected photo, as its "Full screen" pill does. With
   * none selected it is the page's own Space (false: keys.js lets it through). */
  function fullScreenSelected() {
    const photo = selectedPhoto();
    if (closed || !photo) return false;
    fullScreen(photo);
    return true;
  }

  /** F12: the selected photo alone, with its mark (F13). The screen behind stays as it is; the
   * keys decide there, and it follows the selection (K13). */
  function fullScreen(photo) {
    openViewer({
      ...gridView(photo),
      keys: {
        p: keep,
        x: setAside,
        u: clearShown,
        ...cards.starKeys(rateShown),
        arrowleft: () => step(-1),
        arrowright: () => step(1),
      },
      current: () => {
        const one = selectedPhoto();
        return one && gridView(one);
      },
    });
  }

  /** The selected photo as the viewer has it. */
  function gridView(photo) {
    const marks = { keep: "kept", set_aside: "set-aside" };
    return {
      photos: [photo],
      chosen: [photo.id],
      title: photo.name,
      captions: (one) => ({ text: "", kind: "note", mark: marks[one.mark] ?? null }),
      alt: altOf,
    };
  }

  /** Sketch J: a labelled select each. Library only with more than one. The card is made
   * again only when its choices change, so a list the user has open stays open while the
   * screen is drawn again for a mark, a preview or B7's files. */
  function filtersCard() {
    const fields = [
      all.length > 1 && [
        "library",
        "Library",
        all.map(({ id, name }) => [id, name]),
        library,
        chooseLibrary,
      ],
      ["when", "When", whenChoices(), filters.month, (month) => filter({ month })],
      ["camera", "Camera", cameraChoices(), filters.camera, (camera) => filter({ camera })],
      ["stars", "Stars", starsChoices(), filters.stars, (stars) => filter({ stars })],
      view.show === null && ["show", "Show", SHOWS, filters.show, (show) => filter({ show })],
    ].filter(Boolean);
    const key = JSON.stringify(fields.map(([name, , list, value]) => [name, list, value]));
    if (filtersKept?.key !== key) {
      const card = el(
        "section",
        { class: `card ${note ? "span-7" : "span-12"} filters` },
        el("h2", { class: "visually-hidden" }, "Filters"),
        el("div", { class: "filter-row" }, ...fields.map((one) => field(...one))),
      );
      filtersKept = { key, card };
    }
    return filtersKept.card;
  }

  /** [value, words] each; one chosen that the library no longer has stays, with 0 photos. */
  function choices(first, found, none, chosen, words) {
    const list = [first, ...found];
    if (none) list.push(none);
    if (chosen !== null && !list.some(([value]) => value === chosen)) list.push(words(chosen, 0));
    return list;
  }

  function whenChoices() {
    const words = (month, n) => [month, `${month ? monthName(month) : "No date"} (${number(n)})`];
    const months = (found?.months ?? []).map(({ month, count: n }) => words(month, n));
    const none = found?.no_time > 0 && words("", found.no_time);
    return choices([null, "Any time"], months, none, filters.month, words);
  }

  function cameraChoices() {
    const words = (camera, n) => [camera, `${camera || "Camera not known"} (${number(n)})`];
    const cameras = (found?.cameras ?? []).map(({ camera, count: n }) => words(camera, n));
    const none = found?.no_camera > 0 && words("", found.no_camera);
    return choices([null, "Any camera"], cameras, none, filters.camera, words);
  }

  /** Sketch AC: "5 stars", then "4 stars or more" down to "1 star or more", then "No stars",
   * each with its count. */
  function starsChoices() {
    const words = (stars, n) => [stars, `${starsChoice(stars)} (${number(n)})`];
    const counts = found?.ratings ?? [];
    const atLeast = (stars) =>
      counts.reduce((sum, { rating, count: n }) => (rating >= stars ? sum + n : sum), 0);
    const some = found ? [5, 4, 3, 2, 1].map((stars) => words(stars, atLeast(stars))) : [];
    const none = found && words(0, counts.find(({ rating }) => rating === 0)?.count ?? 0);
    return choices([null, "Any stars"], some, none, filters.stars, words);
  }

  /** A native select with its label above it. Keys typed in it are its own (keys.js). */
  function field(name, label, list, value, onChoose) {
    const id = `filter-${name}`;
    const select = el(
      "select",
      { id, onchange: () => onChoose(list[select.selectedIndex][0]) },
      ...list.map(([, words]) => el("option", {}, words)),
    );
    select.selectedIndex = Math.max(0, list.findIndex(([one]) => one === value));
    return el("div", { class: "filter" }, el("label", { htmlFor: id }, label), select);
  }

  return { update, close, step, stepRow };
}
