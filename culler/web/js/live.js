// What a screen reader says out loud when something changes.

import { el } from "./dom.js";

/**
 * A place for announcements. The shell has one and so has each dialog, because everything
 * behind an open dialog is silent.
 */
export function liveRegion() {
  return el("p", { class: "live visually-hidden", role: "status" });
}

/**
 * Has a screen reader say `text`. A new element each time, so the same words are said again.
 * Only once the code that is running now is through: it may open or close a dialog, and then
 * the place to say it is another one. A full-page notice has none: it is announced itself.
 */
export function announce(text) {
  queueMicrotask(() => {
    const region = document.querySelector("dialog[open] .live") ?? document.querySelector(".live");
    region?.replaceChildren(el("span", {}, text));
  });
}
