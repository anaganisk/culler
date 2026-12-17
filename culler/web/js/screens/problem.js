// When Culler can't tell what is in the catalog. (If it isn't running at all, see notice.js.)

import { el } from "../dom.js";
import { oneAtATime } from "../ui.js";

/** `message` is the server's own. */
export function problem({ message, onRetry }) {
  const onclick = oneAtATime(onRetry);
  return [
    el(
      "section",
      { class: "card span-12 notice" },
      el("h1", {}, "Culler can't show your libraries"),
      el("p", {}, message),
      el("button", { class: "btn btn-primary", id: "retry", type: "button", onclick }, "Try again"),
    ),
  ];
}
