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
  (openedDialog?.dialog ?? document.body).append(shownToast); // a dialog covers all else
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

/**
 * An `onclick` for a button whose `action` takes a while: clicks do nothing until it is
 * through, however it ends. What was refused and not caught by `action` shows as a toast.
 * The button is marked with aria-disabled, because a `disabled` one would lose the focus.
 */
export function oneAtATime(action) {
  return async ({ currentTarget: button }) => {
    if (button.ariaDisabled === "true") return;
    button.ariaDisabled = "true";
    try {
      await action();
    } catch (error) {
      toastError(error);
    } finally {
      button.ariaDisabled = null;
    }
  };
}

let openedDialog = null; // {dialog, opener}

/**
 * Opens a dialog, in place of one that is open. The browser keeps the focus in it, closes it
 * with Escape and then gives the focus back. A new address closes it too.
 * `body` is text or an element; if it is long, it scrolls between the title and the buttons.
 * Each of `actions` is {label, kind, onClick}: `kind` is "primary", "set-aside" or nothing, and
 * a button without `onClick` closes the dialog. `onClick` may take a while, see `oneAtATime`.
 */
export function openDialog({ title, body, actions }) {
  if (pageIsLost()) return;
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

window.addEventListener("hashchange", closeDialog);

function dialogButton({ label, kind, onClick = closeDialog }) {
  const look = kind ? `btn btn-${kind}` : "btn";
  return el("button", { class: look, type: "button", onclick: oneAtATime(onClick) }, label);
}
