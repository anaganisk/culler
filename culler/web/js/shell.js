// What every screen sits in: the top bar, the grid, and a place for announcements.

import { put } from "./api.js";
import { el, focusAgain } from "./dom.js";
import { announce, liveRegion } from "./live.js";
import { markBusy, openDialog, toastError } from "./ui.js";

/** The screens by their address, `#/name`, in the order of the top bar. */
export const SCREENS = new Map([
  ["home", "Home"],
  ["bursts", "Bursts"],
  ["copies", "Copies"],
  ["soft", "Soft"],
  ["keepers", "Keepers"],
  ["holding", "Holding area"],
  ["photos", "Every photo"],
]);

const pills = new Map(
  [...SCREENS].map(([name, label]) => [
    name,
    el("a", { class: "nav-pill", href: `#/${name}` }, label),
  ]),
);
const hints = el("span", { class: "hints", hidden: true });
let hintsShown = null; // what setHints was given last, as JSON
const themeToggle = el("button", { class: "btn btn-small", type: "button", onclick: flipTheme });
const grid = el("main", { class: "grid" });

export function renderShell(root) {
  labelThemeToggle();
  computerIsDark.addEventListener("change", labelThemeToggle);
  root.replaceChildren(
    el(
      "header",
      { class: "top-bar" },
      el(
        "span",
        { class: "logo" },
        el("span", { class: "logo-dot", "aria-hidden": "true" }),
        "Culler",
      ),
      el("nav", { class: "nav", "aria-label": "Views" }, ...pills.values()),
      el("div", { class: "top-bar-end" }, hints, themeToggle),
    ),
    grid,
    liveRegion(),
  );
}

let openScreen = null;

/**
 * Marks the screen that is open, with what is left there, such as "58 left". Another screen
 * than before is announced, except the first: a screen reader reads a new page by itself.
 */
export function setActive(name, countText) {
  for (const [other, pill] of pills) {
    pill.replaceChildren(SCREENS.get(other));
    pill.removeAttribute("aria-current");
    pill.removeAttribute("aria-label");
  }
  const active = pills.get(name);
  active.setAttribute("aria-current", "page");
  if (countText) {
    active.append(" ", el("span", { class: "nav-count" }, countText));
    // Below 1400 px the count isn't shown; the name says it all the same.
    active.ariaLabel = `${SCREENS.get(name)} ${countText}`;
  }
  if (name === openScreen) return;
  document.title = `${SCREENS.get(name)} · Culler`;
  if (openScreen) announce(SCREENS.get(name));
  openScreen = name;
}

/**
 * The keys of the screen that is open, as [key, what it does, and in short], then a "Keys" pill
 * that lists all of them, `allKeys` as [key, what it does], in "Keys on {screen}". Without any
 * keys, nothing shows. Below 1280 px the short line shows instead: "P keep · X set aside".
 * Where a line doesn't fit the bar in one row (K15): `keysOnly`, from 900 to 1279 px only the
 * pill shows; `shortOnly`, from 1280 px the short line shows too.
 */
export function setHints(keys = [], how = {}) {
  const { screen = "", allKeys = [], keysOnly = false, shortOnly = false } = how;
  // Screens say it each time they are drawn: the same again keeps the "Keys" pill, and its focus.
  const same = JSON.stringify([keys, screen, allKeys, keysOnly, shortOnly]);
  if (same === hintsShown) return;
  hintsShown = same;
  const line = (pick, gap) =>
    keys.flatMap((key, i) => [i ? gap : "", el("b", {}, key[0]), ` ${pick(key)}`]);
  hints.replaceChildren(
    ...(keys.length
      ? [
          el("span", { class: "hints-long" }, "Shortcuts: ", ...line(([, does]) => does, ", ")),
          el("span", { class: "hints-short" }, ...line(([, does, short = does]) => short, " · ")),
          el(
            "button",
            {
              class: "btn btn-small",
              id: "all-keys",
              type: "button",
              onclick: () => openKeysDialog(screen, allKeys),
            },
            "Keys",
          ),
        ]
      : []),
  );
  hints.classList.toggle("hints-keys-only", keysOnly);
  hints.classList.toggle("hints-short-only", shortOnly);
  hints.hidden = keys.length === 0;
}

/** Sketch AD: every key of `screen`, as [key, what it does], in a dialog. */
export function openKeysDialog(screen, allKeys) {
  const list = el(
    "dl",
    { class: "keys-list" },
    ...allKeys.flatMap(([key, does]) => [el("dt", {}, key), el("dd", {}, does)]),
  );
  openDialog({
    title: `Keys on ${screen}`,
    body: el(
      "div",
      { class: "keys-body" },
      list,
      el("p", {}, "In Full screen: the same keys, and Esc or Space to close."),
    ),
    actions: [{ label: "Close" }],
  });
}

/**
 * Shows these cards instead of the ones before. The control with the focus keeps it, if it is
 * still there afterwards: the same element, or a new one with the same id. A card that is on
 * screen already, in its place, stays there untouched: a list open in it stays open. While a
 * control on the screen is held down they wait (see below).
 */
export function setScreen(...cards) {
  if (pressing) {
    waiting = cards; // only the last drawing counts
    return;
  }
  drop();
  putIn(cards);
}

/**
 * Runs `draw`, a screen's drawing, now; or, while a control on the screen is held down, once
 * the press is over (only the last one asked for). A screen that keeps nodes from one drawing
 * to the next (a list of tiles, the big picture) draws this way: built during the press, its
 * new cards would take those nodes off the screen.
 */
export function drawWhenFree(draw) {
  if (pressing) {
    waiting = draw;
    return;
  }
  drop();
  draw();
}

