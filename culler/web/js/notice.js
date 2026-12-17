// The full-page notices: Culler isn't running, or this page is from an earlier run. They need
// nothing from the server.

import { isRunning } from "./api.js";
import { el } from "./dom.js";
import { closeDialog } from "./ui.js";

const EVERY = 3000; // ms between looks whether Culler is back
const BACK = "Culler is running again. Reload this page.";

/** Shows why the page was lost, in place of everything, an open dialog too. */
export function showNotice({ code, message }) {
  closeDialog();
  const card = el("section", { class: "card span-12 notice", role: "alert" });
  document.body.replaceChildren(el("div", { id: "app" }, el("main", { class: "grid" }, card)));
  document.title = "Culler";
  if (code === "gone") {
    fill(card, message);
    waitForCuller(() => fill(card, BACK, reloadButton()));
  } else {
    fill(card, message, reloadButton());
  }
}

/** The first sentence is the title. */
function fill(card, message, ...more) {
  const end = message.indexOf(". ") + 1;
  card.replaceChildren(
    el("h1", {}, message.slice(0, end)),
    el("p", {}, message.slice(end + 1)),
    ...more,
  );
}

function reloadButton() {
  const onclick = () => location.reload();
  return el("button", { class: "btn btn-primary", type: "button", onclick }, "Reload");
}

/** A new run has a new token, so this page can't go on by itself: it offers to reload. */
function waitForCuller(onBack) {
  setTimeout(async () => {
    if (!document.hidden && (await isRunning())) onBack();
    else waitForCuller(onBack);
  }, EVERY);
}
