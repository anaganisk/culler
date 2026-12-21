// Home's "Finding lookalikes" card: the model that runs on this computer, as GET /api/ai has it.

import { el } from "../dom.js";
import { announce } from "../live.js";
import { downloadModel, removeModel, stopDownload, watchModel } from "../model.js";
import { size } from "../text.js";
import { closeDialog, oneAtATime, openDialog, toast, toastError } from "../ui.js";
import { dayName } from "../when.js";

const STILL_OFF = 2000; // ms "Download again" waits for an answer that shows the download
const TITLE = "Finding lookalikes";
const BUSY = "Culler is busy with something else. You can go on when it's done.";
const COULDNT_CHECK = "Culler couldn't check the model just now.";
// Off: no model yet.
const OFF = "A model that runs on this computer helps Culler find lookalikes better.";
const ONE_TIME = (total) => `A one-time download of ${total}.`;
const PARTLY = (done) => `${done} is downloaded already.`;
const NO_ADD_ON =
  "A model could help Culler find lookalikes better, but the add-on it needs isn't installed.";
const HOW_TO_ADD = "culler doctor says how to add it.";
// Ready, but the add-on is gone (a new install of Culler without it): the model isn't used.
const HERE_NO_ADD_ON =
  "The model is here, but the add-on it needs isn't installed, so Culler doesn't use it.";
const DAMAGED = (error) => `The model file is damaged, so Culler doesn't use it: ${error}.`;
// Downloading.
const DOWNLOADING = "Downloading the model";
const MEANWHILE = "You can use Culler meanwhile.";
const DOWNLOADED = "Downloaded. Culler uses the model the next time it looks through a library.";
// Stopped or failed in this run: the server's words, then where the file comes from.
const FROM = (total, source) => `${total} from ${source.split(",")[0]}.`;
// The consent dialog (sketch AG): what, where from and under which licence, as the server says.
const ASK = "Download the lookalike model?";
const ONCE = "Culler downloads one file, once. After that it works without the internet again.";
const ONLY_HERE = "It runs only on this computer. Your photos never leave it.";
const OFFLINE_INSTALL = "Already have the file? In a terminal: culler model install FILE";
// The remove dialog (sketch AL).
const SURE = "Remove the lookalike model?";
const WITHOUT_IT =
  "Culler finds lookalikes without it from the next update. Your photos, marks and piles stay as they are. You can download it again any time.";
const REMOVED = (freed) => `Removed the model. ${size(freed)} freed.`;
// Ready.
const RUNS_ON = (device) => `On. Runs on ${device}.`;
const NOT_RUN_YET = "On. Culler starts using it the next time it looks through a library.";
const EACH_TIME = "Culler uses it each time it looks through a library.";
const FELL_BACK = (from, day, now) =>
  `${from} stopped working on ${day}, so Culler uses ${now} instead.`;
const SLOWER = " It is slower.";
const PROBLEMS = {
  model_unusable: "At the last update Culler couldn't run the model. culler doctor says why.",
  stopped_unexpectedly:
    "At the last update the model stopped unexpectedly. Culler tries again next time.",
  failed: "At the last update something went wrong with the model. Culler tries again next time.",
};
// Question 10: by the short names of the server.
const DEVICES = { CoreML: "Core ML", CPU: "the processor (CPU)" };

let parts = null; // the one card, drawn the first time

/** "CoreML" -> "Core ML", "CPU" -> "the processor (CPU)", any other as it is ("CUDA"). */
export function deviceName(short) {
  return DEVICES[short] ?? short;
}

/**
 * The card. It is the same element each time, filled from the last answer about the model, so a
 * button isn't swapped under somebody's finger. While `busy`, the model can't be removed.
 */
export function modelCard({ busy }) {
  parts ??= build();
  parts.busy = busy;
  // Drawn again, as after an update: where the model ran may have changed. The card goes into
  // the page as soon as it is drawn, before any answer can come.
  parts.unwatch?.();
  parts.unwatch = watchModel(onModel, { onFail, wanted });
  fill(parts);
  return parts.card;
}

/**
 * Whether the card still wants to hear of the model. Not once it has been in the page and is
 * gone (Home was left): until it is drawn again, nobody asks.
 */
function wanted() {
  if (parts.card.isConnected) parts.shown = true;
  return parts.card.isConnected || !parts.shown;
}

function onModel(body) {
  const before = parts.body?.model;
  parts.body = body;
  if (body.model.state !== "downloading") parts.stopping = false;
  // "Download again" stays off until an answer shows the download, or the state changed.
  if (parts.downloading && (body.model.state === "downloading" || parts.asked !== now(body))) {
    parts.downloading = false;
  }
  fill(parts);
  if (before) tellChange(before, body.model);
}

