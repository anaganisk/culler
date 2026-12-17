// What every screen sits in: the top bar, the grid, and the live region for screen readers.

import { el } from "./dom.js";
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
const live = el("p", { class: "visually-hidden", role: "status" });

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
    live,
  );
}

/** Marks the screen that is open, with what is left there, such as "58 left". */
export function setActive(name, countText) {
  for (const [other, pill] of pills) {
    pill.replaceChildren(SCREENS.get(other));
    pill.removeAttribute("aria-current");
  }
  const active = pills.get(name);
  active.setAttribute("aria-current", "page");
  if (countText) active.append(" ", el("span", { class: "nav-count" }, countText));
}

/** The keys of the screen that is open, as [key, what it does]. Without any, nothing shows. */
export function setHints(...keys) {
  const parts = keys.flatMap(([key, does], i) => [i ? ", " : "", el("b", {}, key), ` ${does}`]);
  hints.replaceChildren("Shortcuts: ", ...parts);
  hints.hidden = keys.length === 0;
}

export function setScreen(...cards) {
  grid.replaceChildren(...cards);
}

/** Has a screen reader say `text`. A new element each time, so the same words are said again. */
export function announce(text) {
  live.replaceChildren(el("span", {}, text));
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
