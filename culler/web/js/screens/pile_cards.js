// The cards of the Bursts screen, one function each. They only draw what they are given: the
// requests are in bursts.js. Names reach the page as text only.

import { el, svg } from "../dom.js";
import { number, size } from "../text.js";
import {
  clock,
  clockSeconds,
  countWord,
  dayName,
  parseTaken,
  partOfDay,
  spanWords,
} from "../when.js";

export const REASSURE = "Nothing is deleted until you say so.";
const ROLES = [
  ["raw", "RAW"],
  ["jpeg", "JPEG"],
  ["heic", "HEIC"],
  ["image", "Image"],
]; // sidecars are counted in the size, not named

/** "DSCF2042.JPG" -> "DSCF2042": the file name without its last extension. */
export function stem(name) {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(0, dot) : name;
}

/**
 * The bold name under each thumbnail, by photo id: the digits at the end of the stem when every
 * stem in the pile has the same text before its digits ("2042"), else the stem (B10).
 */
export function shortNames(photos) {
  const stems = photos.map((photo) => stem(photo.name));
  const parts = stems.map((one) => /^(.*?)(\d+)$/.exec(one));
  const alike = parts.every((part) => part && part[1] === parts[0][1]);
  return new Map(photos.map((photo, i) => [photo.id, alike ? parts[i][2] : stems[i]]));
}

/** ["our pick", "kept"]: what a photo is, in words. */
export function states(photo, pick) {
  const state = [
    photo.id === pick && "our pick",
    photo.mark === "keep" && "kept",
    photo.mark === "set_aside" && "set aside",
  ];
  return state.filter(Boolean);
}

/**
 * B4's caption under a shot, and how the shots card draws it: `text` is the note Culler gave it
 * ("" without one), `kind` "pick" for our pick, else "note", and `mark` the user's own: "kept",
 * "set-aside" or null.
 */
export function captionOf(photo, pile) {
  const marks = { keep: "kept", set_aside: "set-aside" };
  return {
    text: photo.note ?? "",
    kind: photo.id === pile.pick_photo_id ? "pick" : "note",
    mark: marks[photo.mark] ?? null,
  };
}

/** "DSCF2042, our pick", "DSCF2043, set aside": the file and its state, for a picture. */
export function altText(photo, pick) {
  return [stem(photo.name), ...states(photo, pick)].join(", ");
}

/**
 * C11: a button's name starts with what it shows, so that a name said aloud finds it (WCAG
 * 2.5.3). The `visible` texts in order, then those of `extra` not said yet (in any case).
 */
export function buttonName(visible, extra) {
  const said = [];
  for (const text of [...visible, ...extra]) {
    if (text && !said.some((one) => one.toLowerCase() === text.toLowerCase())) said.push(text);
  }
  return said.join(", ");
}

const order = (t) =>
  ((((t.year * 12 + t.month) * 31 + t.day) * 24 + t.hour) * 60 + t.minute) * 60000 +
  t.second * 1000 +
  t.ms;

/** The first time a photo of the pile was taken, or null if none has one. */
function firstTaken(pile) {
  const known = pile.photos.map((photo) => parseTaken(photo.taken_at)).filter(Boolean);
  return known.reduce((first, t) => (first && order(first) <= order(t) ? first : t), null);
}

/** "Burst of 3" or "4 lookalikes". */
function what(pile) {
  const n = number(pile.photos.length);
  return pile.kind === "burst" ? `Burst of ${n}` : `${n} lookalikes`;
}

/** The title card's words: {title, line, day}. `day` is null without a time. */
export function pileWords(pile, thisYear) {
  const n = pile.photos.length;
  const first = firstTaken(pile);
  const span = spanWords(pile.photos.map((photo) => photo.taken_at));
  const many = countWord(n, true);
  const burst = pile.kind === "burst";
  const title = burst && first ? `${what(pile)} at ${clock(first)}` : what(pile);
  const said = burst
    ? `${many} shots${span ? ` ${span}` : ""}`
    : `${many} photos that look nearly the same${span ? `, taken ${span}` : ""}`;
  return {
    title,
    line: `${said}. Keep a favourite and set the others aside.`,
    day: first && dayName(first, thisYear),
  };
}

