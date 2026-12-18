// The cards of the Soft screen that Bursts' and Copies' don't have (sketches T and U). They
// only draw what they are given: the requests are in soft.js. Names reach the page as text only.

import { el } from "../dom.js";
import { number } from "../text.js";
import { dayName, parseTaken } from "../when.js";
import { folderOf } from "./copy_cards.js";
import { moveButton, stem, thumbnail } from "./pile_cards.js";

export const BOXES_SAY = "The boxes show its sharpest parts.";
const LINE = "Have a look, then keep it anyway or set it aside.";

/** Sketch T: "Soft next to the rest of its burst", "Soft next to its lookalikes", "Soft all
 * over". */
export function titleOf(photo) {
  if (photo.why !== "pile") return "Soft all over";
  return photo.pile_kind === "burst"
    ? "Soft next to the rest of its burst"
    : "Soft next to its lookalikes";
}

/** S12: "DSCF2041.JPG, soft", then ", kept" or ", set aside" once decided. */
export function altText(photo) {
  const mark = { keep: "kept", set_aside: "set aside" }[photo.mark];
  return [`${photo.name}, soft`, mark].filter(Boolean).join(", ");
}

/** Sketch T: "12 of 310" and the day, the title, the line, Back and Next photo. */
export function titleCard({ photo, place, total, thisYear, onBack, onNext }) {
  const taken = parseTaken(photo.taken_at);
  return el(
    "section",
    { class: "card span-5 pile-title" },
    el(
      "p",
      { class: "pile-meta" },
      el("span", {}, `${number(place)} of ${number(total)}`),
      taken && el("span", {}, dayName(taken, thisYear)),
    ),
    el("h1", {}, titleOf(photo)),
    el("p", {}, LINE),
    el(
      "div",
      { class: "pile-moves" },
      moveButton("back", "Back", onBack),
      moveButton("next-photo", "Next photo", onNext),
    ),
  );
}

/**
 * Sketch U: why it looks soft. In a pile, the sharpest's thumbnail (a picture, not a button)
 * and how it compares; alone, what else looks like this. `boxes`: the sharp areas are on the
 * photo, and the card says what they show.
 */
export function whyCard(photo, { boxes }) {
  // S2: a photo soft in a pile has the pile's sharpest; should one come without it, the card
  // says what it says of a photo alone rather than fail.
  const { sharpest } = photo;
  const inPile = photo.why === "pile" && Boolean(sharpest);
  const kind = photo.pile_kind === "burst" ? "burst" : "lookalikes";
  const name = inPile && stem(sharpest.name);
  const shot = inPile && thumbnail(sharpest, `${name}, the sharpest`);
  const words =
    inPile
      ? el(
          "div",
          { class: "why-pile" },
          shot && el("span", { class: "why-shot" }, shot), // none without a thumbnail
          el(
            "p",
            {},
            `${name}, the sharpest of its ${kind}, has far more sharp detail. ` +
              "This one is probably a miss.",
          ),
        )
      : el(
          "p",
          {},
          "Culler found little sharp detail anywhere in it. A clear sky, fog, a dark scene or " +
            "a blur you meant can look like this too.",
        );
  return el(
    "section",
    { class: "card span-5 why-soft" },
    el("h2", {}, "Why it looks soft"),
    words,
    boxes && el("p", { class: "note" }, BOXES_SAY),
  );
}

/** S7: the next soft photo's thumbnail and "DSCF3002, in 2024/Trip", or that there is none.
 * `library` is the name of its library, for a photo in its top folder. */
export function upNextCard(photo, library) {
  const title = el("h2", {}, "Up next");
  if (!photo) {
    const none = el("p", { class: "note" }, "Nothing after this one.");
    return el("section", { class: "card span-5 half up-next" }, title, none);
  }
  const name = stem(photo.name);
  return el(
    "section",
    { class: "card span-5 half up-next" },
    title,
    el(
      "div",
      { class: "next-shots next-copy" },
      el("span", { class: "next-shot" }, thumbnail(photo, name)),
    ),
    el("p", { class: "note" }, `${name}, in ${folderOf(photo, library)}`),
  );
}
