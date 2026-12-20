// The lookalike model: what GET /api/ai says, and the only requests that download it. However
// many cards watch it, one timer asks.

import { del, get, LIMIT, pageIsLost, post } from "./api.js";

const EVERY = 500; // ms, while the model downloads and the tab is visible; otherwise only on cue
const AFTER_FAILING = 2000; // ms, while it downloads and asking fails

const watchers = new Set(); // {onChange, onFail, wanted, seen}
let timer = 0;
let asking = false;
let askAgain = false;
let downloading = false; // as the last answer said

/**
 * Calls `onChange` with the body of GET /api/ai, now and each time it changes. Returns a
 * function that stops that. It is asked for when a watcher joins, when the tab shows again, and
 * every 500 ms while the model downloads (the download runs on the server, whatever the page
 * does). A failed question changes nothing: the card keeps what it has. Only a watcher that has
 * no answer yet hears of it, by `onFail()`. `wanted()` is asked at each answer, the same or
 * not: once it says no, the watcher is dropped, as with the function returned.
 */
export function watchModel(onChange, { onFail = () => {}, wanted = () => true } = {}) {
  const watcher = { onChange, onFail, wanted, seen: undefined };
  watchers.add(watcher);
  askModel();
  return () => {
    watchers.delete(watcher);
  };
}

/** Asks now. While an answer is still to come, right after that one. */
export async function askModel() {
  clearTimeout(timer);
  if (asking) {
    askAgain = true;
    return;
  }
  if (document.hidden || watchers.size === 0) return;
  asking = true;
  askAgain = false;
  const audience = [...watchers];
  let failed = false;
  try {
    const body = await get("/api/ai", LIMIT);
    downloading = body.model.state === "downloading";
    audience.forEach((watcher) => tell(watcher, body));
  } catch {
    if (pageIsLost()) return; // the notice is all there is now
    failed = true;
    audience.forEach((watcher) => tell(watcher, null));
  } finally {
    asking = false;
  }
  if (askAgain) askModel();
  else if (downloading && watchers.size > 0) {
    timer = setTimeout(askModel, failed ? AFTER_FAILING : EVERY);
  }
}

/** Tells `watcher` of `body` if it is news to it; null: asking failed. */
function tell(watcher, body) {
  if (!watchers.has(watcher)) return;
  try {
    if (!watcher.wanted()) {
      watchers.delete(watcher);
      return;
    }
    if (body === null) {
      if (watcher.seen === undefined) watcher.onFail();
      return;
    }
    const now = JSON.stringify(body);
    if (watcher.seen === now) return;
    watcher.seen = now;
    watcher.onChange(body);
  } catch (error) {
    reportError(error); // a mistake in one card; the others still hear of the model
  }
}

/**
 * The user said yes to downloading the model: the consent dialog's button, or "Download again"
 * right after a download of this run stopped (docs/CONTRIBUTING.md: no network without
 * consent). Resolves when Culler has started, or throws its ApiError. Asks again either way.
 */
export async function downloadModel() {
  try {
    return await post("/api/ai/download", { consent: true }, LIMIT);
  } finally {
    askModel();
  }
}

/** Stops the download. Resolves once Culler has been told, or throws its ApiError. */
export async function stopDownload() {
  try {
    return await post("/api/ai/download/stop", undefined, LIMIT);
  } finally {
    askModel();
  }
}

/** Removes the model file. Resolves to what Culler says (`freed`, in bytes), or throws its ApiError. */
export async function removeModel() {
  try {
    return await del("/api/ai/model");
  } finally {
    askModel();
  }
}

document.addEventListener("visibilitychange", askModel); // hidden, it only stops the timer