export function check() {
  return svg(
    "svg",
    { class: "check", viewBox: "0 0 16 16", "aria-hidden": "true" },
    svg("path", { d: "M3.5 8.5l3 3 6-7" }),
  );
}

/** A picture that can't be had leaves the mat, never a broken picture. `lazy`: it is loaded
 * only when it is about to be seen. */
export function thumbnail(photo, alt, { lazy = false } = {}) {
  if (!photo.has_thumb) return null;
  return el("img", {
    alt,
    loading: lazy ? "lazy" : null, // before `src`, or it is loaded at once
    src: `/api/photos/${photo.id}/thumb`,
    onerror: ({ target }) => target.remove(),
  });
}

/**
 * The big photo: `picture` is its img, which bursts.js keeps from one drawing to the next, and
 * `overlay` what lies on the picture, such as the sharp areas. `message` takes the place of the
 * reason when the photo can't be shown, and `more` follows it. `tools` go at the right of the
 * reason line. `name`, in bold before the reason, is the file name without its extension unless
 * given. `onOpen`: a click on the picture opens Full screen, as the button does (F12; the
 * button is the way for the keyboard).
 */
export function photoCard({
  photo,
  pick,
  picture,
  overlay,
  message,
  more,
  tools = [],
  name,
  onOpen,
}) {
  return el(
    "section",
    { class: "card span-7 rows-3 roomy pile-photo" },
    el("h2", { class: "visually-hidden" }, "The photo on show"),
    el(
      "div",
      { class: onOpen ? "photo-frame opens" : "photo-frame", onclick: onOpen ?? null },
      picture,
      overlay,
      photo.id === pick && el("span", { class: "pill pill-pick" }, "Our pick"),
      markPill(photo),
    ),
    el(
      "div",
      { class: "reason-row" },
      el(
        "p",
        { class: "reason" },
        el("b", {}, name ?? stem(photo.name)),
        " ",
        el("span", {}, [message ?? photo.line, more].filter(Boolean).join(" ")),
      ),
      ...tools,
    ),
  );
}

/** The user's own mark, top right on a big photo (sketch C): "Kept" with a check, or "Set
 * aside". Nothing without one. */
export function markPill(photo) {
  if (photo.mark === "keep") {
    return el("span", { class: "pill pill-mark kept" }, check(), "Kept");
  }
  if (photo.mark === "set_aside") {
    return el("span", { class: "pill pill-mark set-aside" }, "Set aside");
  }
  return null;
}

/**
 * "Show sharp areas" (B9): the same words on or off, and `aria-pressed`. `off` when the photo
 * has none: it does nothing then, and the reason line says so.
 */
export function sharpButton({ on, off, onToggle }) {
  const button = el(
    "button",
    {
      class: "btn btn-small sharp-toggle",
      id: "sharp-areas",
      type: "button",
      "aria-pressed": String(on),
      onclick: onToggle,
    },
    on && check(),
    "Show sharp areas",
  );
  if (off) {
    button.classList.add("off");
    button.ariaDisabled = "true";
  }
  return button;
}

/** "Full screen" (F12): a small pill in the reason row or beside a selected photo's name. */
export function fullScreenButton(onOpen) {
  return el(
    "button",
    { class: "btn btn-small", id: "full-screen", type: "button", onclick: onOpen },
    "Full screen",
  );
}

/** "Compare" (F12), after "Full screen" where there are photos to compare. */
export function compareButton(onOpen) {
  return el(
    "button",
    { class: "btn btn-small", id: "compare", type: "button", onclick: onOpen },
    "Compare",
  );
}

/** A small pill such as Back or Next pile: off (`aria-disabled`) without an `action`. */
export function moveButton(id, label, action) {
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
}

/** Sketch A. `onBack` is off without a pile to go back to, `onNext` without another pile. */
export function titleCard({ place, total, words, onBack, onNext }) {
  return el(
    "section",
    { class: "card span-5 pile-title" },
    el(
      "p",
      { class: "pile-meta" },
      el("span", {}, `Pile ${number(place)} of ${number(total)}`),
      words.day && el("span", {}, words.day),
    ),
    el("h1", {}, words.title),
    el("p", {}, words.line),
    el(
      "div",
      { class: "pile-moves" },
      moveButton("back", "Back", onBack),
      moveButton("next-pile", "Next pile", onNext),
    ),
  );
}

