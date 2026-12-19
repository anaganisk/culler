// The Holding area (H1 to H5, H10 to H13, sketches M, O, P, Q and R): one library at a time,
// its batches newest first, a page of 120 photos of the batch shown, the photos set aside and
// not moved yet, and the notices. Moving them goes through the plan and the Move dialog (SAFETY
// steps 1 and 2); Put them back, of a batch or of one photo, needs no dialog (question 5); Send
// to Trash goes through its own dialog (step 3). The screen holds one page at a time, as Every
// photo does (C9).

import { ApiError, get, LIMIT, post } from "../api.js";
import { el } from "../dom.js";
import { runJob } from "../job.js";
import { announce } from "../live.js";
import { drawWhenFree } from "../shell.js";
import { count } from "../text.js";
import { oneAtATime, toast } from "../ui.js";
import { pageWords, paintTile, photoTile } from "./grid_cards.js";
import * as cards from "./holding_cards.js";
import { openMoveDialog } from "./move_dialog.js";
import { stem } from "./pile_cards.js";
import { problem } from "./problem.js";
import { openTrashDialog } from "./trash_dialog.js";
import { notPutBack, openWhatDidntHappen, stillHeld } from "./what_didnt_happen.js";

const PAGE = 120; // photos a page
const IN_HOLDING = ["in the Holding area"]; // what a tile's name says after the name (C11)
const COULDNT_PUT_BACK = "Culler couldn't put them back."; // a failure that came without words
const NONE_BACK = "Culler didn't put any photos back";

const isRunning = (job) => ["running", "stopping"].includes(job?.state);

/**
 * Opens the screen, as openEveryPhoto does. `render(cards)` puts cards on it. `update({libraries,
 * job})` gives it the libraries and the job: a new load of the libraries asks for the notices
 * again, a library whose photos changed (or another library) loads its batches again, and so
 * does the end of a job. `close()`: nothing is drawn after it. `changed()` is
 * called after a move, so the counts are loaded again. `showCount(text)` puts "312 photos", those
 * in the Holding area of the library shown, on the nav pill. There are no keys (question 10).
 */
