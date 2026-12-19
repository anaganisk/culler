// Things that float above the screen: the toast and the dialog.

import { ApiError, pageIsLost } from "./api.js";
import { el, focusAgain } from "./dom.js";
import { announce, liveRegion } from "./live.js";

let shownToast = null;
let toastTimer = 0;

/** Says what just happened, in the words of the button that did it. One at a time. */
export function toast(text) {
  if (pageIsLost()) return; // the full-page notice says all there is to say
  clearTimeout(toastTimer);
  shownToast?.remove();
  shownToast = el("div", { class: "toast", "aria-hidden": "true" }, text); // it is announced
  // An open dialog covers all else, ours or another, such as the viewer: the topmost one.
  const host = [...document.querySelectorAll("dialog[open]")].at(-1) ?? document.body;
  host.append(shownToast);
  if (host !== document.body && host !== openedDialog?.dialog) {
    const toastHere = shownToast;
    const backToPage = () => toastHere.parentNode === host && document.body.append(toastHere);
    host.addEventListener("close", backToPage, { once: true }); // ours: see afterClosing
  }
  announce(text);
  const stays = getComputedStyle(document.documentElement).getPropertyValue("--t-toast");
  toastTimer = setTimeout(() => {
    shownToast.remove();
    shownToast = null;
  }, Number.parseFloat(stays));
}

/**
 * Says why a request was refused: in the server's words, or in `text`. Anything but an
 * ApiError is a mistake in our own code, and is thrown again.
 */
export function toastError(error, text = error.message) {
  if (!(error instanceof ApiError)) throw error;
  toast(text);
}

const atWork = new Set(); // the ids of the buttons whose action runs, or those without one

/**
 * An `onclick` for a button whose `action` takes a while: clicks do nothing until it is
 * through, however it ends. What was refused and not caught by `action` shows as a toast.
 * If the screen may be drawn again meanwhile, give the button an `id`: the new one with that
 * id is busy too. The button is marked with aria-disabled, because a `disabled` one would
 * lose the focus. (That a double click or a held key is one press is up to press.js.)
 */
export function oneAtATime(action) {
  return async ({ currentTarget: button }) => {
    const key = button.id || button;
    if (atWork.has(key) || button.ariaDisabled === "true") return;
    atWork.add(key);
    button.ariaDisabled = "true";
    try {
      await action();
    } catch (error) {
      toastError(error);
    } finally {
      atWork.delete(key);
      button.ariaDisabled = null;
      const drawnAgain = button.id && document.getElementById(button.id);
      if (drawnAgain) drawnAgain.ariaDisabled = null;
    }
  };
}

/** Marks the buttons that were drawn again while their action runs. `setScreen` does this. */
export function markBusy() {
  for (const key of atWork) {
    const button = typeof key === "string" && document.getElementById(key);
    if (button) button.ariaDisabled = "true";
  }
}

let openedDialog = null; // {dialog, opener}
let dialogAtWork = false; // one of its actions runs
let nextDialog = null; // waits until that is through
let addressChanged = false; // meanwhile

/**
 * Opens a dialog, in place of one that is open. The browser keeps the focus in it, closes it
 * with Escape and then gives the focus back. A new address closes it too.
 * `body` is text or an element; if it is long, it scrolls between the title and the buttons.
 * Each of `actions` is {label, kind, onClick}: `kind` is "primary", "set-aside" or nothing, and
 * a button without `onClick` closes the dialog.
 *
 * `onClick` may take a while. Until it is through, nothing in the dialog works, body or buttons,
 * the user can't close it, a new address closes it only afterwards, and another dialog waits
 * for its turn. So `closeDialog` in an `onClick` always closes that dialog, never a later one.
 *
 * The press that opened a dialog never confirms it too, however long the key is held and
 * wherever a double click lands: see press.js.
 */
export function openDialog({ title, body, actions }) {
  if (pageIsLost()) return;
  if (dialogAtWork) {
    nextDialog = { title, body, actions };
    return;
  }
  closeDialog();
  const heading = el("h2", { id: "dialog-title" }, title);
  const content = el(
    "div",
    { class: "dialog-body" },
    typeof body === "string" ? el("p", {}, body) : body,
  );
  const dialog = el(
    "dialog",
    { class: "dialog", "aria-labelledby": "dialog-title" },
    heading,
    content,
    el("div", { class: "dialog-actions" }, ...actions.map(dialogButton)),
    liveRegion(),
  );
  dialog.addEventListener("close", afterClosing); // Escape
  dialog.addEventListener("cancel", (event) => {
    if (dialogAtWork) event.preventDefault();
  });
  openedDialog = { dialog, opener: document.activeElement };
  document.body.append(dialog);
  dialog.showModal();
  if (shownToast) dialog.append(shownToast);
  if (content.scrollHeight > content.clientHeight) content.tabIndex = 0; // scrolls by keyboard
  if (content.scrollTop > 0) {
    // The first control is far down. Start at the top instead.
    heading.tabIndex = -1;
    heading.focus();
    content.scrollTop = 0;
  }
}

/** Closes the dialog that is open. Not for code that has nothing to do with it. */
export function closeDialog() {
  openedDialog?.dialog.close();
  afterClosing();
}

function afterClosing() {
  if (!openedDialog || openedDialog.dialog.open) return; // cleared up, or a newer one is open
  const { dialog, opener } = openedDialog;
  openedDialog = null;
  if (shownToast) document.body.append(shownToast);
  dialog.remove();
  if (!opener.isConnected) focusAgain(opener); // otherwise the browser has done it
}

window.addEventListener("hashchange", () => {
  if (dialogAtWork) addressChanged = true;
  else closeDialog();
});

// Browsers let a second Escape close a dialog even if its "cancel" event was prevented. The
// focus may be on the page itself, so this can't listen on the dialog.
window.addEventListener(
  "keydown",
  (event) => {
    if (event.key === "Escape" && dialogAtWork && openedDialog) event.preventDefault();
  },
  true,
);

function dialogButton({ label, kind, onClick = closeDialog }) {
  const look = kind ? `btn btn-${kind}` : "btn";
  const onclick = oneAtATime(() => runInDialog(onClick));
  return el("button", { class: look, type: "button", onclick }, label);
}

async function runInDialog(onClick) {
  const { dialog } = openedDialog;
  const buttons = dialog.querySelectorAll(".dialog-actions button");
  const content = dialog.querySelector(".dialog-body");
  const focused = document.activeElement;
  const disable = (value) => buttons.forEach((button) => (button.ariaDisabled = value));
  disable("true");
  content.inert = true; // also takes the focus away, if that is in there
  dialogAtWork = true;
  try {
    await onClick();
  } finally {
    disable(null);
    content.inert = false;
    if (dialog.open && !dialog.querySelector(":focus")) focused.focus();
    dialogAtWork = false;
    const next = nextDialog;
    const isOld = addressChanged; // what it asks, and what comes after, is from another screen
    nextDialog = null;
    addressChanged = false;
    if (isOld) closeDialog();
    else if (next) openDialog(next);
  }
}
