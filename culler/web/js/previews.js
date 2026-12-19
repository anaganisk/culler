// The big picture of a screen that shows one photo large, such as Bursts and Copies (B6): the
// thumbnail at once, the preview once it is there. While Culler is busy with pictures it is
// asked for again every second, ten times at most; a file that can't be read gets its reason.
// `askForPicture` does the asking, for any picture: the viewer's full-size ones too.

import { ApiError, get, LIMIT } from "./api.js";
import { el } from "./dom.js";

const AGAIN = 1000; // ms, before a preview that was refused as busy is asked for again
const TRIES = 10; // times a preview is asked for, at most

const thumbUrl = (id) => `/api/photos/${id}/thumb`;
const previewUrl = (id) => `/api/photos/${id}/preview`;

/**
 * Asks for the picture at `url` as B6 does, for a preview or a full-size picture: while Culler
 * is busy with pictures it is asked for again every second, `tries` times at most. `onShown()`
 * once the browser has it; else `onFailed(status, code, message)`, with the server's words. A
 * picture the browser can't show is a failure too, even when it came with status 200 (a full
 * picture cut short, its drive unplugged). Returns the cancel: after it nothing is asked for and
 * neither is called.
 */
export function askForPicture(
  url,
  { onShown = () => {}, onFailed = () => {}, tries = TRIES } = {},
) {
  let cancelled = false;
  let asked = 0;
  let there = false; // the picture came, with status 200, but the browser couldn't show it
  let timer = null;
  let probe = null;

  function attempt() {
    if (cancelled) return;
    asked += 1;
    probe = new Image();
    probe.onload = () => !cancelled && onShown();
    probe.onerror = () => why();
    probe.src = url;
  }

  /** A picture says nothing of why it failed: the same request does. */
  async function why() {
    try {
      await get(url, LIMIT);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (cancelled) return;
      // A picture now (status 200): it may have come between the two requests, so it is asked
      // for once more. Twice is a picture the browser can't show; asking again won't help.
      const busy = error.status === 503 && error.code === "busy_pictures";
      const again = error.status === 200 && !there;
      if (error.status === 200) there = true;
      if (again) {
        attempt();
      } else if (busy && asked < tries) {
        timer = setTimeout(attempt, AGAIN);
      } else {
        onFailed(error.status, error.code, error.message);
      }
      return;
    }
    if (!cancelled) onFailed(200, null, null); // an answer, but no picture
  }

  attempt();
  return () => {
    cancelled = true;
    clearTimeout(timer);
    if (probe) probe.onload = probe.onerror = null;
  };
}

/**
 * `onMessage(id)` is called when the preview of photo `id` turns out to be unreadable (422):
 * `message(id)` then has the server's words. `bigPicture(photo, alt)` is the img to show, the
 * same one while the same photo is on show. `load(id)` asks for a preview, once until
 * `clear()`, which a new scan calls: a file that couldn't be read may have been put right.
 * `close()` stops the asking; nothing is asked for after it.
 */
export function openPreviews({ onMessage = () => {} } = {}) {
  // photo id -> {state: "loading" | "shown" | "failed", message, cancel}
  const previews = new Map();
  let big = null; // {id, img}: the big picture, kept while the same photo is on show
  let closed = false;

  function bigPicture(photo, alt) {
    if (big?.id !== photo.id) {
      const img = el("img", { onerror: () => (img.hidden = true) });
      if (previews.get(photo.id)?.state === "shown") img.src = previewUrl(photo.id);
      else if (photo.has_thumb) img.src = thumbUrl(photo.id);
      else img.hidden = true;
      big = { id: photo.id, img };
    }
    big.img.alt = alt;
    return big.img;
  }

  function load(id) {
    if (closed || previews.has(id)) return;
    const entry = { state: "loading", message: null, cancel: null };
    previews.set(id, entry);
    entry.cancel = askForPicture(previewUrl(id), {
      onShown() {
        entry.state = "shown";
        if (big?.id !== id) return;
        big.img.src = previewUrl(id);
        big.img.hidden = false;
      },
      onFailed(status, code, message) {
        entry.state = "failed";
        if (status !== 422) return;
        entry.message = message;
        onMessage(id);
      },
    });
  }

  /** Every preview asked for is let go: nothing more is asked for or heard of them. */
  const stopAll = () => previews.forEach((entry) => entry.cancel());

  return {
    bigPicture,
    load,
    message: (id) => previews.get(id)?.message,
    clear() {
      stopAll();
      previews.clear();
    },
    close() {
      closed = true;
      stopAll();
    },
  };
}