/** The shots, in the pile's order (sketch B): `shown` is the one on the big photo. */
export function shotsCard({ pile, shown, onChoose }) {
  const names = shortNames(pile.photos);
  const shots = pile.photos.map((photo) => {
    const caption = captionOf(photo, pile);
    const look = ["pile-shot", caption.kind === "pick" && "pick", caption.mark];
    const button = el(
      "button",
      {
        class: look.filter(Boolean).join(" "),
        id: `shot-${photo.id}`,
        type: "button",
        // One name, said once: the picture inside has none of its own (alt="").
        "aria-label": buttonName(
          [names.get(photo.id), caption.text],
          [stem(photo.name), ...states(photo, pile.pick_photo_id), starWords(photo.rating)],
        ),
        "aria-pressed": String(photo.id === shown),
        onclick: () => onChoose(photo.id),
      },
      el(
        "span",
        { class: "pile-shot-frame" },
        thumbnail(photo, ""),
        caption.mark === "kept" && el("span", { class: "shot-badge" }, check()),
      ),
      el("span", { class: "pile-shot-bar" }),
      el("span", { class: "pile-shot-name" }, names.get(photo.id)),
      el("span", { class: "pile-shot-note" }, caption.text),
    );
    return el("li", {}, button);
  });
  return el(
    "section",
    { class: "card span-5 shots-card" },
    el("h2", { class: "visually-hidden" }, `The ${countWord(pile.photos.length)} shots`),
    el("ul", { class: "pile-shots" }, ...shots),
  );
}

const DECIDE = {
  primary: "Keep our pick, set the rest aside",
  keep: "Keep this one",
  setAside: "Set this one aside",
};

/**
 * The three ways to decide. `actions` are {keepPick, keep, setAside}, the buttons' onclick,
 * `busy`, the id of the button whose action runs, and `labels`, their words: {primary, keep,
 * setAside}, those of Bursts when left out. `row`, the Stars row, goes under Keep and Set aside.
 */
export function decideCard(actions = {}) {
  const labels = { ...DECIDE, ...actions.labels };
  const button = (id, look, label, onclick) => {
    const busy = actions.busy === id ? "true" : null;
    return el("button", { class: look, id, type: "button", onclick, ariaDisabled: busy }, label);
  };
  return el(
    "section",
    { class: "card span-5 decide" },
    el("h2", { class: "visually-hidden" }, "Decide"),
    labels.primary && button("keep-pick", "btn btn-primary", labels.primary, actions.keepPick),
    el(
      "div",
      { class: "decide-pair" },
      button("keep-one", "btn", labels.keep, actions.keep),
      button("set-aside-one", "btn btn-set-aside", labels.setAside, actions.setAside),
    ),
    actions.row,
    el("p", { class: "reassure" }, REASSURE),
  );
}

/** "1 star", "4 stars"; null for none. */
export function starWords(rating) {
  if (!rating) return null;
  return rating === 1 ? "1 star" : `${number(rating)} stars`;
}

/** K19: "4 stars for DSCF2042", "1 star for DSCF2042", "No stars for DSCF2042". */
export function starsSaid(photo, stars) {
  return `${starWords(stars) ?? "No stars"} for ${stem(photo.name)}`;
}

/** K19: "Cleared the mark on DSCF2042". */
export function clearedWords(photo) {
  return `Cleared the mark on ${stem(photo.name)}`;
}

/** The keys 1 to 5, each giving `rate(n)`, for onKeys. */
export function starKeys(rate) {
  return Object.fromEntries([1, 2, 3, 4, 5].map((n) => [String(n), () => rate(n)]));
}

function starIcon() {
  return svg(
    "svg",
    { class: "star-icon", viewBox: "0 0 16 16", "aria-hidden": "true" },
    svg("path", { d: "M8 1.5l1.9 4.1 4.5.5-3.4 3 1 4.4L8 11.3l-3.9 2.2 1-4.4-3.4-3 4.5-.5z" }),
  );
}

