// A screen that doesn't exist yet.

import { el } from "../dom.js";

export function soon(title) {
  return [
    el("section", { class: "card span-12" }, el("h1", {}, title), el("p", {}, "Coming soon")),
  ];
}
