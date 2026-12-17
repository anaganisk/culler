// Things that float above the screen: the toast and the dialog.

import { el } from "./dom.js";
import { announce } from "./shell.js";

let shownToast = null;
let toastTimer = 0;

/** Says what just happened, in the words of the button that did it. One at a time. */
export function toast(text) {
  clearTimeout(toastTimer);
  shownToast?.remove();
  shownToast = el("div", { class: "toast" }, text);
  document.body.append(shownToast);
  announce(text);
  const stays = getComputedStyle(document.documentElement).getPropertyValue("--t-toast");
  toastTimer = setTimeout(() => shownToast.remove(), Number.parseFloat(stays));
}

let shownDialog = null;

/**
 * Opens a dialog, in place of one that is open. The browser keeps the focus in it, closes it
 * with Escape and then gives the focus back.
 * `body` is text or an element. Each of `actions` is {label, kind, onClick}: `kind` is
 * "primary", "set-aside" or nothing, and a button without `onClick` closes the dialog.
 */
export function openDialog({ title, body, actions }) {
  closeDialog();
  const dialog = el(
    "dialog",
    { class: "dialog", "aria-labelledby": "dialog-title" },
    el("h2", { id: "dialog-title" }, title),
    typeof body === "string" ? el("p", {}, body) : body,
    el("div", { class: "dialog-actions" }, ...actions.map(dialogButton)),
  );
  dialog.addEventListener("close", () => dialog.remove()); // Escape too
  document.body.append(dialog);
  dialog.showModal();
  shownDialog = dialog;
}

export function closeDialog() {
  shownDialog?.close();
  shownDialog = null;
}

function dialogButton({ label, kind, onClick = closeDialog }) {
  const look = kind ? `btn btn-${kind}` : "btn";
  return el("button", { class: look, type: "button", onclick: () => onClick() }, label);
}
