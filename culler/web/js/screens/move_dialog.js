// The Move dialog (sketch N): the plan Culler made (SAFETY.md step 1), and the move itself once
// the number of photos is typed (step 2). Then what didn't move, if anything (sketch P).

import { el } from "../dom.js";
import { groupReasons, reasonsList, typedCount } from "../removal.js";
import { count, size } from "../text.js";
import { openDialog, toast } from "../ui.js";
import { confirmField, dialogMessage, runConfirmed } from "./confirm_dialog.js";
import { openWhatDidntHappen } from "./what_didnt_happen.js";

const NOTHING_TO_MOVE = "There's nothing to move."; // as the server says it
const COULDNT_MOVE = "Culler couldn't move them."; // a failure that came without words

/**
 * Opens the dialog for `plan`, as POST /api/libraries/{id}/plan answered it, of `library`.
 * Only the typed number confirms it, with exactly `{"typed_count": plan.photo_count}`;
 * Cancel, Escape and closing send nothing (the plan expires by itself).
 *
 * `onDone(job)` is called whenever the screen should load again what it shows: after the move
 * ended (`job`, its state "done", "failed" or "lost"), or was refused or not answered (null).
 * The dialog stays open after a failure and without an answer, and says why.
 */
export function openMoveDialog({ library, plan, onDone }) {
  const n = plan.photo_count;
  const wontMove = `Culler won't move ${count(plan.blocked.length, "photo")}:`;
  const blocked = plan.blocked.length
    ? [el("p", { class: "move-blocked" }, wontMove), reasonsList(groupReasons(plan.blocked))]
    : [];
  if (n === 0) {
    const why = blocked.length ? blocked : [el("p", {}, NOTHING_TO_MOVE)];
    openDialog({
      title: "Culler can't move these photos",
      body: el("div", { class: "stack" }, ...why),
      actions: [{ label: "Close" }],
    });
    return;
  }

  const field = el("input", {
    id: "move-typed",
    class: "field-input",
    type: "text",
    inputMode: "numeric",
    autocomplete: "off",
    spellcheck: false,
  });
  const message = el("p", { class: "dialog-message", hidden: true });
  const what =
    `${count(n, "photo")}, ${count(plan.file_count, "file")}, ${size(plan.total_bytes)}, ` +
    `from ${library.name}. They go to a folder named .culler-holding inside it. You can put ` +
    "them back at any time. Nothing is deleted until you say so.";
  // Question 7: the digits alone, as typed most easily; commas and spaces typed are ignored.
  const label = `Type ${n} to move ${n === 1 ? "it" : "them"}`;

  openDialog({
    title: `Move ${count(n, "photo")} to the Holding area?`,
    body: el(
      "div",
      { class: "stack" },
      el("p", { class: "move-what" }, what),
      ...blocked,
      el(
        "div",
        { class: "field" },
        el("label", { class: "field-label", htmlFor: "move-typed" }, label),
        field,
      ),
      message,
    ),
    actions: [
      { label: "Cancel" },
      { label: `Move ${count(n, "photo")}`, kind: "set-aside", onClick: move },
    ],
  });
  const button = field.closest("dialog").querySelector(".dialog-actions .btn-set-aside");
  const say = dialogMessage(message);
  confirmField({ field, button, ready: (text) => typedCount(text, n) });

  function move() {
    if (!typedCount(field.value, n)) return undefined; // never without the number
    return runConfirmed({
      path: `/api/plans/${encodeURIComponent(plan.id)}/confirm`,
      body: { typed_count: n },
      say,
      fallback: COULDNT_MOVE,
      after: afterMove,
      onDone,
    });
  }
}

/** H8 and H9: the toast, and sketch P if some photos stayed where they were. */
function afterMove({ moved, skipped }) {
  if (moved.length > 0) toast(`Moved ${count(moved.length, "photo")} to the Holding area`);
  if (skipped.length === 0) return;
  const stayed =
    skipped.length === 1
      ? "1 photo stayed where it was:"
      : `${count(skipped.length, "photo")} stayed where they were:`;
  const title = moved.length
    ? `Moved ${count(moved.length, "photo")}`
    : "Culler didn't move any photos";
  openWhatDidntHappen({ title, line: stayed, items: skipped });
}
