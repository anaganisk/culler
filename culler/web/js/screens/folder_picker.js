// Choosing a folder, in a dialog. A web page can't open the computer's own folder window and get
// the real path back, so Culler has its own.

import { ApiError, get, LIMIT, post } from "../api.js";
import { el } from "../dom.js";
import { startJob } from "../job.js";
import { announce } from "../live.js";
import { count, folderName } from "../text.js";
import { closeDialog, openDialog, toast } from "../ui.js";

const NO_FOLDER = "Open a folder first.";
// If the server ever had none to name: it says so itself when it can't list them (U15).
const NO_DRIVES = "Culler can't list the drives of this computer. Try again.";

/**
 * Opens the dialog at the home folder. "Use this folder" adds the one that is open as a library
 * and starts looking through it. Then the dialog closes and `onAdded` is called with the job
 * that was started. If Culler can't start now, the folder is added all the same, a toast says
 * why it has to wait, and `onAdded` gets null.
 */
export function openFolderPicker({ onAdded }) {
  let here = null; // what is on screen, as GET /api/folders answered; null for the drives
  let turn = 0; // counts requests: only the answer to the last one is shown

  const button = (label, onclick) =>
    el("button", { class: "btn btn-small", type: "button", onclick }, label);
  const home = button("Home", () => open(null));
  const toDrives = button("Drives", showDrives);
  const up = button("Up", () => here?.parent && open(here.parent));
  const path = el("p", { class: "picker-path" });
  const list = el("ul", { class: "picker-list", "aria-label": "Folders" });
  const message = el("p", { class: "picker-message", hidden: true });

  openDialog({
    title: "Choose a folder",
    body: el(
      "div",
      { class: "stack" },
      el("div", { class: "picker-row" }, home, toDrives),
      el("div", { class: "picker-row" }, path, up),
      list,
      el("p", { class: "reassure" }, "Culler only looks. It never changes your photos here."),
      message,
    ),
    actions: [{ label: "Cancel" }, { label: "Use this folder", kind: "primary", onClick: use }],
  });
  open(null);

  /** Shows what is in the folder at `target`, by default the home folder. */
  async function open(target, fromRow = false) {
    turn += 1;
    const mine = turn;
    let found = null;
    let refusal = null;
    try {
      const query = target === null ? "" : `?path=${encodeURIComponent(target)}`;
      found = await get(`/api/folders${query}`, LIMIT);
    } catch (error) {
      refusal = asRefusal(error);
    }
    if (mine !== turn || !list.isConnected) return;
    if (refusal) {
      say(refusal.message);
      return;
    }
    here = found;
    show(found.path, found.parent !== null, found.folders, "No folders in here.");
    announce(`${folderName(found.path)}, ${count(found.folders.length, "folder")}`);
    if (fromRow) (list.querySelector("button") ?? up).focus();
  }

  /** The one drive, or the list of them. If they can't be listed, what is open stays. */
  async function showDrives() {
    turn += 1;
    const mine = turn;
    let drives = null;
    let refusal = null;
    try {
      ({ drives } = await get("/api/drives", LIMIT));
    } catch (error) {
      refusal = asRefusal(error);
    }
    if (mine !== turn || !list.isConnected) return;
    if (refusal || drives.length === 0) {
      say(refusal?.message ?? NO_DRIVES);
      return;
    }
    if (drives.length === 1) {
      open(drives[0].path);
      return;
    }
    here = null;
    show("Drives", false, drives, NO_DRIVES);
    announce(`Drives, ${count(drives.length, "drive")}`);
  }

  function show(title, canGoUp, folders, nothing) {
    say(null);
    path.textContent = title;
    up.ariaDisabled = canGoUp ? null : "true"; // not `disabled`, which would lose the focus
    up.classList.toggle("off", !canGoUp);
    const rows = folders.map((folder) =>
      el(
        "li",
        {},
        el(
          "button",
          { class: "picker-folder", type: "button", onclick: () => open(folder.path, true) },
          folder.name,
        ),
      ),
    );
    if (rows.length === 0) rows.push(el("li", { class: "picker-nothing" }, nothing));
    list.replaceChildren(...rows);
    list.scrollTop = 0;
  }

  function say(text) {
    message.hidden = text === null;
    message.textContent = text ?? "";
    if (text !== null) announce(text);
  }

  async function use() {
    if (!here) {
      say(NO_FOLDER);
      return;
    }
    turn += 1; // a folder that is still opening doesn't any more
    const chosen = here.path;
    let added;
    try {
      added = await post("/api/libraries", { path: chosen });
    } catch (error) {
      say(asRefusal(error).message);
      return;
    }
    let job = null;
    let refusal = null;
    try {
      job = await startJob(`/api/libraries/${added.id}/update`);
    } catch (error) {
      refusal = asRefusal(error);
    }
    closeDialog();
    if (refusal) toast(`Added ${folderName(chosen)}. ${refusal.message}`);
    onAdded(job);
  }
}

/** The error if the server sent it. Anything else is a mistake in our own code. */
function asRefusal(error) {
  if (error instanceof ApiError) return error;
  throw error;
}
