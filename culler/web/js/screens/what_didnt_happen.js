// Sketch P: after a removal job, the photos it left as they were, grouped by why. The Move
// dialog and the Holding area both show it.

import { el } from "../dom.js";
import { groupReasons, reasonsList } from "../removal.js";
import { count } from "../text.js";
import { openDialog } from "../ui.js";

/** Sketch P's line after Put them back and Send to Trash: "3 photos are still in the Holding
 * area:" */
export function stillHeld(n) {
  return n === 1
    ? "1 photo is still in the Holding area:"
    : `${count(n, "photo")} are still in the Holding area:`;
}

/** Sketch P's line after Put this one back, whose photo may not be in the batch any more:
 * "1 photo wasn't put back:" */
export function notPutBack(n) {
  return n === 1 ? "1 photo wasn't put back:" : `${count(n, "photo")} weren't put back:`;
}

/**
 * Opens sketch P: `title`, `line` ("3 photos stayed where they were:"), then `items`
 * ({name, reason}) by reason, with at most 5 names each. Close only.
 */
export function openWhatDidntHappen({ title, line, items }) {
  openDialog({
    title,
    body: el("div", { class: "stack" }, el("p", {}, line), reasonsList(groupReasons(items))),
    actions: [{ label: "Close" }],
  });
}
