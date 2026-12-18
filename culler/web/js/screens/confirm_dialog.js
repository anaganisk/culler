// What the Move and Send to Trash dialogs share (H6, H7, H11, U10): the field whose text
// confirms, the message right above the buttons, and the job the confirmation starts, with
// what each way it ends does to the dialog. One place, so the two can't drift apart.

import { ApiError } from "../api.js";
import { runJob } from "../job.js";
import { announce } from "../live.js";
import { closeDialog, toast } from "../ui.js";

/**
 * `button` is `aria-disabled` (and looks off) until `ready(field.value)`; not `disabled`, which
 * would lose the focus. Enter in the field presses it, the button's own way: once, and only if
 * it isn't aria-disabled. A repeated Enter, one while composing, or with a modifier does nothing.
 */
export function confirmField({ field, button, ready }) {
  const check = () => {
    const ok = ready(field.value);
    button.ariaDisabled = ok ? null : "true";
    button.classList.toggle("off", !ok);
  };
  check();
  field.addEventListener("input", check);
  field.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.repeat || event.isComposing) return;
    if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    event.preventDefault();
    button.click();
  });
}

/** `say(text)` for the dialog's `message`: shown and announced, or hidden with null. */
export function dialogMessage(message) {
  return (text) => {
    message.hidden = text === null;
    message.textContent = text ?? "";
    if (text === null) return;
    announce(text);
    message.scrollIntoView({ block: "nearest" });
  };
}

/**
 * H7: starts the job (`path`, `body`) and waits for its end, the dialog locked meanwhile.
 * Done: the dialog closes and `after(job.result)` says what happened. Failed: the dialog stays
 * and `say`s the job's words (`fallback` without any), unless `closesOn(job.error)`: then it
 * closes and the words are a toast, as for a refusal. Refused: it closes, the server's words
 * are a toast. No answer: it stays and says so. Lost (another job ended it unseen): it closes,
 * without a toast. `onDone(job)` (null without a job) comes after each of them, so the screen
 * loads again what it shows.
 */
export async function runConfirmed({
  path,
  body,
  say,
  fallback,
  after,
  onDone,
  closesOn = () => false,
}) {
  say(null);
  let job;
  try {
    job = await runJob(path, body);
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
  const failed = job.state === "failed";
  if (failed && !closesOn(job.error)) {
    say(job.error ?? fallback);
    onDone(job);
    return;
  }
  closeDialog();
  if (failed) toast(job.error);
  else if (job.state === "done") after(job.result);
  onDone(job);
}