/** What "Download again" was pressed on: the model as the card showed it. */
function now(body) {
  return JSON.stringify(body.model);
}

/** The first question about the model failed: the card says so until an answer comes. */
function onFail() {
  parts.failed = true;
  fill(parts);
}

/** R10: a new state is announced, a new byte count isn't. */
function tellChange(before, model) {
  const was = before.state === "downloading";
  const is = model.state === "downloading";
  if (!was && is) announce(DOWNLOADING);
  else if (was && model.state === "ready") announce(DOWNLOADED);
  // Stopped or failed: maybe before this page saw it download at all.
  else if (!is && model.error && (was || model.error !== before.error)) announce(model.error);
}

function build() {
  const button = (id, look) => el("button", { class: look, id, type: "button", hidden: true });
  const parts = {
    lead: el("p", {}),
    bar: el("progress", { class: "bar", max: 1, "aria-label": "Download", hidden: true }),
    note: el("p", { class: "note" }),
    trouble: el("p", { class: "note trouble" }),
    get: button("model-get", "btn btn-small"),
    again: button("model-again", "btn btn-small"),
    remove: button("model-remove", "btn btn-small"),
    unwatch: null, // from watchModel, while the card listens
    halt: button("model-stop", "btn"),
    after: el("p", { class: "note" }),
    body: null,
    busy: false,
    shown: false, // it has been in the page
    failed: false, // the first question about the model got no answer
    stopping: false, // Stop was pressed and the download hasn't ended yet
    downloading: false, // a download was asked for and no answer shows it yet
    asked: "", // the model as it was then
  };
  parts.remove.textContent = "Remove the model";
  parts.halt.textContent = "Stop";
  parts.get.addEventListener("click", () => openConsent(parts.body.model));
  // Question 6: the user said yes to this file a moment ago, and the card still says what it is.
  parts.again.addEventListener("click", download);
  parts.halt.addEventListener("click", stop);
  parts.remove.addEventListener("click", oneAtATime(askRemove));
  const { get, again, remove, halt } = parts;
  parts.actions = el("div", { class: "model-actions" }, get, again, remove, halt);
  parts.card = el(
    "section",
    { class: "card span-4 full model-card" },
    el("h2", {}, TITLE),
    parts.lead,
    parts.bar,
    parts.note,
    parts.trouble,
    parts.actions,
    parts.after,
  );
  return parts;
}

/** A hyphen inside a word, made non-breaking (U+2011), so "onnx-community" never splits across lines. */
function keepWhole(text) {
  return text.replace(/(?<=\w)-(?=\w)/g, "\u2011");
}

/** Sketch AG. Nothing is sent unless the user presses "Download". */
function openConsent(model) {
  const row = (label, value) => [el("dt", {}, label), el("dd", {}, value)];
  const what = el(
    "dl",
    { class: "stat-list consent-list" },
    ...row("File", `${model.name}, ${size(model.size)}`),
    ...row("From", model.source),
    ...row("Licence", keepWhole(`${model.licence} (${model.licence_note})`)),
  );
  const body = el(
    "div",
    { class: "consent" },
    el("p", {}, ONCE),
    what,
    el("p", {}, ONLY_HERE),
    el("p", { class: "note" }, OFFLINE_INSTALL),
  );
  openDialog({
    title: ASK,
    body,
    actions: [
      { label: "Cancel" },
      {
        label: `Download ${size(model.size)}`,
        kind: "primary",
        onClick: async () => {
          await download();
          closeDialog();
        },
      },
    ],
  });
}

/** Sends the consent; a refusal is a toast in the server's words. */
async function download() {
  if (parts.downloading) return;
  parts.downloading = true;
  parts.asked = now(parts.body);
  fill(parts); // "Download again" is off until an answer shows the download
  try {
    await downloadModel();
    // An answer that shows nothing new (it ended at once in the same state) never reaches
    // onModel, so the button comes back after a bound, whatever the answers say.
    setTimeout(() => {
      parts.downloading = false;
      fill(parts);
    }, STILL_OFF);
  } catch (error) {
    parts.downloading = false;
    fill(parts);
    toastError(error);
  }
}

/** Sketch AL. Nothing is removed unless the user presses "Remove the model" in the dialog. */
function askRemove() {
  openDialog({
    title: SURE,
    body: WITHOUT_IT,
    actions: [
      { label: "Cancel" },
      {
        label: "Remove the model",
        kind: "set-aside",
        onClick: async () => {
          try {
            toast(REMOVED((await removeModel()).freed));
          } catch (error) {
            toastError(error);
          } finally {
            closeDialog(); // an onClick of ours doesn't close the dialog by itself
          }
        },
      },
    ],
  });
}