/**
 * Sketch AC: "Stars", five star buttons and "Clear mark". `rating`: the stars the photo has;
 * `onRate(n)` a star button's press, `onClear()` Clear mark's, off (`aria-disabled`) when the
 * photo has no mark (`hasMark`). Without `stars` (Copies), Clear mark alone. `busy`: the id of
 * the button whose action runs.
 */
export function starsRow({ rating = 0, onRate, onClear, hasMark, stars = true, busy = null }) {
  const clear = el(
    "button",
    { class: "btn btn-small clear-mark", id: "clear-mark", type: "button", onclick: onClear },
    "Clear mark",
  );
  if (!hasMark || busy === "clear-mark") clear.ariaDisabled = "true";
  if (!stars) return el("div", { class: "stars-row clear-only" }, clear);
  const buttons = [1, 2, 3, 4, 5].map((n) =>
    el(
      "button",
      {
        class: n <= rating ? "star filled" : "star",
        id: `stars-${n}`,
        type: "button",
        "aria-label": starWords(n),
        "aria-pressed": String(n === rating),
        ariaDisabled: busy === `stars-${n}` ? "true" : null,
        onclick: () => onRate(n),
      },
      starIcon(),
    ),
  );
  return el(
    "div",
    { class: "stars-row" },
    el("span", { class: "stars-label", id: "stars-label" }, "Stars"),
    el("div", { class: "stars", role: "group", "aria-labelledby": "stars-label" }, ...buttons),
    clear,
  );
}

export function soFarCard({ kept, setAside, bytes }) {
  const row = (label, value) => [el("dt", {}, label), el("dd", {}, value)];
  return el(
    "section",
    { class: "card span-3" },
    el("h2", {}, "So far"),
    el(
      "dl",
      { class: "stat-list" },
      ...row("Kept", number(kept)),
      ...row("Set aside", number(setAside)),
      ...row("Space back", size(bytes)),
    ),
  );
}

/** B7, a line each. `photo` has `files` once GET /api/photos/{id} has answered. */
export function aboutCard(photo) {
  const title = el("h2", {}, "About this shot");
  return el("section", { class: "card span-3" }, title, aboutLines(photo));
}

/** B7's lines on their own: the camera, when, the size in pixels, and the files. */
export function aboutLines(photo) {
  const taken = parseTaken(photo.taken_at);
  const lines = [
    photo.camera || "Camera not known",
    taken && `Taken at ${clockSeconds(taken)}`,
    photo.width && photo.height && `${number(photo.width)} × ${number(photo.height)} pixels`,
    photo.files && filesLine(photo.files),
  ];
  const shown = lines.filter(Boolean).map((line) => el("p", {}, line));
  return el("div", { class: "about-lines" }, ...shown);
}

/** "RAW + JPEG, 48 MB" */
function filesLine(files) {
  const kinds = ROLES.filter(([role]) => files.some((file) => file.role === role));
  const bytes = size(files.reduce((sum, file) => sum + file.size, 0));
  return kinds.length ? `${kinds.map(([, label]) => label).join(" + ")}, ${bytes}` : bytes;
}

/** The next pile's pick and its next best, or that there is none. */
export function upNextCard(pile) {
  const title = el("h2", {}, "Up next");
  if (!pile) {
    const none = el("p", { class: "note" }, "Nothing after this one.");
    return el("section", { class: "card span-2 up-next" }, title, none);
  }
  const pick = pile.photos.find((photo) => photo.id === pile.pick_photo_id) ?? pile.photos[0];
  const best = pile.photos.find((photo) => photo.id !== pick.id);
  const first = firstTaken(pile);
  return el(
    "section",
    { class: "card span-2 up-next" },
    title,
    el(
      "div",
      { class: "next-shots" },
      ...[pick, best].map((photo) =>
        el("span", { class: "next-shot" }, thumbnail(photo, stem(photo.name))),
      ),
    ),
    el("p", { class: "note" }, first ? `${what(pile)}, ${partOfDay(first)}` : what(pile)),
  );
}

/** Sketch D: a card of its own, with a way on. */
export function stateCard({ title, text, action }) {
  return el(
    "section",
    { class: "card span-12 stack pile-state" },
    el("h1", {}, title),
    el("p", {}, text),
    action,
  );
}
