// The Move dialog (sketch N): the plan Culler made (SAFETY.md step 1), and the move itself once
// the number of photos is typed (step 2). Then what didn't move, if anything (sketch P).

import { ApiError } from "../api.js";
import { el } from "../dom.js";
import { runJob } from "../job.js";
import { announce } from "../live.js";
import { groupReasons, reasonsList, typedCount } from "../removal.js";
import { count, number, size } from "../text.js";
import { closeDialog, openDialog, toast } from "../ui.js";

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
  const label = `Type ${number(n)} to move ${n === 1 ? "it" : "them"}`;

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

  const check = () => {
    const ready = typedCount(field.value, n);
    button.ariaDisabled = ready ? null : "true"; // not `disabled`, which would lose the focus
    button.classList.toggle("off", !ready);
  };
  check();
  field.addEventListener("input", check);
  field.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.repeat || event.isComposing) return;
    if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    event.preventDefault();
    button.click(); // the button's own way: once, and only if it isn't aria-disabled
  });

  async function move() {
    if (!typedCount(field.value, n)) return; // never without the number
    say(null);
    let job;
    try {
      job = await runJob(`/api/plans/${encodeURIComponent(plan.id)}/confirm`, { typed_count: n });
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (error.code === "no_answer") say(error.message);
      else {
        closeDialog();
        toast(error.message);
      }
      onDone(null);
      return;
    }
    if (job.state === "failed") {
      say(job.error ?? COULDNT_MOVE);
      onDone(job);
      return;
    }
    closeDialog();
    if (job.state === "done") afterMove(job.result);
    onDone(job);
  }

  function say(text) {
    message.hidden = text === null;
    message.textContent = text ?? "";
    if (text === null) return;
    announce(text);
    message.scrollIntoView({ block: "nearest" });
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

/**
 * Sketch P: after a job, the photos it left as they were ({name, reason}), grouped by why.
 * Close only.
 */
export function openWhatDidntHappen({ title, line, items }) {
  openDialog({
    title,
    body: el("div", { class: "stack" }, el("p", {}, line), reasonsList(groupReasons(items))),
    actions: [{ label: "Close" }],
  });
}