export function openHolding({
  render,
  showKeys = () => {},
  changed = () => {},
  showCount = () => {},
}) {
  let all = []; // every library, as loaded last
  let library = null; // the id of the one shown
  let seen = null; // what of it was loaded: its id, last scan and photos held
  let job = undefined; // the running job, else the last one
  let batches = null; // GET /holding of the library shown, newest first
  let shown = null; // the id of the batch shown
  let wanted = null; // the batch to show once the batches are there: a move's new one
  let cursors = [null]; // the `after` of every page up to the one on screen
  let page = null; // on screen: {photos, next, total, contents}
  let pageOf = null; // the id of the batch it is of
  let chosen = null; // the id of the tile chosen
  let dropChosen = false; // a put back from here: the next load that counts drops `chosen`
  let state = null; // "holding" or "problem"; null until loaded
  let failure = null; // the ApiError of "problem"
  let turn = 0; // counts loads of the batches and pages: only the last one counts
  let loaded = 0; // the turn of the last load that ended
  let mismatches = 0; // pages in a row whose contents weren't the batch's (H4)
  let gone = 0; // pages in a row answered 404: the batches are loaded again twice at most
  let tileList = null; // the tiles of the page on screen, kept while it is
  let tiles = new Map(); // photo id -> its tile's list item
  let notices = []; // the notices on screen
  let noticesFor = null; // the library they are of
  const said = new Set(); // the notices said aloud, so each is said once
  let noticeTurn = 0;
  let checking = false; // a plan is being made
  let removing = false; // a Put them back is sent, or runs: one at a time
  let closed = false;

  render([el("h1", { class: "visually-hidden" }, "Holding area")]);
  showKeys(false);

  function update({ libraries, job: now }) {
    const newLibraries = libraries !== all;
    const before = job;
    all = libraries ?? [];
    job = now;
    if (!all.some((one) => one.id === library)) library = all[0]?.id ?? null;
    const shownLibrary = libraryShown();
    showCount(shownLibrary ? count(shownLibrary.held, "photo") : null);
    if (!shownLibrary) return;
    const key = JSON.stringify([shownLibrary.id, shownLibrary.last_scan, shownLibrary.held]);
    const ended = before !== undefined && jobEnded(before, now);
    if (ended && now?.kind === "move" && now.state === "done") {
      wanted = now.result?.batch_id ?? null;
    }
    if (key !== seen || ended) {
      seen = key;
      loadBatches();
    }
    if (newLibraries || ended) loadNotices();
    if (state === "holding") draw(); // the set-aside counts, or the busy line
  }

  function close() {
    closed = true;
  }

  /** A job that ran has ended, or one that started and ended unseen. */
  function jobEnded(before, now) {
    if (isRunning(now)) return false;
    if (isRunning(before)) return true;
    return now != null && now.id !== before?.id;
  }

  const libraryShown = () => all.find((one) => one.id === library) ?? null;
  const busy = () => isRunning(job);

  /**
   * oneAtATime, then the screen drawn from what it knows: oneAtATime's end turns its button on
   * again, which a job that runs meanwhile still wants off (H12).
   */
  function pressOnce(action) {
    const press = oneAtATime(action);
    return async (event) => {
      await press(event);
      draw();
    };
  }

  // --- Loading -----------------------------------------------------------------------------

  /**
   * The batches of the library shown, then the first page of the batch shown (H4). F4: the
   * photo chosen stays if the same batch is shown after and its page, once it is in, still has
   * it; a put back from here (`dropChosen`) drops it. A load may be answered after the choice:
   * a job ended meanwhile.
   */
  async function loadBatches() {
    turn += 1;
    const mine = turn;
    const of = library;
    let answer;
    try {
      answer = await get(`/api/libraries/${of}/holding`, LIMIT);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (mine === turn && !closed) fail(mine, error);
      return;
    }
    if (mine !== turn || closed) return;
    batches = answer.batches;
    const before = shown;
    const has = (id) => batches.some((batch) => batch.id === id);
    if (wanted !== null && has(wanted)) shown = wanted;
    else if (!has(shown)) shown = batches[0]?.id ?? null;
    wanted = null;
    cursors = [null];
    if (dropChosen || shown !== before) chosen = null;
    dropChosen = false;
    await loadPage(mine);
  }

  /** The page at the last cursor of the batch shown. `said(page)`: announced once it is there. */
  async function loadPage(mine = ++turn, said = null) {
    const row = shownRow();
    if (!row) {
      page = null;
      pageOf = null;
      tileList = null;
      chosen = null;
      show(mine);
      return;
    }
    const query = new URLSearchParams();
    if (cursors.at(-1) !== null) query.set("after", cursors.at(-1));
    query.set("limit", PAGE);
    let answer;
    try {
      answer = await get(`/api/batches/${row.id}/photos?${query}`, LIMIT);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (mine !== turn || closed) return;
      if (error.status === 404 && gone < 2) {
        gone += 1;
        await loadBatches(); // the batch, or the photo the page starts after, has gone
        return;
      }
      fail(mine, error);
      return;
    }
    if (mine !== turn || closed) return;
    // H4: what Send to Trash sends must be what is shown. Another batch: start again.
    const after = cursors.length > 1 && pageOf === row.id ? page.contents : row.contents;
    if ((answer.contents !== row.contents || answer.contents !== after) && mismatches < 2) {
      mismatches += 1;
      await loadBatches();
      return;
    }
    mismatches = 0;
    gone = 0;
    page = answer;
    pageOf = row.id;
    if (chosenPhoto() === null) chosen = null; // not on this page: put back, or another page
    tileList = makeTiles(page.photos);
    show(mine);
    if (said) announce(said(page));
  }

  function show(mine) {
    loaded = mine;
    state = "holding";
    draw();
  }

  function fail(mine, error) {
    loaded = mine;
    state = "problem";
    failure = error;
    draw();
  }

  const shownRow = () => batches?.find((batch) => batch.id === shown) ?? null;

  /** H13 and sketch R. A busy answer keeps what is there: the end of the job asks again. */
  async function loadNotices() {
    noticeTurn += 1;
    const mine = noticeTurn;
    const of = library;
    let answer;
    try {
      answer = await get(`/api/libraries/${of}/notices`, LIMIT);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      return; // the notices stay as they were; the next load asks again
    }
    if (mine !== noticeTurn || closed || of !== library) return;
    if (answer.busy) return;
    const fresh = answer.notices.filter((notice) => !said.has(noticeKey(notice)));
    for (const notice of fresh) said.add(noticeKey(notice));
    notices = answer.notices;
    noticesFor = of;
    if (state) draw();
    if (fresh.length) announce(fresh.map(({ message }) => message).join(" "));
  }

  const noticeKey = ({ kind, batch_id, photo_ids, message }) =>
    JSON.stringify([kind, batch_id, photo_ids, message]);

  function retry() {
    gone = 0;
    mismatches = 0;
    loadNotices();
    return loadBatches();
  }

  // --- Moving: pages, batches, libraries ---------------------------------------------------

  const settled = () => loaded === turn;

  function pagePlace() {
    const first = (cursors.length - 1) * PAGE + 1;
    return { first, last: first + page.photos.length - 1, total: page.total };
  }

  const countLine = () => pageWords(pagePlace());

  function nextPage() {
    if (!settled() || page?.next == null) return;
    cursors = [...cursors, page.next];
    chosen = null;
    dropChosen = false; // a put back's own load, overtaken, mustn't drop a later choice
    loadPage(++turn, countLine);
  }

  function previousPage() {
    if (!settled() || cursors.length < 2) return;
    cursors = cursors.slice(0, -1);
    chosen = null;
    dropChosen = false;
    loadPage(++turn, countLine);
  }

  function chooseBatch(id) {
    if (id === shown || !batches?.some((batch) => batch.id === id)) return;
    shown = id; // pressed at once; the page on screen stays until the new one is there
    cursors = [null];
    chosen = null;
    dropChosen = false;
    loadPage(++turn);
  }

  function chooseLibrary(id) {
    const other = all.find((one) => one.id === id);
    if (!other || id === library) return;
    library = id;
    seen = JSON.stringify([other.id, other.last_scan, other.held]);
    batches = null;
    shown = null;
    page = null;
    pageOf = null;
    tileList = null;
    tiles = new Map();
    chosen = null;
    dropChosen = false; // as nextPage, previousPage and chooseBatch
    cursors = [null];
    notices = [];
    gone = 0; // as retry() does
    mismatches = 0;
    showCount(count(other.held, "photo"));
    loadBatches();
    loadNotices();
  }

  function choose(id) {
    chosen = id;
    draw(); // the tiles, and the chosen line under the pager
  }

  // --- Moving set-aside photos (H5) --------------------------------------------------------

  const move = pressOnce(async () => {
    const of = libraryShown();
    if (!of || of.set_aside === 0 || busy() || checking || removing) return;
    checking = true;
    draw();
    let plan;
    try {
      plan = await post(`/api/libraries/${of.id}/plan`, { photo_ids: null }); // no time limit
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      toast(error.message);
      return;
    } finally {
      checking = false;
      if (!closed) draw();
    }
    if (closed) return;
    openMoveDialog({ library: of, plan, onDone: afterDialog });
  });

  /**
   * A job run from this screen has ended. The screen hears of the job from main.js only once
   * the counts are in again, which may take a while: until then the job it saw run would keep
   * the buttons off (G12). A newer job (another id) stands.
   */
  function heardEnd(ended) {
    if (ended && ended.id === job?.id && !isRunning(ended)) job = ended;
  }

  /** The Move or Send to Trash dialog is through, or wants what is shown loaded again (H7). */
  function afterDialog(ended) {
    if (closed) return;
    heardEnd(ended);
    if (ended?.state === "done" && ended.result?.batch_id != null) wanted = ended.result.batch_id;
    changed();
    loadBatches();
    loadNotices();
  }

  // --- Put them back (H10) -----------------------------------------------------------------

  /**
   * Puts back the photos of `batch` (`photoIds`), or all it holds (null): one request, then the
   * job's end (H7) without a dialog. Then the toast (H8), sketch P for those still there (H9),
   * and what is shown loads again. Marks don't change (DECISIONS).
   */
  async function putBack(batch, photoIds) {
    if (closed || busy() || checking || removing) return;
    const one = photoIds?.length === 1 ? page?.photos.find(({ id }) => id === photoIds[0]) : null;
    removing = true;
    draw();
    let ran = null;
    try {
      ran = await runJob(`/api/batches/${batch.id}/put-back`, { photo_ids: photoIds });
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      toast(error.message); // refused, or no answer: the reload below tells the rest
    } finally {
      removing = false;
    }
    if (closed) return;
    heardEnd(ran);
    if (ran?.state === "done") putBackSaid(ran.result, one?.name ?? null, photoIds !== null);
    else if (ran?.state === "failed") toast(ran.error ?? COULDNT_PUT_BACK);
    // "lost": another job ended it unseen; what loads again tells what happened.
    changed();
    dropChosen = true; // F4: whichever load comes last, a put back from here drops the choice
    loadBatches();
    loadNotices();
  }

  /**
   * H8 and H9: "Put back 312 photos" ("Put back DSCF2042" for one by name), then sketch P.
   * Photos asked for by id (`some`, Put this one back) may no longer be in the batch: put back
   * or emptied from another tab. So their line doesn't say they are still in the Holding area,
   * only that they weren't put back; the reason says why (DECISIONS 2026-12-18).
   */
  function putBackSaid({ restored, not_restored: stayed }, name, some) {
    const done =
      name && restored.length === 1
        ? `Put back ${stem(name)}`
        : `Put back ${count(restored.length, "photo")}`;
    if (restored.length > 0) toast(done);
    if (stayed.length === 0) return;
    const title = restored.length ? done : NONE_BACK;
    const line = some ? notPutBack(stayed.length) : stillHeld(stayed.length);
    openWhatDidntHappen({ title, line, items: stayed });
  }

  const putBackOf = (batch) => pressOnce(() => putBack(batch, null));

  const putOne = pressOnce(() => {
    const row = batches?.find((batch) => batch.id === pageOf);
    if (!row || chosenPhoto() === null) return undefined;
    return putBack(row, [chosen]);
  });

  const chosenPhoto = () => page?.photos.find(({ id }) => id === chosen) ?? null;

  // --- Send to Trash (H11) -----------------------------------------------------------------

  /**
   * The dialog for `batch`, the row as drawn: what it sends is what the screen showed (H4).
   * After it, the batches and the grid load from the start (H7).
   */
  const trashOf = (batch) =>
    pressOnce(() => {
      if (closed || busy() || checking || removing) return;
      openTrashDialog({ batch, onDone: afterDialog });
    });

  // --- Drawing -----------------------------------------------------------------------------

  /** Draws the screen, once no control on it is held down (shell.js). */
  function draw() {
    drawWhenFree(drawNow);
  }

  function drawNow() {
    if (closed) return;
    if (state === "problem") {
      render(problem({ message: failure.message, onRetry: retry }));
      return;
    }
    const of = libraryShown();
    if (!state || !of) return;
    const focused = document.activeElement;
    const focusedId = focused?.closest?.("main") ? focused.id : null;
    const top = tileList?.scrollTop ?? 0;
    const listTop = document.querySelector("main .batch-list")?.scrollTop ?? 0;
    const now = new Date();
    const row = batches?.find((batch) => batch.id === pageOf) ?? null;
    const showing = noticesFor === library && notices.length > 0;
    const off = busy() || removing || checking; // while a plan is made, they do nothing (H10)
    if (tileList) paintTiles();
    const shownCards = [
      cards.gridCard({
        batch: row,
        libraryName: of.name,
        tileList,
        place: page && row ? pagePlace() : null,
        onPrevious: cursors.length > 1 && previousPage,
        onNext: page?.next != null && nextPage,
        now,
        chosen: row ? chosenPhoto() : null,
        putOne,
        off,
      }),
      cards.setAsideCard({
        libraries: all,
        library: of,
        onLibrary: chooseLibrary,
        busy: busy() || removing,
        checking,
        move,
      }),
      batches?.length > 0 &&
        cards.batchCard({
          batches,
          shown,
          onChoose: chooseBatch,
          now,
          putBack: putBackOf,
          sendToTrash: trashOf,
          off,
        }),
      cards.explainerCard({ beside: showing }),
      showing && cards.noticesCard(notices),
    ];
    render(shownCards.filter(Boolean));
    if (tileList) tileList.scrollTop = top;
    const list = document.querySelector("main .batch-list");
    if (list) list.scrollTop = listTop;
    if (focusedId && !focused.isConnected) {
      document.getElementById(focusedId)?.focus({ preventScroll: true });
    } else if (focused?.isConnected && document.activeElement !== focused) {
      focused.focus({ preventScroll: true });
    }
  }

  /** The tile of `photo`: the picture at 55%, the name as it is (question 9). */
  const tileLook = (photo) => ({
    photo,
    pressed: photo.id === chosen,
    dim: true,
    extra: IN_HOLDING,
  });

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
    for (const photo of page?.photos ?? []) paintTile(tiles.get(photo.id), tileLook(photo));
  }

  return { update, close };
}
