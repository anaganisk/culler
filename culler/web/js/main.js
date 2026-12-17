// Starts the app and decides what is on screen: the address, the libraries and the running job
// in, one screen out.

import { ApiError, onLost, pageIsLost } from "./api.js";
import { startJob, watchJob } from "./job.js";
import { loadLibraries } from "./libraries.js";
import { announce } from "./live.js";
import { showNotice } from "./notice.js";
import "./press.js";
import { go, onRoute } from "./router.js";
import { analysing } from "./screens/analysing.js";
import { firstRun } from "./screens/first_run.js";
import { openFolderPicker } from "./screens/folder_picker.js";
import { home } from "./screens/home.js";
import { problem } from "./screens/problem.js";
import { soon } from "./screens/soon.js";
import { renderShell, SCREENS, setActive, setScreen } from "./shell.js";
import { count } from "./text.js";

let screen = "home"; // the name in the address
let libraries = null; // until they are loaded
let refusal = null; // why they couldn't be, an ApiError
let job; // the running one, else the last one, or null; undefined until the first answer
let result = null; // a job that has just ended and isn't announced yet
let shown = null; // what is on screen, so that the same isn't drawn again
let turn = 0; // counts loads: only the last one counts

const isRunning = (some) => ["running", "stopping"].includes(some?.state);
const nameOf = (id) => libraries?.find((library) => library.id === id)?.name;

/** Loads the libraries again and shows what is new. */
async function refresh() {
  turn += 1;
  const mine = turn;
  let found = null;
  let error = null;
  try {
    found = await loadLibraries();
  } catch (reason) {
    if (!(reason instanceof ApiError)) throw reason;
    error = reason;
  }
  if (mine !== turn || pageIsLost()) return;
  libraries = found ?? libraries;
  refusal = error;
  draw();
  if (refusal || !result) return;
  const text = resultText(result);
  result = null;
  if (text) announce(text);
}

function onJob(now) {
  const before = job;
  job = now;
  if (isRunning(now)) {
    if (now.library_id === null || nameOf(now.library_id)) draw();
    else refresh(); // added in another tab, or just now
    return;
  }
  const isNews = before !== undefined && (before?.id !== now?.id || isRunning(before));
  if (now && isNews) result = now;
  refresh(); // the screen stays as it is until the new counts are there
}

/** How a job ended, for a screen reader. Home shows the same. */
function resultText({ kind, state, library_id: id, error }) {
  if (state === "failed") return error;
  const library = libraries?.find((one) => one.id === id);
  if (kind !== "update" || !library) return null;
  if (state === "done") return `Culler has looked through ${library.name}.`;
  const { waiting } = library;
  return waiting > 0 ? `Stopped. ${count(waiting, "file")} still to look at.` : "Stopped.";
}

function draw() {
  if (job === undefined || !(libraries || refusal)) return;
  if (refusal) {
    show(["problem", refusal.message], () =>
      problem({ message: refusal.message, onRetry: refresh }),
    );
  } else if (libraries.length === 0) {
    show(["first run"], () => firstRun({ onChoose: choose }));
  } else if (screen !== "home") {
    show(["soon", screen], () => soon(SCREENS.get(screen)));
  } else if (isRunning(job) && ["update", "recover"].includes(job.kind)) {
    const cards = analysing({ job, name: nameOf(job.library_id) ?? "your photos" });
    show(["analysing"], () => cards);
  } else {
    const busy = isRunning(job);
    show(["home", libraries, busy || job], () =>
      home({ libraries, job, busy, onLook: look, onAdd: choose }),
    );
  }
}

function show(what, cards) {
  const key = JSON.stringify(what);
  if (key === shown) return;
  shown = key;
  setScreen(...cards());
}

function choose() {
  openFolderPicker({
    onAdded: () => {
      go("home");
      refresh();
    },
  });
}

function look({ id }) {
  return startJob(`/api/libraries/${id}/update`);
}

renderShell(document.getElementById("app"));
const stopRoutes = onRoute((name) => {
  screen = name;
  setActive(name);
  draw();
  refresh();
});
const stopWatching = watchJob(onJob);
onLost((error) => {
  stopRoutes();
  stopWatching();
  showNotice(error);
});
