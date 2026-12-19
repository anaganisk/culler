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
import { openBursts } from "./screens/bursts.js";
import { openCopies } from "./screens/copies.js";
import { openEveryPhoto, openKeepers } from "./screens/every_photo.js";
import { firstRun } from "./screens/first_run.js";
import { openFolderPicker } from "./screens/folder_picker.js";
import { openHolding } from "./screens/holding.js";
import { home, RECOVERY_FAILED } from "./screens/home.js";
import { problem } from "./screens/problem.js";
import { openSoft } from "./screens/soft.js";
import {
  drawWhenFree,
  onHeldDropped,
  renderShell,
  SCREENS,
  setActive,
  setHints,
  setScreen,
} from "./shell.js";
import { count, number } from "./text.js";

let screen = "home"; // the name in the address
let libraries = null; // until they are loaded
let refusal = null; // why they couldn't be, an ApiError
let job; // the running one, else the last one, or null; undefined until the first answer
let result = null; // a job that has just ended and isn't announced yet
let shown = null; // what is on screen, so that the same isn't drawn again
let turn = 0; // counts loads: only the last one counts
let loading = 0; // loads under way
let later = 0; // timer: another load, while the running job's library isn't known yet
let opened = null; // the screen of OWN that is open (Bursts, Soft, …), while it is open

const AGAIN = 500; // ms, as often as the job is asked for
const STARS = ["1–5", "Stars. The same number again clears them"];
const ROW_ARROWS = "← →"; // on a screen that goes through one photo after another
const IN_THE_GRID = ["← → ↑ ↓", "Move through the photos"];
const GRID_KEYS = [
  ["P", "Keep the selected photo"],
  ["X", "Set it aside"],
  ["U", "Clear its mark"],
  STARS,
  ["Space", "Full screen"],
  IN_THE_GRID,
];
/**
 * The screens that draw themselves, with their keys in the top bar and every key in the Keys
 * dialog (K14, sketch AD), and what is left on their pill. As measured by test_shell.py (K15),
 * `keysOnly`: from 900 to 1279 px no line fits the top bar beside the "Keys" pill, so only the
 * pill shows there; `shortOnly`: from 1280 px the long line doesn't fit, so the short one shows.
 */
const OWN = {
  bursts: {
    open: openBursts,
    keys: [
      ["P", "keep"],
      ["X", "set aside"],
      ["U", "clear"],
      ["1–5", "stars"],
      ["A", "keep our pick", "our pick"],
      ["S", "sharp areas", "sharp"],
    ],
    allKeys: [
      ["P", "Keep the shot on show"],
      ["X", "Set it aside"],
      ["U", "Clear its mark"],
      STARS,
      ["A", "Keep our pick, set the rest aside"],
      ["S", "Show sharp areas"],
      ["Space", "Full screen"],
      ["C", "Compare"],
      [ROW_ARROWS, "The shot before or after"],
    ],
    keysOnly: true,
    shortOnly: true,
    left: "left",
  },
  copies: {
    open: openCopies,
    keys: [
      ["P", "keep"],
      ["X", "set aside"],
      ["U", "clear"],
      ["A", "keep this copy", "this copy"],
    ],
    allKeys: [
      ["P", "Keep the copy on show"],
      ["X", "Set it aside"],
      ["U", "Clear its mark"],
      ["A", "Keep this copy, set the others aside"],
      ["Space", "Full screen"],
      [ROW_ARROWS, "The copy before or after"],
    ],
    keysOnly: true,
    left: "copies_left",
  },
  soft: {
    open: openSoft,
    keys: [
      ["P", "keep anyway", "keep"],
      ["X", "set aside"],
      ["U", "clear"],
      ["1–5", "stars"],
      ["S", "sharp areas", "sharp"],
    ],
    allKeys: [
      ["P", "Keep the photo on show anyway"],
      ["X", "Set it aside"],
      ["U", "Clear its mark"],
      STARS,
      ["S", "Show sharp areas"],
      ["Space", "Full screen"],
      ["C", "Compare"],
      [ROW_ARROWS, "The photo before or after"],
    ],
    keysOnly: true,
    shortOnly: true,
    left: "soft_left",
  },
  keepers: {
    open: openKeepers,
    keys: [
      ["P", "keep"],
      ["X", "set aside"],
      ["U", "clear"],
      ["1–5", "stars"],
    ],
    allKeys: GRID_KEYS,
    keysOnly: true,
    left: null, // its pill has the kept photos of the library it shows, which it says itself
  },
  holding: {
    open: openHolding,
    keys: [], // nothing that moves or deletes files has a key (question 10)
    left: null, // its pill has the photos in the Holding area of the library it shows
  },
  photos: {
    open: openEveryPhoto,
    keys: [
      ["P", "keep"],
      ["X", "set aside"],
      ["U", "clear"],
      ["1–5", "stars"],
    ],
    allKeys: GRID_KEYS,
    keysOnly: true,
    left: null, // its pill has the photos of the library it shows, which it says itself
  },
};
const isRunning = (some) => ["running", "stopping"].includes(some?.state);
const isUpdating = (some) => isRunning(some) && ["update", "recover"].includes(some.kind);
const nameOf = (id) => libraries?.find((library) => library.id === id)?.name;
/** The running job is about a library that isn't loaded yet: added in another tab, or now. */
const isNew = () => isRunning(job) && job.library_id !== null && !nameOf(job.library_id);

