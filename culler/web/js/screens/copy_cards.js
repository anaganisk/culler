// The cards of the Copies screen that Bursts doesn't have (sketches F and G). They only draw
// what they are given: the requests are in copies.js. Names reach the page as text only.

import { el } from "../dom.js";
import { count, number, size } from "../text.js";
import { countWord, dayName, parseTaken } from "../when.js";
import { buttonName, check, stem, thumbnail } from "./pile_cards.js";

/** Where a copy is: its folder, or the library's name for the library's own top folder. */
export function folderOf(photo, library) {
  return photo.folder || library;
}

/** The copy Culler keeps: our pick. */
export const pickOf = (set) =>
  set.photos.find((photo) => photo.id === set.keeper_photo_id) ?? set.photos[0];

/** "DSCF2042.JPG in 2024/Wedding, our pick": the big picture's alt text. */
export function altText(photo, set, library) {
  return [`${photo.name} in ${folderOf(photo, library)}`, ...states(photo, set)].join(", ");
}

function states(photo, set) {
  const state = [
    photo.id === set.keeper_photo_id && "our pick",
    photo.mark === "keep" && "kept",
    photo.mark === "set_aside" && "set aside",
  ];
  return state.filter(Boolean);
}

/** C3 for our pick, as the server says it; for another copy, which one it is the same as. */
export function reasonLine(photo, set, library) {
  const pick = pickOf(set);
  if (photo.id === pick.id) return set.why;
  return `is the same photo as ${pick.name} in ${folderOf(pick, library)}.`;
}

/** C5, sketch F: "12 of 1,240" and our pick's day, the title, the line, Back and Next set. */
export function titleCard({ set, place, total, thisYear, onBack, onNext }) {
  const taken = parseTaken(pickOf(set).taken_at);
  const n = set.photos.length;
  const move = (id, label, action) => {
    const button = el(
      "button",
      { class: "btn btn-small", id, type: "button", onclick: action ?? undefined },
      label,
    );
    if (!action) {
      button.classList.add("off");
      button.ariaDisabled = "true";
    }
    return button;
  };
  return el(
    "section",
    { class: "card span-5 pile-title" },
    el(
      "p",
      { class: "pile-meta" },
      el("span", {}, `${number(place)} of ${number(total)}`),
      taken && el("span", {}, dayName(taken, thisYear)),
    ),
    el("h1", {}, titleOf(set)),
    el(
      "p",
      {},
      `The same photo, byte for byte, in ${countWord(n)} places. ` +
        "Keep one and set the others aside.",
    ),
    el(
      "div",
      { class: "pile-moves" },
      move("back", "Back", onBack),
      move("next-set", "Next set", onNext),
    ),
  );
}

/** "Three copies of DSCF2042" */
export function titleOf(set) {
  return `${countWord(set.photos.length, true)} copies of ${stem(pickOf(set).name)}`;
}

/** Sketch G: a row each, our pick first. `shown` is the copy on the big photo. */
export function copiesCard({ set, library, shown, onChoose }) {
  const rows = set.photos.map((photo) => {
    const pick = photo.id === set.keeper_photo_id;
    const folder = folderOf(photo, library);
    const bytes = size(photo.bytes);
    const caption =
      (photo.mark === "keep" && "Kept") ||
      (photo.mark === "set_aside" && "Set aside") ||
      (pick && "Our pick") ||
      null;
    const look = [
      "copy-row",
      pick && "pick",
      photo.mark === "keep" && "kept",
      photo.mark === "set_aside" && "set-aside",
    ];
    const button = el(
      "button",
      {
        class: look.filter(Boolean).join(" "),
        id: `copy-${photo.id}`,
        type: "button",
        "aria-label": buttonName([folder, photo.name, bytes, caption], states(photo, set)),
        "aria-pressed": String(photo.id === shown),
        onclick: () => onChoose(photo.id),
      },
      el("span", { class: "copy-folder" }, folder),
      el("span", { class: "copy-file" }, `${photo.name} · ${bytes}`),
      caption &&
        el("span", { class: "copy-caption" }, photo.mark === "keep" && check(), caption),
    );
    return el("li", {}, button);
  });
  return el(
    "section",
    { class: "card span-5 shots-card" },
    el("h2", { class: "visually-hidden" }, `The ${countWord(set.photos.length)} copies`),
    el("ul", { class: "copy-list" }, ...rows),
  );
}

/** C5: what the copies of this set but the one on show take, every library's extra copies, and
 * what is set aside so far. */
export function spaceCard({ these, every, setAside }) {
  const row = (label, value) => [el("dt", {}, label), el("dd", {}, size(value))];
  return el(
    "section",
    { class: "card span-7 half" },
    el("h2", {}, "Space you'll get back"),
    el(
      "dl",
      { class: "stat-list" },
      ...row("From these copies", these),
      ...row("From every copy", every),
      ...row("Set aside so far", setAside),
    ),
  );
}

/** Our pick of the next set and where it is, or that there is none. */
export function upNextCard(set, library) {
  const title = el("h2", {}, "Up next");
  if (!set) {
    const none = el("p", { class: "note" }, "Nothing after this one.");
    return el("section", { class: "card span-5 half up-next" }, title, none);
  }
  const pick = pickOf(set);
  return el(
    "section",
    { class: "card span-5 half up-next" },
    title,
    el(
      "div",
      { class: "next-shots next-copy" },
      el("span", { class: "next-shot" }, thumbnail(pick, pick.name)),
    ),
    el(
      "p",
      { class: "note" },
      `${count(set.photos.length, "copy", "copies")}, in ${folderOf(pick, library)}`,
    ),
  );
}
