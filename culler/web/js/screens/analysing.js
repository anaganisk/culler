// What Home shows while Culler looks through a library.

import { el } from "../dom.js";
import { stopJob } from "../job.js";
import { announce } from "../live.js";
import { count, number } from "../text.js";
import { markBusy, oneAtATime } from "../ui.js";

const NEXT = [
  "Culler puts copies, bursts and lookalikes together.",
  "Home shows how many there are.",
  "You choose what to keep. Our pick is only a suggestion.",
];
// When Culler starts and an earlier move was cut short.
// Question 11: the Holding area is a link to it.
const NEXT_AFTER_MOVE = [
  () => [
    "The photos of that move go to the ",
    el("a", { href: "#/holding" }, "Holding area"),
    ", or back to where they were.",
  ],
  "Then you can go on where you left off.",
];

const STOPPING = "Stopping. Culler finishes what it has started first.";

let parts = null; // the one set of cards, drawn the first time

/**
 * The cards for `job`, which runs on the library called `name`. They are the same elements each
 * time, with the new numbers in them, so a button isn't swapped under somebody's finger.
 * A new step is announced, a new number isn't.
 */
export function analysing({ job, name }) {
  parts ??= build();
  parts.job = job;
  const [title, text, value] = describe(job, name);
  if (parts.title.isConnected && parts.title.textContent !== title) announce(title);
  parts.title.textContent = title;
  parts.text.textContent = text;
  if (value === null) parts.bar.removeAttribute("value"); // nobody knows how far
  else parts.bar.value = value;
  fillStop(parts);
  const next = job.kind === "recover" ? NEXT_AFTER_MOVE : NEXT;
  if (parts.lines !== next) {
    // Only when they change: a link in them keeps the keyboard focus.
    parts.lines = next;
    const lines = next.map((line) => (typeof line === "function" ? line() : [line]));
    parts.next.replaceChildren(...lines.map((line) => el("li", {}, ...line)));
  }
  return parts.cards;
}

/** [heading, line under it, share that is done or null] */
function describe({ kind, step, done, total }, name) {
  if (kind === "recover" || step === "recover") {
    return [
      "Finishing an earlier move",
      "It was cut short, so Culler puts that right first.",
      null,
    ];
  }
  if (step === "analyse") {
    const title = `Looking through ${name}`;
    if (total === 0) return [title, "Getting ready", 0]; // it isn't counted yet
    return [title, `${number(done)} of ${count(total, "file")}`, done / total];
  }
  if (step === "compare") {
    // Files whose start and end are alike are read in full, to be sure they are copies.
    const title = "Comparing copies";
    if (total === 0) return [title, "Getting ready", 0];
    const what = total === 1 ? "file that may be a copy" : "files that may be copies";
    return [title, `${number(done)} of ${number(total)} ${what}`, done / total];
  }
  if (step === "embed") {
    // One lookalike vector per photo, made from its thumbnail.
    const title = "Looking for lookalikes";
    if (total === 0) return [title, "Getting ready", 0];
    return [title, `${number(done)} of ${count(total, "photo")}`, done / total];
  }
  if (step === "group") {
    return ["Putting piles together", `Culler has looked at every file in ${name}.`, 1];
  }
  return ["Finding your photos", `Culler is listing the files in ${name}.`, null];
}

function fillStop(parts) {
  const { job, stop, later } = parts;
  const stopping = job.state === "stopping";
  if (stopping && parts.stopping !== job.id && stop.isConnected) announce(STOPPING);
  if (stopping) parts.stopping = job.id; // said once
  stop.hidden = !job.stoppable;
  later.hidden = !job.stoppable;
  stop.classList.toggle("off", stopping);
  stop.ariaDisabled = stopping ? "true" : null;
  markBusy(); // while the press itself is under way
  later.textContent = stopping ? STOPPING : "You can stop and go on later.";
}

function build() {
  const title = el("h1", {});
  const text = el("p", {});
  const bar = el("progress", { class: "bar", max: 1, "aria-label": "Progress" });
  const press = oneAtATime(() => stopJob(parts.job.id));
  const onclick = async (event) => {
    await press(event);
    fillStop(parts); // the news that it stops may have come before this press was through
  };
  const stop = el("button", { class: "btn", id: "stop", type: "button", onclick }, "Stop");
  const later = el("p", { class: "note" });
  const next = el("ol", { class: "lines" });
  const cards = [
    el(
      "section",
      { class: "card span-7 rows-2 stack middle" },
      title,
      text,
      bar,
      el("div", {}, stop),
      later,
    ),
    el("section", { class: "card span-5 half" }, el("h2", {}, "What happens next"), next),
    el(
      "section",
      { class: "card span-5 half" },
      el("h2", {}, "Nothing is deleted until you say so"),
      el("p", {}, "What you set aside goes to the Holding area first."),
    ),
  ];
  return { cards, title, text, bar, stop, later, next, lines: null, job: null, stopping: null };
}
