// What every address shows until there is a library.

import { el } from "../dom.js";

export function firstRun({ onChoose }) {
  return [
    el(
      "section",
      { class: "card span-7 roomy stack middle" },
      el("h1", {}, "Start with a folder of photos"),
      el(
        "p",
        {},
        "Culler finds copies, bursts and lookalikes in it, and suggests which photos to keep.",
      ),
      el(
        "button",
        { class: "btn btn-primary", id: "choose", type: "button", onclick: onChoose },
        "Choose a folder",
      ),
    ),
    el(
      "section",
      { class: "card span-5 full" },
      el("h2", {}, "What happens next"),
      el(
        "ol",
        { class: "lines" },
        el("li", {}, "Culler looks through the folder. You can stop and go on later."),
        el("li", {}, "It puts copies, bursts and lookalikes together."),
        el("li", {}, "You choose what to keep. Our pick is only a suggestion."),
      ),
    ),
    el(
      "section",
      { class: "card span-7 half" },
      el("h2", {}, "Your photos stay on this computer"),
      el("p", {}, "Culler does all its work here. Nothing is uploaded."),
    ),
    el(
      "section",
      { class: "card span-5 half" },
      el("h2", {}, "Nothing is deleted until you say so"),
      el("p", {}, "What you set aside goes to the Holding area first."),
    ),
  ];
}
