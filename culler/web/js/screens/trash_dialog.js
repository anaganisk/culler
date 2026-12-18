// The Send to Trash dialog (sketch O, H11): SAFETY.md step 3. Only the word "empty" confirms
// it; the photos go to the computer's Trash, unless "Delete them permanently instead" is
// ticked. Then what wasn't emptied, if anything (sketch P).

import { el } from "../dom.js";
import { batchTitle, typedEmpty } from "../removal.js";
import { count, size } from "../text.js";
import { openDialog, toast } from "../ui.js";
import { confirmField, dialogMessage, runConfirmed } from "./confirm_dialog.js";
import { openWhatDidntHappen, stillHeld } from "./what_didnt_happen.js";

const COULDNT_EMPTY = "Culler couldn't empty them."; // a failure that came without words
const BATCH_CHANGED = "This batch changed. Look at it again."; // as the server says it

/**
 * Opens the dialog for `batch`, a row of GET /api/libraries/{id}/holding as the screen drew it.
 * Only "empty" typed confirms it, with exactly `{"typed": "empty", "photo_count",
 * "contents", "permanent"}`: the row's count and contents, so that a batch that changed since
 * is refused (batch_changed). The box is unticked each time the dialog opens. Cancel, Escape
 * and closing send nothing.
 *
 * `onDone(job)` is called whenever the screen should load again what it shows: after the job
 * ended (`job`, its state "done", "failed" or "lost"), or was refused or not answered (null).
 * The dialog stays open after a failure and without an answer, and says why.
 */
export function openTrashDialog({ batch, onDone }) {
  const n = batch.photo_count;
  const one = n === 1;
  const words = {
    trash: {
      title: `Send ${count(n, "photo")} to the Trash?`,
      then: one
        ? "It goes to your computer's Trash (the Recycle Bin on Windows), where you can still " +
          "get it back until you empty it."
        : "They go to your computer's Trash (the Recycle Bin on Windows), where you can still " +
          "get them back until you empty it.",
      label: `Type "empty" to send ${one ? "it" : "them"} to the Trash`,
      button: "Send to Trash",
    },
    gone: {
      title: `Delete ${count(n, "photo")} permanently?`,
      then: `${one ? "It" : "They"} won't go to the Trash. This can't be undone.`,
      label: `Type "empty" to delete ${one ? "it" : "them"} permanently`,
      button: "Delete permanently",
    },
  };
  const what = `${count(n, "photo")}, ${size(batch.total_bytes)}, moved on ${batchTitle(
    batch.created_at,
    new Date(),
  )}.`;

  const box = el("input", { id: "trash-permanent", type: "checkbox" });
  box.checked = false;
  const field = el("input", {
    id: "trash-typed",
    class: "field-input",
    type: "text",
    autocomplete: "off",
    spellcheck: false,
  });
  const whatLine = el("p", { class: "trash-what" });
  const label = el("label", { class: "field-label", htmlFor: "trash-typed" });
  const message = el("p", { class: "dialog-message", hidden: true });

  openDialog({
    title: words.trash.title,
    body: el(
      "div",
      { class: "stack" },
      whatLine,
      el(
        "div",
        { class: "field-check" },
        box,
        el(
          "label",
          { htmlFor: "trash-permanent" },
          `Delete ${one ? "it" : "them"} permanently instead`,
        ),
      ),
      el("div", { class: "field" }, label, field),
      message,
    ),
    actions: [
      { label: "Cancel" },
      { label: words.trash.button, kind: "set-aside", onClick: send },
    ],
  });
  const dialog = field.closest("dialog");
  const title = dialog.querySelector("#dialog-title");
  const button = dialog.querySelector(".dialog-actions .btn-set-aside");

  /** The words of sketch O, ticked or not. */
  const say = () => {
    const now = box.checked ? words.gone : words.trash;
    title.textContent = now.title;
    whatLine.textContent = `${what} ${now.then}`;
    label.textContent = now.label;
    button.textContent = now.button;
  };
  say();
  box.addEventListener("change", say);
  const tell = dialogMessage(message);
  confirmField({ field, button, ready: typedEmpty });

  function send() {
    if (!typedEmpty(field.value)) return undefined; // never without the word
    const permanent = box.checked;
    return runConfirmed({
      path: `/api/batches/${batch.id}/empty`,
      body: {
        typed: "empty",
        photo_count: batch.photo_count,
        contents: batch.contents,
        permanent,
      },
      say: tell,
      fallback: COULDNT_EMPTY,
      after: (result) => afterEmpty(result, permanent),
      onDone,
      // The batch changed while the job ran: it says so as the refusal does, and the dialog
      // doesn't stay open on a batch that is no more.
      closesOn: (error) => error === BATCH_CHANGED,
    });
  }
}

/** H8 and H9: the toast, and sketch P if some photos are still in the Holding area. */
function afterEmpty({ emptied, refused }, permanent) {
  const n = count(emptied.length, "photo");
  const done = permanent ? `Deleted ${n} permanently` : `Sent ${n} to the Trash`;
  if (emptied.length > 0) toast(done);
  if (refused.length === 0) return;
  const none = permanent
    ? "Culler didn't delete any photos"
    : "Culler didn't send any photos to the Trash";
  const title = emptied.length ? done : none;
  openWhatDidntHappen({ title, line: stillHeld(refused.length), items: refused });
}