/** Stop is off from the press until the download has ended (sketch AH). */
async function stop() {
  if (parts.stopping) return;
  parts.stopping = true;
  fill(parts);
  try {
    await stopDownload();
  } catch (error) {
    parts.stopping = false;
    fill(parts);
    toastError(error);
  }
}

/** What the card says: each line or button the state has, the others hidden. */
function fill(parts) {
  const { body, busy } = parts;
  const focused = parts.actions.contains(document.activeElement);
  const shown = body ? describe(body, busy) : parts.failed ? { note: COULDNT_CHECK } : {};
  for (const name of ["lead", "note", "trouble", "after"]) {
    parts[name].textContent = shown[name] ?? "";
    parts[name].hidden = !shown[name];
  }
  parts.bar.hidden = shown.bar === undefined;
  if (shown.bar !== undefined) parts.bar.value = shown.bar;
  parts.get.hidden = !shown.get;
  parts.get.textContent = shown.get ?? "";
  for (const name of ["again", "remove", "halt"]) parts[name].hidden = !shown[name];
  if (shown.again) parts.again.textContent = shown.again;
  offIf(busy, parts.remove); // question 9
  offIf(parts.stopping, parts.halt);
  offIf(parts.downloading, parts.again);
  parts.actions.hidden = !(shown.get || shown.again || shown.remove || shown.halt);
  // The button that had the focus went with the state: the next one has it, not the page.
  if (focused && !parts.actions.contains(document.activeElement)) {
    parts.actions.querySelector("button:not([hidden])")?.focus();
  }
}

/** {lead, bar, note, trouble, get, again, remove, halt, after}: what there is to show. */
function describe({ model, addon, device }, busy) {
  if (model.state === "downloading") {
    return {
      lead: DOWNLOADING,
      bar: model.total ? Math.min(model.done / model.total, 1) : 0,
      note: of(model.done, model.total),
      halt: true,
      after: MEANWHILE,
    };
  }
  if (model.state === "broken") {
    const trouble = DAMAGED(model.error);
    return { trouble, get: "Get it again", remove: true, after: busy && BUSY };
  }
  if (model.state === "ready" && !addon.installed) {
    return { lead: HERE_NO_ADD_ON, note: HOW_TO_ADD, remove: true, after: busy && BUSY };
  }
  if (model.state === "ready") return ready(device, busy);
  if (model.error) {
    // Stopped or failed in this run (sketch AI): the server tells which by its words only.
    const line = model.error.startsWith("Stopped.") ? "lead" : "trouble";
    const after = FROM(size(model.size), model.source);
    return { [line]: model.error, again: "Download again", after };
  }
  if (!addon.installed) return { lead: NO_ADD_ON, note: HOW_TO_ADD };
  const { partial, size: whole } = model;
  const note = partial > 0 ? PARTLY(of(partial, whole)) : ONE_TIME(size(whole));
  return { lead: OFF, note, get: "Get the model" };
}

function ready({ runs_on: runsOn, fell_back: fellBack, problem }, busy) {
  let lead = NOT_RUN_YET;
  let note = null;
  if (runsOn) {
    lead = RUNS_ON(deviceName(runsOn));
    note = EACH_TIME;
    // Not from the provider it runs on: that one crashed too (the server stores no provider
    // then), and the line would contradict itself.
    if (fellBack && fellBack.from !== runsOn) {
      const now = runsOn === "CPU" ? "the processor" : deviceName(runsOn);
      const day = dayOf(fellBack.at);
      note = FELL_BACK(deviceName(fellBack.from), day, now) + (runsOn === "CPU" ? SLOWER : "");
    }
  }
  return { lead, note, trouble: PROBLEMS[problem], remove: true, after: busy && BUSY };
}

/** "41.2 of 88.5 MB"; with both units when they differ ("850 KB of 88.5 MB"). */
function of(done, total) {
  const [amount, unit] = size(done).split(" ");
  const whole = size(total);
  return whole.endsWith(` ${unit}`) ? `${amount} of ${whole}` : `${size(done)} of ${whole}`;
}

/** "Sunday, 20 Dec" for the day `iso` was on here; the year too when it isn't this one. */
function dayOf(iso) {
  const at = new Date(iso);
  const day = { year: at.getFullYear(), month: at.getMonth() + 1, day: at.getDate() };
  return dayName(day, new Date().getFullYear());
}

/** A button that does nothing now. The words beside it say why. It can still have the focus. */
function offIf(off, button) {
  button.classList.toggle("off", off);
  button.ariaDisabled = off ? "true" : null;
}