/** Loads the libraries again and shows what is new. */
async function refresh() {
  turn += 1;
  const mine = turn;
  let found = null;
  let error = null;
  loading += 1;
  try {
    found = await loadLibraries();
  } catch (reason) {
    if (!(reason instanceof ApiError)) throw reason;
    error = reason;
  } finally {
    loading -= 1;
  }
  if (mine !== turn || pageIsLost()) return;
  libraries = found ?? libraries;
  refusal = error;
  draw();
  if (!refusal && isNew()) {
    clearTimeout(later); // it may not be in yet: look again in a moment
    later = setTimeout(() => loading || !isNew() || refresh(), AGAIN);
  }
  if (refusal || !result) return;
  const text = resultText(result);
  result = null;
  if (text) announce(text);
}

function onJob(now) {
  const before = job;
  job = now;
  if (isRunning(now)) {
    draw();
    // A load under way is never thrown away for this: with a slow answer none would ever end.
    if (isNew() && !loading) refresh();
    return;
  }
  const isNews = before !== undefined && (before?.id !== now?.id || isRunning(before));
  // A move that was cut short is finished when Culler starts, maybe before the page is there.
  const isFirstSight = before === undefined && now?.kind === "recover" && now.state === "failed";
  if (now && (isNews || isFirstSight)) result = now;
  refresh(); // the screen stays as it is until the new counts are there
}

/** How a job ended, for a screen reader. Home shows the same. */
function resultText({ kind, state, library_id: id, error }) {
  if (state === "failed") return kind === "recover" ? RECOVERY_FAILED : error;
  const library = libraries?.find((one) => one.id === id);
  if (kind !== "update" || !library) return null;
  if (state === "done") return `Culler has looked through ${library.name}.`;
  const { waiting } = library;
  return waiting > 0 ? `Stopped. ${count(waiting, "file")} still to look at.` : "Stopped.";
}

function draw() {
  // While Culler looks through a library, there is one, if not loaded yet.
  const updating = isUpdating(job);
  if (job === undefined || !(libraries || refusal || updating)) return;
  if (refusal) {
    show(["problem", refusal.message], () =>
      problem({ message: refusal.message, onRetry: refresh }),
    );
  } else if (!libraries?.length && !updating) {
    show(["first run"], () => firstRun({ onChoose: choose }));
  } else if (OWN[screen]) {
    showOwn(screen);
  } else if (updating) {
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
  opened?.close();
  opened = null;
  setHints();
  drawWhenFree(() => setScreen(...cards())); // built when no control is held down
}

/** Bursts, Copies, Soft, Keepers, the Holding area and Every photo draw themselves, as their
 * piles, sets, photos and pages come. What is left is on the pill of Bursts, Copies and Soft;
 * the others put their count there themselves. */
function showOwn(name) {
  const own = OWN[name];
  if (own.left) {
    const sorted = (libraries ?? []).filter((library) => library.sorted);
    const left = sorted.reduce((sum, library) => sum + library[own.left], 0);
    setActive(name, sorted.length > 0 ? `${number(left)} left` : null);
  }
  const key = JSON.stringify([name]);
  if (shown !== key) {
    shown = key;
    opened?.close();
    setHints();
    opened = own.open({
      render: (cards) => setScreen(...cards),
      showKeys: (on) => {
        const { keys, allKeys, keysOnly, shortOnly } = own;
        setHints(on ? keys : [], { screen: SCREENS.get(name), allKeys, keysOnly, shortOnly });
      },
      changed: refresh, // the counts, and what is left
      showCount: (text) => setActive(name, text),
    });
  }
  opened.update({ libraries: libraries ?? [], job });
}

function choose() {
  openFolderPicker({
    onAdded: (job) => {
      // The update is shown at once: the next answer about the job may come after the libraries.
      // The new address comes a moment later (hashchange), so the screen is Home already.
      screen = "home";
      if (job) onJob(job);
      go("home");
      refresh();
    },
  });
}

function look({ id }) {
  return startJob(`/api/libraries/${id}/update`);
}

renderShell(document.getElementById("app"));
onHeldDropped(() => (shown = null)); // what was dropped was never shown: draw again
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
