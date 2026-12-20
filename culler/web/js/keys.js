// Shortcut keys. One press is one action: a held key (but those asked to repeat, such as the
// arrows), a key with Ctrl, Cmd or Alt, a key typed in a field and a key pressed while a dialog
// is open all do nothing.

const FIELDS = "input, textarea, select, [contenteditable]:not([contenteditable='false'])";
const LETTER_OR_DIGIT = /^[a-z0-9]$/;
const CODE = /^(?:Key([A-Z])|(?:Digit|Numpad)([0-9]))$/;

/**
 * The name of the key pressed, the same on any keyboard layout: "space", "arrowleft" (and the
 * other arrows), a letter or a digit in lower case, otherwise the key's own name in lower case.
 * A key that types something other than a–z or 0–9, such as "з" or AZERTY's "&", is named by
 * where it is on the keyboard: "p", "1"; the number pad's digits are digits too.
 */
export function keyName(event) {
  const key = String(event.key);
  if (key === " ") return "space";
  if (key.length !== 1) return key.toLowerCase();
  const typed = key.toLowerCase();
  if (LETTER_OR_DIGIT.test(typed)) return typed;
  const [, letter, digit] = CODE.exec(String(event.code)) ?? [];
  return letter?.toLowerCase() ?? digit ?? typed;
}

/** True for a key without Ctrl, Cmd or Alt. Shift is allowed: AZERTY types digits with it. */
export function isPlainPress(event) {
  return !(event.ctrlKey || event.metaKey || event.altKey);
}

/**
 * Calls the function of the key that was pressed, such as `{ p: keep, x: setAside }`, named
 * as `keyName` names them (compared without regard to case). Only the keys in `repeat` run
 * again while they are held. A binding for "space" also keeps Space from pressing the button
 * that has the focus. A binding that returns false had nothing to do: the key does what it
 * does without it, held too (such as Space scrolling). Returns the function that stops
 * listening.
 */
export function onKeys(bindings, { repeat = [] } = {}) {
  const known = new Map(Object.entries(bindings).map(([key, run]) => [key.toLowerCase(), run]));
  const repeats = new Set(repeat.map((key) => key.toLowerCase()));
  let spaceDown = false; // its keydown was ours, so its keyup is too
  // The key let through on its first press, while it is held. Left stale after its keyup, it
  // only lets a later held repeat of that key keep its browser default, as the first press did.
  let passed = null;
  const ours = (event) => {
    if (!isPlainPress(event)) return null;
    if (event.target instanceof Element && event.target.closest(FIELDS)) return null;
    if (document.querySelector("dialog[open]")) return null;
    const name = keyName(event);
    return known.has(name) ? name : null;
  };
  const onDown = (event) => {
    const name = ours(event);
    if (!name) return;
    if (event.repeat && !repeats.has(name)) {
      if (passed !== name) event.preventDefault(); // held too: a held Space presses no button
      return;
    }
    passed = null;
    if (known.get(name)() === false) {
      passed = name;
      return;
    }
    event.preventDefault();
    if (name === "space") spaceDown = true;
  };
  const onUp = (event) => {
    if (keyName(event) !== "space" || !spaceDown) return;
    spaceDown = false;
    event.preventDefault(); // a button is pressed by Space on its keyup
  };
  document.addEventListener("keydown", onDown);
  document.addEventListener("keyup", onUp);
  return () => {
    document.removeEventListener("keydown", onDown);
    document.removeEventListener("keyup", onUp);
  };
}
