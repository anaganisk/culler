// The viewer (F6 to F16, sketches Z, AA and AB): one to four photos filling the window on the
// mat, at Fit or at 100%, and a slim strip that says what they are. It asks for nothing but
// pictures; with one photo, the screen's own keys decide (K13), through the screen's functions.
// The screen behind may draw itself again meanwhile; the viewer keeps its own copy of the
// photos until a key is pressed in it, or it is opened again.

import { UNEXPECTED } from "./api.js";
import { el, focusAgain } from "./dom.js";
import { isPlainPress, keyName } from "./keys.js";
import { announce, liveRegion } from "./live.js";
import { askForPicture } from "./previews.js";
import { check, markPill, shortNames, starWords, stem, thumbnail } from "./screens/pile_cards.js";
import { count, number } from "./text.js";
import { toast } from "./ui.js";
import { fitBox, fullBox, panBy, pointAt } from "./zoom.js";

const FULL_LIMIT = 120_000; // ms to wait for why a full-size picture failed: a demosaic is slow
const CLICK = 5; // px: a pointer that moved less between down and up clicked
const STEP = 0.1; // of the panel, an arrow key at 100%
const BIG_STEP = 0.5; // with Shift
const LINE_PX = 16; // px, a line of a wheel that counts in lines
const ARROWS = {
  ArrowLeft: [-1, 0],
  ArrowRight: [1, 0],
  ArrowUp: [0, -1],
  ArrowDown: [0, 1],
};

const NO_PICTURE = "Culler has no picture of this photo.";
const LOADING = "Loading full size…";
const UNAVAILABLE = "Full size isn't available.";
const LONG_HELP =
  "Esc or Space closes. Drag, scroll or use the arrow keys to look around at 100%.";
const SHORT_HELP = "Esc or Space closes.";
const DECIDE = "Close to decide."; // Compare: the keys decide only in Full screen (K13)
const MOST = 4; // photos compared at a time (sketch AA)
const REST = 200; // ms without an arrow before a photo moved to asks for its preview (K7)
const DECIDING = new Set(["p", "x", "u", "1", "2", "3", "4", "5"]); // K13, beside the arrows

const url = (id, kind) => `/api/photos/${id}/${kind}`;
const RANKS = ["full", "preview", "thumb"]; // the best picture a panel has, first

let opened = null; // the viewer that is open: one at a time

/**
 * Opens the viewer (F6). `photos` are the candidates, `chosen` the ids shown (1 to 4, in
 * `photos` order); with more photos than that, the strip has sketch AA's chooser, to show up to
 * 4 of them. `title` is what the screen calls them: text, or {place, text} such as
 * {place: "12 of 1,240", text: "Three copies of DSCF2042"}. `captions(photo)` is
 * {text, kind: "pick" | "note", mark: "kept" | "set-aside" | null}, as `captionOf` has it, and
 * `alt(photo)` the screen's alt text. Escape, Close or a new address close it, and the focus
 * goes back to where it was, or to the element drawn in its place (`focusAgain`). `onClose()`
 * is called then. Space closes it too, and so does C with two photos or more.
 *
 * K13: `keys` maps key names (as keys.js names them: "p", "x", "u", "1" to "5", "arrowleft",
 * "arrowright") to the screen's functions, the ones its buttons call; `current()` returns
 * {photos, chosen, title, captions, alt} for the screen's photo on show now, as above, or null.
 * With one photo shown, and it the screen's photo on show, a key in `keys` runs; once it has
 * settled the viewer shows `current()` in its place, the view as it was, or closes for null.
 * The arrows do so at Fit only: at 100% they look around. Returns {close}.
 */
