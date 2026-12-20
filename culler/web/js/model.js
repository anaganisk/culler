// The lookalike model: what GET /api/ai says. However many cards watch it, one timer asks.

import { get, LIMIT, pageIsLost } from "./api.js";

const EVERY = 500; // ms, while the model downloads and the tab is visible; otherwise only on cue
const AFTER_FAILING = 2000; // ms, while it downloads and asking fails

const watchers = new Set(); // {onChange, seen}
let timer = 0;
let asking = false;
let askAgain = false;
let downloading = false; // as the last answer said

/**
 * Calls `onChange` with the body of GET /api/ai, now and each time it changes. Returns a
 * function that stops that. It is asked for when a watcher joins, when the tab shows again, and
 * every 500 ms while the model downloads (the download runs on the server, whatever the page
 * does). A failed question changes nothing: the card keeps what it has.
 */
export function watchModel(onChange) {
  const watcher = { onChange, seen: undefined };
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
  } finally {
    asking = false;
  }
  if (askAgain) askModel();
  else if (downloading) timer = setTimeout(askModel, failed ? AFTER_FAILING : EVERY);
}

function tell(watcher, body) {
  const now = JSON.stringify(body);
  if (!watchers.has(watcher) || watcher.seen === now) return;
  watcher.seen = now;
  try {
    watcher.onChange(body);
  } catch (error) {
    reportError(error); // a mistake in one card; the others still hear of the model
  }
}

document.addEventListener("visibilitychange", askModel); // hidden, it only stops the timer
