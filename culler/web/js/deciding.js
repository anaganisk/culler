// Deciding on a screen that shows one pile or set at a time, such as Bursts and Copies: one
// decision at a time, a mark for the photo on show, or all of them kept or set aside at once.
// Marks only: nothing moves on disk.

import { ApiError, post } from "./api.js";
import { toast } from "./ui.js";

const PHOTO_GONE = "This photo isn't here any more.";

/**
 * `screen` tells what is on it and does what it alone can:
 * - `closed()`, `moving()` (Back or Next is under way), `showing()` (a pile or set is on screen);
 * - `item()`, the pile or set on screen, the same object until another one comes; `photos(item)`
 *   its photos; `setPhotos(item, photos)` puts it on screen again with these photos;
 * - `shown()` and `show(id)`, the photo on show; `marked(id)`, it was marked just now;
 * - `settled()`: no load is under way; `reload()`: the same place again, as now;
 * - `leaving()`: `{from, target}`, where Back goes and where the next one is, as now;
 *   `moveOn(target, from)`: on to it, sliding in;
 * - `redraw()`: drawn again, with the photo on show looked at;
 * - `changed()`: after each mark, so that the counts are loaded again.
 */
export function openDeciding(screen) {
  let deciding = null; // the id of the decide button whose action runs, by button or by key

  /**
   * One decision at a time, whether by button or by key (U10), and only for the one on screen:
   * not while another is on its way. What is refused shows as a toast.
   */
  async function decide(id, action) {
    if (deciding || screen.moving() || screen.closed() || !screen.showing()) return;
    deciding = id;
    setBusy(id, "true");
    try {
      await action();
    } catch (error) {
      if (!(error instanceof ApiError)) throw error; // a mistake in Culler: to the console
      if (!screen.closed()) toast(error.message);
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
   * True if the one on screen may be older than the mark just made: another one came while it
   * was made, or one is still on its way, asked for before. A new scan does that.
   */
  const overtaken = (at) => screen.item() !== at || !screen.settled();

  /** The photo on show gets `mark`, said in `words(photo, mark)`, and the next one without a
   * mark is shown; with `stay`, the photo stays on show (Clear mark). A photo that has gone
   * loads the same place again. */
  async function markShown(mark, words, { stay = false } = {}) {
    const at = screen.item();
    const id = screen.shown();
    if (!(await postMark(mark, words))) return;
    if (overtaken(at)) {
      // Asked for again now, it has the mark: whatever was asked for before is left behind.
      await screen.reload();
      if (screen.closed() || !screen.showing()) return;
      screen.marked(id);
      if (!stay && screen.shown() === id) {
        screen.show(nextWithoutMark(screen.photos(screen.item()), id));
      }
      screen.redraw();
      return;
    }
    const photos = screen.photos(at).map((one) => (one.id === id ? { ...one, mark } : one));
    screen.setPhotos(at, photos);
    screen.marked(id);
    if (!stay && screen.shown() === id) screen.show(nextWithoutMark(photos, id));
    screen.redraw();
  }

  /**
   * The photo on show gets `rating` stars, or none if it has that many already, said in
   * `words(photo, stars)`; it stays on show. A photo that has gone loads the same place again.
   */
  async function rateShown(rating, words) {
    const at = screen.item();
    const id = screen.shown();
    const photo = screen.photos(at).find((one) => one.id === id);
    const stars = photo?.rating === rating ? 0 : rating;
    if (!(await post404Again("/api/photos/rate", { photo_ids: [id], rating: stars }))) return;
    screen.changed();
    toast(words(photo, stars));
    if (overtaken(at)) {
      // Asked for again now, it has the stars: whatever was asked for before is left behind.
      await screen.reload();
      if (screen.closed() || !screen.showing()) return;
      screen.redraw();
      return;
    }
    const rated = (one) => (one.id === id ? { ...one, rating: stars } : one);
    screen.setPhotos(at, screen.photos(at).map(rated));
    screen.redraw();
  }

  /** The first photo after `id` without a mark, round again from the first; else `id`. */
  function nextWithoutMark(photos, id) {
    const from = photos.findIndex((one) => one.id === id);
    const order = [...photos.slice(from + 1), ...photos.slice(0, from)];
    return order.find((one) => one.mark === "none")?.id ?? id;
  }

  /**
   * POST `body` to `path`, which keeps one and sets the rest aside, said in `words(result)` (if
   * anything). Refused with the code `changed`, nothing was marked: its words, and the same
   * place again. Then on to the one that was next when the user decided.
   */
  async function keepAll({ path, body, changed, words }) {
    const { from, target } = screen.leaving();
    let result;
    try {
      result = await post(path, body);
    } catch (error) {
      if (!(error instanceof ApiError && error.code === changed) || screen.closed()) throw error;
      toast(error.message);
      screen.changed();
      await screen.reload();
      return;
    }
    if (screen.closed()) return;
    screen.changed();
    const said = words(result);
    if (said) toast(said);
    // Even if this one was loaded again meanwhile: this load comes last, so it is the one shown.
    await screen.moveOn(target, from);
  }

  /**
   * The photo on show gets `mark`, said in `words(photo, mark)`, then on to the one that was
   * next when the user decided (Soft, S8). A photo that has gone: its words, and the same
   * place again.
   */
  async function markAndMoveOn(mark, words) {
    const { from, target } = screen.leaving();
    if (await postMark(mark, words)) await screen.moveOn(target, from);
  }

  /**
   * POSTs `mark` for the photo on show and says it in `words(photo, mark)`. True if it was
   * marked and the screen is still open; false if not. A photo that has gone: its words, and
   * the same place loads again.
   */
  async function postMark(mark, words) {
    const id = screen.shown();
    const photo = screen.photos(screen.item()).find((one) => one.id === id);
    if (!(await post404Again("/api/photos/mark", { photo_ids: [id], mark }))) return false;
    screen.changed();
    toast(words(photo, mark));
    return true;
  }

  /**
   * POSTs `body` to `path`, for the photo on show. True if it was done and the screen is still
   * open; false if not. A photo that has gone (404): its words, and the same place again.
   */
  async function post404Again(path, body) {
    try {
      await post(path, body);
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404) || screen.closed()) throw error;
      toast(PHOTO_GONE);
      screen.changed();
      await screen.reload();
      return false;
    }
    return !screen.closed();
  }

  return { decide, markShown, rateShown, markAndMoveOn, keepAll, busy: () => deciding };
}
