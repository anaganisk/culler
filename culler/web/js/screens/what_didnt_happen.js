// Sketch P: after a removal job, the photos it left as they were, grouped by why. The Move
// dialog and the Holding area both show it.

import { el } from "../dom.js";
import { groupReasons, reasonsList } from "../removal.js";
import { openDialog } from "../ui.js";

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
