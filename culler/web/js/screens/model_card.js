// Home's "Finding lookalikes" card: the model that runs on this computer, as GET /api/ai has it.

import { el } from "../dom.js";
import { askModel, watchModel } from "../model.js";
import { size } from "../text.js";
import { dayName } from "../when.js";

const TITLE = "Finding lookalikes";
const BUSY = "Culler is busy with something else. You can go on when it's done.";
// Off: no model yet.
const OFF = "A model that runs on this computer helps Culler find lookalikes better.";
const ONE_TIME = (total) => `A one-time download of ${total}.`;
const PARTLY = (done) => `${done} is downloaded already.`;
const NO_ADD_ON =
  "A model could help Culler find lookalikes better, but the add-on it needs isn't installed.";
const HOW_TO_ADD = "culler doctor says how to add it.";
const DAMAGED = (error) => `The model file is damaged, so Culler doesn't use it: ${error}.`;
// Downloading.
const DOWNLOADING = "Downloading the model";
const MEANWHILE = "You can use Culler meanwhile.";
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
  parts.shown = false; // not in the page yet
  // Drawn again, as after an update: where the model ran may have changed.
  if (parts.unwatch) askModel();
  else parts.unwatch = watchModel(onModel);
  fill(parts);
  return parts.card;
}

function onModel(body) {
  parts.body = body;
  if (parts.card.isConnected) parts.shown = true;
  else if (parts.shown) {
    // Home is gone: nobody needs to hear of the model until the card is shown again.
    parts.unwatch();
    parts.unwatch = null;
    return;
  }
  fill(parts);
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
    shown: false,
  };
  parts.remove.textContent = "Remove the model";
  parts.halt.textContent = "Stop";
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

/** What the card says: each line or button the state has, the others hidden. */
function fill(parts) {
  const { body, busy } = parts;
  const shown = body ? describe(body, busy) : {};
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
  parts.actions.hidden = !(shown.get || shown.again || shown.remove || shown.halt);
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
  if (model.state === "ready") return ready(device, busy);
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
    if (fellBack) {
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