export function openViewer({
  photos,
  chosen,
  title,
  captions,
  alt,
  onClose = () => {},
  keys = null,
  current = null,
}) {
  opened?.close();
  let own = structuredClone(photos); // the screen behind may change its own
  let ids = own.filter((photo) => chosen.includes(photo.id)).slice(0, MOST).map(({ id }) => id);
  let names = shortNames(own);
  let captionsOf = captions;
  let altOf = alt;
  const opener = document.activeElement;
  let view = { zoom: "fit", x: 0.5, y: 0.5 };
  let drag = null; // {id, panel, startX, startY, x, y}: a pointer held down on a panel
  let pressed = null; // the panel a pointer went down and up on without moving: a click
  let closed = false;
  const made = new Map(); // the panels by photo id: one each for the whole opening (F10)
  let panels = []; // those shown, in `photos` order

  const zoomButton = el("button", {
    class: "btn btn-small zoom-toggle",
    type: "button",
    "aria-pressed": "false",
    onclick: () => setZoom(view.zoom === "fit" ? "full" : "fit"),
  });
  const titleBox = el("div", { class: "viewer-title" });
  paintTitle(title);
  const lines = el("div", { class: "viewer-photos" });
  let chooser = own.length > ids.length ? makeChooser() : null;
  const decide = el("span", { class: "viewer-decide" }, DECIDE);
  const help = el(
    "p",
    { class: "hints viewer-help" },
    el("span", { class: "hints-long" }, LONG_HELP),
    el("span", { class: "hints-short" }, SHORT_HELP),
    decide,
  );
  const strip = el(
    "div",
    { class: "viewer-strip" },
    el(
      "div",
      { class: "viewer-head" },
      el("button", { class: "btn btn-small", type: "button", onclick: close }, "Close"),
      titleBox,
      zoomButton,
    ),
    lines,
    chooser?.box,
    help,
  );
  const area = el("div", { class: "viewer-panels" });
  const dialog = el("dialog", { class: "viewer" }, area, strip, liveRegion());

  dialog.addEventListener("close", afterClosing); // Escape, as well as Close
  dialog.addEventListener("keydown", onKey);
  window.addEventListener("hashchange", close);
  const resized = new ResizeObserver(() => layout());
  resized.observe(area);
  let ratio = null; // the window moved to a screen with another pixel ratio, its size the same
  watchRatio();

  const handle = { close };
  opened = handle;
  paintZoom();
  document.body.append(dialog);
  dialog.showModal();
  zoomButton.focus();
  showPanels();
  return handle;

  // --- Which photos are shown: sketch AA's chooser ----------------------------------------

  /** The panels of `ids`, in `photos` order, their lines in the strip, and the dialog's name.
   * `later`: a panel's preview is asked for once no arrow has come for REST ms (K7). */
  function showPanels({ later = false } = {}) {
    panels = own.filter((photo) => ids.includes(photo.id)).map(panelOf);
    area.className = `viewer-panels panels-${panels.length}`;
    area.replaceChildren(...panels.map((panel) => panel.frame));
    lines.replaceChildren(...panels.map((panel) => panel.line));
    const n = panels.length;
    dialog.setAttribute("aria-label", n > 1 ? `Compare ${number(n)} photos` : "Full screen");
    decide.hidden = n < 2;
    for (const panel of panels) askForPreview(panel, later);
    if (view.zoom === "full") panels.forEach(loadFull);
    paintChooser();
    layout();
  }

  /** A photo's panel, made the first time it is shown and kept while the viewer is open (and
   * the photo one of those it has, K13). */
  function panelOf(photo) {
    let panel = made.get(photo.id);
    if (!panel) {
      panel = makePanel(photo);
      made.set(photo.id, panel);
      listenOn(panel);
      paintPicture(panel);
    }
    return panel;
  }

  function paintTitle(words) {
    const { place, text } = typeof words === "string" ? { text: words } : words;
    titleBox.replaceChildren(
      ...[place && el("p", { class: "viewer-place" }, place), el("h2", {}, text)].filter(Boolean),
    );
  }

  /** "Photos to compare": a toggle for each photo, with its thumbnail (sketch AA). */
  function makeChooser() {
    const choices = own.map((photo) => {
      const button = el(
        "button",
        { class: "viewer-choice", type: "button", onclick: () => toggle(photo.id) },
        el("span", { class: "viewer-choice-frame" }, thumbnail(photo, "")),
        el("span", { class: "viewer-choice-bar" }), // shown: a bar, as the shot on show
      );
      return { id: photo.id, button };
    });
    const box = el(
      "div",
      { class: "viewer-chooser" },
      el("h3", {}, "Photos to compare"),
      el("ul", { class: "viewer-choices" }, ...choices.map(({ button }) => el("li", {}, button))),
      el("p", { class: "viewer-chooser-note" }, "Up to 4 at a time."),
    );
    return { box, choices };
  }

  /** A shown photo can't be taken out when it is the last; none can come in with 4 shown. */
  function fixed(id) {
    return ids.includes(id) ? ids.length === 1 : ids.length >= MOST;
  }

  function paintChooser() {
    for (const { id, button } of chooser?.choices ?? []) {
      const photo = own.find((one) => one.id === id);
      const on = ids.includes(id);
      button.setAttribute("aria-pressed", String(on));
      button.setAttribute("aria-label", on ? `${altOf(photo)}, shown` : altOf(photo));
      if (fixed(id)) button.setAttribute("aria-disabled", "true");
      else button.removeAttribute("aria-disabled");
    }
  }

  function toggle(id) {
    if (closed || fixed(id)) return;
    ids = ids.includes(id) ? ids.filter((one) => one !== id) : [...ids, id];
    showPanels();
    announce(`Comparing ${count(ids.length, "photo")}`);
  }

  // --- A panel: its photo, its picture, and its line in the strip --------------------------

  function makePanel(photo) {
    const img = el("img", { draggable: false });
    img.hidden = true;
    const panel = {
      photo,
      img,
      frame: el("div", { class: "viewer-panel" }),
      name: el("span", { class: "viewer-name", "aria-hidden": "true" }),
      line: el("p", { class: "viewer-line" }),
      note: el("span", { class: "viewer-note" }),
      have: { thumb: Boolean(photo.has_thumb), preview: false, full: false },
      showing: null, // "thumb", "preview" or "full": what the img has
      natural: null, // {w, h} of the full-size picture, once the img has it
      preview: "asking", // "asking", "shown" or "failed"
      previewAsked: false,
      previewTimer: 0, // a preview waits for an arrow's rest (K7)
      full: "none", // "none", "asking", "shown" or "failed"
      words: null, // why the full size can't be had
      box: null, // where the photo is drawn in the panel
      cancels: [],
    };
    panel.cancels.push(() => clearTimeout(panel.previewTimer));
    paintWords(panel);
    img.addEventListener("load", () => {
      if (panel.showing !== "full") return;
      panel.natural = { w: img.naturalWidth, h: img.naturalHeight };
      layout();
    });
    // A picture the browser can't show, such as a full one cut short: the next best.
    img.addEventListener("error", () => {
      if (closed || !panel.showing) return;
      panel.have[panel.showing] = false;
      if (panel.showing === "full") fullFailed(panel, UNEXPECTED);
      paintPicture(panel);
    });
    return panel;
  }

  /** The panel's photo in words: its pills, its name, its line in the strip and its alt text,
   * as the screen says them now. Drawn again when a key changed the photo (K13). */
  function paintWords(panel) {
    const { photo, img, frame, name, line, note } = panel;
    const caption = captionsOf(photo);
    img.alt = altOf(photo);
    name.replaceChildren(el("b", {}, names.get(photo.id)));
    frame.replaceChildren(
      ...[
        img,
        caption.kind === "pick" && el("span", { class: "pill pill-pick" }, "Our pick"),
        markPill(photo),
        name,
      ].filter(Boolean),
    );
    const sized = photo.width > 0 && photo.height > 0;
    const stars = starWords(photo.rating);
    line.replaceChildren(
      ...[
        el("b", {}, stem(photo.name)),
        caption.text &&
          el(
            "span",
            { class: `viewer-caption${caption.kind === "pick" ? " pick" : ""}` },
            caption.text,
          ),
        stars && el("span", { class: "viewer-stars" }, stars),
        caption.mark === "kept" && el("span", { class: "viewer-mark kept" }, check(), "Kept"),
        caption.mark === "set-aside" && el("span", { class: "viewer-mark set-aside" }, "Set aside"),
        sized &&
          el(
            "span",
            { class: "viewer-size" },
            `${number(photo.width)} × ${number(photo.height)} pixels`,
          ),
        note,
      ].filter(Boolean),
    );
  }

  /** At Fit: the thumbnail at once, then the preview, with B6's retries (F10); once per photo
   * per opening. `later`: once no arrow has come for REST ms, if it is still shown then. */
  function askForPreview(panel, later) {
    if (panel.previewAsked) return;
    clearTimeout(panel.previewTimer);
    if (later) {
      panel.previewTimer = setTimeout(() => {
        if (!closed && panels.includes(panel)) askForPreview(panel, false);
      }, REST);
      return;
    }
    panel.previewAsked = true;
    const cancel = askForPicture(url(panel.photo.id, "preview"), {
      onShown() {
        panel.preview = "shown";
        panel.have.preview = true;
        paintPicture(panel);
      },
      onFailed() {
        panel.preview = "failed";
        paintNote(panel);
      },
    });
    panel.cancels.push(cancel);
  }

  /** The full-size picture, once per photo per opening, when the view first goes to 100%. */
  function loadFull(panel) {
    if (panel.full !== "none") return;
    panel.full = "asking";
    paintNote(panel);
    const cancel = askForPicture(url(panel.photo.id, "full"), {
      limit: FULL_LIMIT,
      onShown() {
        panel.full = "shown";
        panel.have.full = true;
        paintPicture(panel);
      },
      onFailed(status, code, message) {
        fullFailed(panel, message ?? UNEXPECTED);
      },
    });
    panel.cancels.push(cancel);
  }

  function fullFailed(panel, words) {
    panel.full = "failed";
    panel.words = words;
    panel.natural = null;
    paintNote(panel);
  }

  /** The best picture the panel has; none leaves the mat. */
  function paintPicture(panel) {
    const best = RANKS.find((kind) => panel.have[kind]) ?? null;
    if (best !== panel.showing) {
      panel.showing = best;
      if (best !== "full") panel.natural = null;
      if (best) panel.img.src = url(panel.photo.id, best);
      else panel.img.removeAttribute("src");
    }
    panel.img.hidden = best === null;
    paintNote(panel);
    layout();
  }

  /** Sketch AB's words, after the photo's line. */
  function paintNote(panel) {
    let words = "";
    const nothing = panel.showing === null && panel.preview !== "asking"; // failed, or lost
    if (panel.full === "asking") words = LOADING;
    else if (nothing) words = NO_PICTURE;
    else if (panel.full === "failed") words = `${UNAVAILABLE} ${panel.words}`;
    panel.note.textContent = words;
    panel.note.hidden = !words;
  }

  // --- Fit and 100% ---------------------------------------------------------------------

  /** F9: the full-size picture's own size once the img has it, else the photo's. A photo
   * without a size has no 100%. */
  function sizeOf(panel) {
    if (panel.natural) return panel.natural;
    const { width, height } = panel.photo;
    return width > 0 && height > 0 ? { w: width, h: height } : null;
  }

  function roomOf(panel) {
    return { w: panel.frame.clientWidth, h: panel.frame.clientHeight };
  }

  /**
   * The view kept where every panel can still follow it: past the point where the photo's
   * edge meets the panel's, a move would change nothing, and the way back would answer late.
   * Over several panels, as far as the one that reaches furthest. Only a move keeps it so: a
   * resize keeps the view as it is (F8), and drawing clamps the photo on its own (zoom.js).
   */
  function reachable({ zoom, x, y }) {
    const dpr = window.devicePixelRatio || 1;
    const bounds = (pick) => {
      let low = Infinity;
      let high = -Infinity;
      for (const panel of panels) {
        const size = sizeOf(panel);
        if (!size) continue;
        const [length, room] = pick(size, roomOf(panel));
        if (length / dpr <= room) continue;
        const half = room / 2 / (length / dpr);
        low = Math.min(low, half);
        high = Math.max(high, 1 - half);
      }
      return [low, high];
    };
    const keep = (value, [low, high]) =>
      low > high ? value : Math.min(high, Math.max(low, value));
    return {
      zoom,
      x: keep(x, bounds((size, room) => [size.w, room.w])),
      y: keep(y, bounds((size, room) => [size.h, room.h])),
    };
  }

  /** Draws every panel's photo at the view (F8): sizes and places from script, no CSS. */
  function layout() {
    if (closed) return;
    const dpr = window.devicePixelRatio || 1;
    for (const panel of panels) {
      const size = sizeOf(panel);
      const room = roomOf(panel);
      const { style } = panel.img;
      if (!size || !room.w || !room.h) {
        panel.box = null;
        panel.img.classList.add("unsized"); // contained by CSS, as the screens draw it
        for (const name of ["width", "height", "transform"]) style.removeProperty(name);
        continue;
      }
      const box = view.zoom === "full" ? fullBox(size, room, view, dpr) : fitBox(size, room);
      panel.box = box;
      panel.img.classList.remove("unsized");
      style.setProperty("width", `${box.width}px`);
      style.setProperty("height", `${box.height}px`);
      style.setProperty("transform", `translate(${box.left}px, ${box.top}px)`);
    }
    area.classList.toggle("at-full", view.zoom === "full");
  }

  /** Fit or 100%. From Fit, `at` is the fraction to put in the middle (the middle without). */
  function setZoom(zoom, at = { x: 0.5, y: 0.5 }) {
    if (zoom === view.zoom) return;
    view = { zoom, x: at.x, y: at.y };
    if (zoom === "full") panels.forEach(loadFull);
    paintZoom();
    layout();
    announce(zoom === "full" ? "100%" : "Fit");
  }

  /** "100%" is a toggle as Show sharp areas (B9): the same words, a check when on. */
  function paintZoom() {
    const on = view.zoom === "full";
    zoomButton.setAttribute("aria-pressed", String(on));
    zoomButton.replaceChildren(...[on && check(), "100%"].filter(Boolean));
  }

  /** At 100% the view follows `dx`, `dy` CSS px of `panel`'s photo (F8). */
  function pan(panel, dx, dy) {
    const size = sizeOf(panel) ?? panels.map(sizeOf).find(Boolean);
    if (view.zoom !== "full" || !size) return;
    view = reachable(panBy(reachable(view), dx, dy, size, window.devicePixelRatio || 1));
    layout();
  }

  // --- Pointer, wheel and keys ------------------------------------------------------------

  function listenOn(panel) {
    const { frame } = panel;
    frame.addEventListener("pointerdown", (event) => {
      if (event.button !== 0 || drag) return;
      event.preventDefault(); // no dragging of the picture itself, and the focus stays
      frame.setPointerCapture(event.pointerId);
      const { clientX: x, clientY: y } = event;
      drag = { id: event.pointerId, panel, startX: x, startY: y, x, y };
    });
    frame.addEventListener("pointermove", (event) => {
      if (drag?.id !== event.pointerId) return;
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      drag.x = event.clientX;
      drag.y = event.clientY;
      pan(panel, dx, dy);
    });
    frame.addEventListener("pointerup", (event) => {
      if (drag?.id !== event.pointerId) return;
      const moved = Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY);
      drag = null;
      pressed = moved < CLICK ? panel : null;
    });
    // One press, one action: the later clicks of a double click do nothing, such as the one
    // that lands here after the first opened the viewer from a screen's big picture.
    frame.addEventListener("click", (event) => {
      const mine = pressed === panel;
      pressed = null;
      if (mine && event.detail <= 1) clicked(panel, event);
    });
    frame.addEventListener("pointercancel", () => (drag = null));
    frame.addEventListener(
      "wheel",
      (event) => {
        if (view.zoom !== "full") return;
        event.preventDefault();
        const room = roomOf(panel); // a wheel that counts in pages: a page of each side
        const [sx, sy] = [[1, 1], [LINE_PX, LINE_PX], [room.w, room.h]][event.deltaMode] ?? [1, 1];
        pan(panel, -event.deltaX * sx, -event.deltaY * sy);
      },
      { passive: false },
    );
  }

  /** F7: at Fit to 100% on the point clicked; at 100% back to Fit. */
  function clicked(panel, event) {
    if (view.zoom === "full") {
      setZoom("fit");
      return;
    }
    const { box } = panel;
    if (!box) {
      setZoom("full");
      return;
    }
    const at = panel.frame.getBoundingClientRect();
    const drawn = { ...box, left: at.left + box.left, top: at.top + box.top };
    setZoom("full", pointAt(drawn, event.clientX, event.clientY));
  }

  /**
   * K13. Space closes, and so does C with two photos or more; held, they close once. At 100%
   * the arrows look around, a tenth of the panel a step, half with Shift; a held one keeps
   * moving. Otherwise, with one photo, the screen's keys: P, X, U and 1 to 5 once per press,
   * the left and right arrows at Fit also while held. A and S do nothing here.
   */
  function onKey(event) {
    if (!isPlainPress(event)) return;
    const name = keyName(event);
    const arrow = ARROWS[event.key];
    if (name === "space" || (name === "c" && panels.length > 1)) {
      event.preventDefault(); // nothing focused is pressed by it
      event.stopPropagation(); // and the screen, its viewer closed, doesn't open it again
      if (!event.repeat) close();
      return;
    }
    if (arrow && view.zoom === "full") {
      event.preventDefault();
      const panel = panels[0];
      const room = roomOf(panel);
      const step = event.shiftKey ? BIG_STEP : STEP;
      pan(panel, -arrow[0] * step * room.w, -arrow[1] * step * room.h);
      return;
    }
    const run = keys?.[name];
    if (!run || !(arrow || DECIDING.has(name))) return;
    event.preventDefault();
    if (panels.length !== 1 || (event.repeat && !arrow)) return;
    // A screen's function says its own refusals; anything else it throws is said here.
    press(run, Boolean(arrow)).catch(() => toast(UNEXPECTED));
  }

  /**
   * Runs a screen's key for the photo shown, only while it is the screen's photo on show (a
   * screen drawn again behind may have moved on: then the key does nothing, F6). Then shows
   * what the screen shows (K13).
   */
  async function press(run, byArrow) {
    const now = current?.();
    if (!now || !now.chosen.includes(panels[0].photo.id)) return;
    try {
      await run();
    } finally {
      follow(byArrow);
    }
  }

  /**
   * K13: the screen's photo on show now, in place of the one shown, at the same Fit or 100%
   * and place; none closes the viewer, the focus going back as on Escape. A new photo is said
   * by its alt text, except after an arrow: the screen says the move itself (K16); a mark or stars
   * on the same photo are said by their toast.
   */
  function follow(byArrow) {
    if (closed) return;
    const now = current();
    if (!now) {
      close();
      return;
    }
    const before = panels.length === 1 ? panels[0].photo.id : null;
    const focused = document.activeElement;
    const set = (list) => JSON.stringify(list.map(({ id }) => id).sort((a, b) => a - b));
    const same = set(now.photos) === set(own);
    own = structuredClone(now.photos);
    names = shortNames(own);
    captionsOf = now.captions ?? captionsOf;
    altOf = now.alt ?? altOf;
    for (const [id, panel] of made) {
      const photo = own.find((one) => one.id === id);
      if (photo) {
        panel.photo = photo;
        paintWords(panel);
      } else {
        panel.cancels.forEach((cancel) => cancel());
        made.delete(id);
      }
    }
    ids = own.filter((photo) => now.chosen.includes(photo.id)).slice(0, MOST).map(({ id }) => id);
    paintTitle(now.title);
    if (!same) {
      chooser?.box.remove();
      chooser = own.length > ids.length ? makeChooser() : null;
      if (chooser) help.before(chooser.box);
    }
    showPanels({ later: byArrow });
    if (!dialog.contains(focused)) zoomButton.focus(); // its control was drawn again
    const after = panels.length === 1 ? panels[0].photo : null;
    if (!byArrow && after && after.id !== before) announce(altOf(after));
  }

  /** Draws again when `devicePixelRatio` changes; a query matches one ratio only, so it is
   * asked again for the new one each time. */
  function watchRatio() {
    ratio?.query.removeEventListener("change", ratio.onChange);
    ratio = null;
    if (closed) return;
    const query = window.matchMedia(`(resolution: ${window.devicePixelRatio || 1}dppx)`);
    const onChange = () => {
      watchRatio();
      layout();
    };
    query.addEventListener("change", onChange);
    ratio = { query, onChange };
  }

  // --- Closing ----------------------------------------------------------------------------

  function close() {
    if (closed) return;
    if (dialog.open) dialog.close(); // its "close" event does the rest
    else afterClosing();
  }

  function afterClosing() {
    if (closed) return;
    closed = true;
    if (opened === handle) opened = null;
    window.removeEventListener("hashchange", close);
    resized.disconnect();
    watchRatio(); // closed: only takes the listener off
    for (const panel of made.values()) panel.cancels.forEach((cancel) => cancel());
    dialog.remove();
    if (opener instanceof HTMLElement && !opener.isConnected) focusAgain(opener);
    onClose();
  }
}
