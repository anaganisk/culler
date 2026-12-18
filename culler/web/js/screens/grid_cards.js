// What a page of photos is drawn with, on Every photo and in the Holding area: the tiles
// (sketch H) and the pager under them (C8).

import { el } from "../dom.js";
import { number } from "../text.js";
import * as cards from "./pile_cards.js";

/**
 * A tile: the picture on its mat, the name under it, in an item of the tile list. `pressed`:
 * the photo chosen. `dim`: the picture at 55%, its name as it is, and no mark (every photo in
 * the Holding area is set aside). Else the mark as in §7, a check, or 55% and struck through.
 * `extra`: what the tile's name says after the name shown (C11). `onChoose(id)` on a press.
 */
export function photoTile({ photo, pressed, dim = false, extra = [], onChoose }) {
  const tile = el(
    "button",
    { id: `tile-${photo.id}`, type: "button", onclick: () => onChoose(photo.id) },
    el("span", { class: "pile-shot-frame" }, cards.thumbnail(photo, "", { lazy: true })),
    el("span", { class: "pile-shot-bar" }),
    el("span", { class: "pile-shot-name" }, cards.stem(photo.name)),
  );
  const item = el("li", {}, tile);
  paintTile(item, { photo, pressed, dim, extra });
  return item;
}

/** The same tile, for the photo as it is now: its mark, its name, whether it is chosen. A
 * screen that keeps its tiles while a page is shown changes them in place with this. */
export function paintTile(item, { photo, pressed, dim = false, extra = [] }) {
  const tile = item.firstElementChild;
  const look = [
    "pile-shot photo-tile",
    dim && "dim",
    !dim && photo.mark === "keep" && "kept",
    !dim && photo.mark === "set_aside" && "set-aside",
  ];
  tile.className = look.filter(Boolean).join(" ");
  tile.setAttribute("aria-label", cards.buttonName([cards.stem(photo.name)], extra));
  tile.setAttribute("aria-pressed", String(pressed));
  const frame = tile.querySelector(".pile-shot-frame");
  const badge = frame.querySelector(".shot-badge");
  if (!dim && photo.mark === "keep") {
    if (!badge) frame.append(el("span", { class: "shot-badge" }, cards.check()));
  } else {
    badge?.remove();
  }
}

/** "Photos 121–240 of 52,310" */
export function pageWords({ first, last, total }) {
  return `Photos ${number(first)}–${number(last)} of ${number(total)}`;
}

/** The count of the page, Previous page and Next page. Without `onPrevious` or `onNext`, that
 * button is there but off. */
export function pager({ first, last, total, onPrevious, onNext }) {
  return el(
    "div",
    { class: "pager" },
    el("p", { class: "page-count" }, pageWords({ first, last, total })),
    el(
      "div",
      { class: "pager-moves" },
      cards.moveButton("previous-page", "Previous page", onPrevious),
      cards.moveButton("next-page", "Next page", onNext),
    ),
  );
}
