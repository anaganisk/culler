// What every screen sits in: the top bar, the grid, and a place for announcements.

import { el, focusAgain } from "./dom.js";
import { announce, liveRegion } from "./live.js";
import { toast } from "./ui.js";

/** The screens by their address, `#/name`, in the order of the top bar. */
export const SCREENS = new Map([
  ["home", "Home"],
  ["bursts", "Bursts"],
  ["copies", "Copies"],
  ["soft", "Soft"],
  ["keepers", "Keepers"],
  ["holding", "Holding area"],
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
  }
  const active = pills.get(name);
  active.setAttribute("aria-current", "page");
  if (countText) active.append(" ", el("span", { class: "nav-count" }, countText));
  if (name === openScreen) return;
  document.title = `${SCREENS.get(name)} · Culler`;
  if (openScreen) announce(SCREENS.get(name));
  openScreen = name;
}

/** The keys of the screen that is open, as [key, what it does]. Without any, nothing shows. */
export function setHints(...keys) {
  const parts = keys.flatMap(([key, does], i) => [i ? ", " : "", el("b", {}, key), ` ${does}`]);
  hints.replaceChildren("Shortcuts: ", ...parts);
  hints.hidden = keys.length === 0;
}

/**
 * Shows these cards instead of the ones before. The control with the focus keeps it, if it is
 * still there afterwards: the same element, or a new one with the same id.
 */
export function setScreen(...cards) {
  const focused = document.activeElement;
  const wasInside = grid.contains(focused);
  grid.replaceChildren(...cards);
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
      const token = document.querySelector('meta[name="culler-token"]').content;
      const response = await fetch("/api/preferences", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Culler-Token": token },
        body: JSON.stringify({ theme }),
      });
      await response.text(); // unread, the answer would keep its connection open
      if (!response.ok) throw new Error(`status ${response.status}`);
    } catch {
      toast("Culler couldn't save the theme.");
    }
  });
}
