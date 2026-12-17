// Things that float above the screen: the toast and the dialog.

import { el, focusAgain } from "./dom.js";
import { announce, liveRegion } from "./live.js";

let shownToast = null;
let toastTimer = 0;

/** Says what just happened, in the words of the button that did it. One at a time. */
export function toast(text) {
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

let openedDialog = null; // {dialog, opener}

/**
 * Opens a dialog, in place of one that is open. The browser keeps the focus in it, closes it
 * with Escape and then gives the focus back. A new address closes it too.
 * `body` is text or an element; if it is long, it scrolls between the title and the buttons.
 * Each of `actions` is {label, kind, onClick}: `kind` is "primary", "set-aside" or nothing, and
 * a button without `onClick` closes the dialog.
 */
export function openDialog({ title, body, actions }) {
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
  return el("button", { class: look, type: "button", onclick: () => onClick() }, label);
}
