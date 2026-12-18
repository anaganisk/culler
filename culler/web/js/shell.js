// What every screen sits in: the top bar, the grid, and a place for announcements.

import { put } from "./api.js";
import { el, focusAgain } from "./dom.js";
import { announce, liveRegion } from "./live.js";
import { markBusy, toastError } from "./ui.js";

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
    // Below 1360 px the count isn't shown; the name says it all the same.
    active.ariaLabel = `${SCREENS.get(name)} ${countText}`;
  }
  if (name === openScreen) return;
  document.title = `${SCREENS.get(name)} · Culler`;
  if (openScreen) announce(SCREENS.get(name));
  openScreen = name;
}

/**
 * The keys of the screen that is open, as [key, what it does, and in short]. Without any,
 * nothing shows. Below 1280 px the short line shows instead: "P keep · X set aside".
 */
export function setHints(...keys) {
  const line = (pick, gap) =>
    keys.flatMap((key, i) => [i ? gap : "", el("b", {}, key[0]), ` ${pick(key)}`]);
  hints.replaceChildren(
    el("span", { class: "hints-long" }, "Shortcuts: ", ...line(([, does]) => does, ", ")),
    el("span", { class: "hints-short" }, ...line(([, does, short = does]) => short, " · ")),
  );
  hints.hidden = keys.length === 0;
}

/**
 * Shows these cards instead of the ones before. The control with the focus keeps it, if it is
 * still there afterwards: the same element, or a new one with the same id. A card that is on
 * screen already, in its place, stays there untouched: a list open in it stays open.
 */
export function setScreen(...cards) {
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
