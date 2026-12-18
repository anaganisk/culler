// The big picture of a screen that shows one photo large, such as Bursts and Copies (B6): the
// thumbnail at once, the preview once it is there. While Culler is busy with pictures it is
// asked for again every second, ten times at most; a file that can't be read gets its reason.

import { ApiError, get, LIMIT } from "./api.js";
import { el } from "./dom.js";

const AGAIN = 1000; // ms, before a preview that was refused as busy is asked for again
const TRIES = 10; // times a preview is asked for, at most

const thumbUrl = (id) => `/api/photos/${id}/thumb`;
const previewUrl = (id) => `/api/photos/${id}/preview`;

/**
 * `onMessage(id)` is called when the preview of photo `id` turns out to be unreadable (422):
 * `message(id)` then has the server's words. `bigPicture(photo, alt)` is the img to show, the
 * same one while the same photo is on show. `load(id)` asks for a preview, once until
 * `clear()`, which a new scan calls: a file that couldn't be read may have been put right.
 * `close()` stops the timers; nothing is asked for after it.
 */
export function openPreviews({ onMessage = () => {} } = {}) {
  // photo id -> {state: "loading" | "shown" | "failed", tries, message, there}
  const previews = new Map();
  const timers = new Set();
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
          onMessage(id);
        }
      }
    }
  }

  return {
    bigPicture,
    load,
    message: (id) => previews.get(id)?.message,
    clear: () => previews.clear(),
    close() {
      closed = true;
      timers.forEach(clearTimeout);
      timers.clear();
    },
  };
}