// While a control on the screen is held down, a new drawing waits. The browser clicks only if
// the press ends on the element it began on: a drawing put in between would take that element
// away, and the click with it (DECISIONS 2026-12-19). The press is over at pointerup; a mouse's
// click comes in the same task, so the drawing goes in a task later, and after a tap it waits
// for the click (TAP_AT_MOST at most). A press the browser gives up on, a key pressed meanwhile
// (not a modifier, not a repeat), or the window losing the focus ends it too; and one whose end
// never comes holds nothing back for longer than HOLD_AT_MOST. A drawing held for a screen
// that has gone (a link was pressed) is dropped.

const HOLD_AT_MOST = 1500; // ms
const TAP_AT_MOST = 300; // ms, for the click of a tap
const MODIFIERS = new Set(["Shift", "Control", "Alt", "Meta"]);
let pressing = false;
let waiting = null; // what was drawn during the press, the last: cards, or a drawing to run
let address = location.hash; // the address of the screen drawn for: kept up on each change
let onDropped = () => {}; // told when a drawing held for another screen is dropped
let flushTimer = 0;
let deadline = 0;

function drop() {
  waiting = null;
  clearTimeout(flushTimer);
}

function pressStarted(event) {
  if (event.button !== 0 || !grid.contains(event.target)) return;
  clearTimeout(flushTimer); // what is held waits for this press too
  if (pressing) return; // the end of the last one never came: its deadline stands
  pressing = true;
  deadline = setTimeout(pressEnded, HOLD_AT_MOST);
}

function pressEnded(event) {
  if (!pressing) return;
  if (event?.type === "keydown" && (event.repeat || MODIFIERS.has(event.key))) return;
  pressing = false;
  clearTimeout(deadline);
  if (!waiting) return;
  window.removeEventListener("click", afterTap, true);
  if (event?.type === "pointerup" && event.pointerType !== "mouse") {
    // A finger's click may come a moment after it lifts: the drawing waits for it.
    flushTimer = setTimeout(flush, TAP_AT_MOST);
    window.addEventListener("click", afterTap, { capture: true, once: true });
  } else {
    flushTimer = setTimeout(flush, 0); // after the click, which comes in the same task
  }
}

function afterTap() {
  if (pressing || !waiting) return;
  clearTimeout(flushTimer);
  flushTimer = setTimeout(flush, 0);
}

function flush() {
  if (pressing) return; // a new press: its end puts them in
  const held = waiting;
  waiting = null;
  window.removeEventListener("click", afterTap, true);
  if (!held || location.hash !== address) return; // another screen now
  if (typeof held === "function") {
    held();
    return;
  }
  // The screen kept scroll places on the cards it had, which are going.
  const places = [...grid.querySelectorAll("*")]
    .filter((node) => node.scrollTop > 0)
    .map((node) => [node, node.scrollTop, sameAs(node)]);
  putIn(held);
  for (const [node, top, find] of places) {
    const there = node.isConnected ? node : find();
    if (there) there.scrollTop = top;
  }
}

/** How to find the element that takes `node`'s place: the same id, else the same class at the
 * same place among those with that class. */
function sameAs(node) {
  if (node.id) return () => document.getElementById(node.id);
  const alike = (one) => one.className === node.className;
  const at = [...grid.querySelectorAll("*")].filter(alike).indexOf(node);
  return () => [...grid.querySelectorAll("*")].filter(alike)[at] ?? null;
}

window.addEventListener("pointerdown", pressStarted, true);
for (const name of ["pointerup", "pointercancel", "dragstart", "keydown"]) {
  window.addEventListener(name, pressEnded, true);
}
window.addEventListener("blur", (event) => event.target === window && pressEnded());
document.addEventListener("visibilitychange", pressEnded);
// Before the new screen draws. go() sends one for the screen open, with the same address: then
// what waits is still that screen's.
window.addEventListener("hashchange", newAddress, true);

function newAddress() {
  if (location.hash === address) return;
  address = location.hash;
  if (!waiting) return;
  drop();
  onDropped();
}

/** `handler` is called when a drawing held for the screen before is dropped: what main.js
 * remembers as shown wasn't. */
export function onHeldDropped(handler) {
  onDropped = handler;
}

function putIn(cards) {
  const focused = document.activeElement;
  const wasInside = grid.contains(focused);
  const staying = new Set(cards);
  for (const node of [...grid.childNodes]) if (!staying.has(node)) node.remove();
  let place = grid.firstChild;
  for (const card of cards) {
    if (card === place) place = place.nextSibling;
    else grid.insertBefore(card, place);
  }
  markBusy();
  if (wasInside) focusAgain(focused);
}

// Theme. Without a choice the page has no data-theme, and tokens.css follows the computer.

const computerIsDark = matchMedia("(prefers-color-scheme: dark)");

function computerTheme() {
  return computerIsDark.matches ? "dark" : "light";
}

function otherTheme() {
  const now = document.documentElement.dataset.theme ?? computerTheme();
  return now === "dark" ? "light" : "dark";
}

function labelThemeToggle() {
  themeToggle.textContent = otherTheme() === "dark" ? "Dark theme" : "Light theme";
}

/** To the other theme. If that is the computer's own, the page follows the computer again. */
function flipTheme() {
  const theme = otherTheme();
  if (theme === computerTheme()) {
    delete document.documentElement.dataset.theme;
    saveTheme("system");
  } else {
    document.documentElement.dataset.theme = theme;
    saveTheme(theme);
  }
  labelThemeToggle();
}

let saving = Promise.resolve();

/** One after the other, so that the last click is also the last one saved. */
function saveTheme(theme) {
  saving = saving.then(async () => {
    try {
      await put("/api/preferences", { theme });
    } catch (error) {
      toastError(error, "Culler couldn't save the theme.");
    }
  });
}
