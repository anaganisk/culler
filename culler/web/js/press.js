// One press, one action, for every button in the app. A held key and the later clicks of a
// double click would otherwise press a button again, or the button of a dialog that has just
// opened under the finger.

const DOUBLE = 500; // ms, the usual time for a double click
const NEAR = 5; // px, how far a hand moves within one

let last = { at: -Infinity, x: 0, y: 0 }; // the last click of a mouse, pen or finger

const isButton = (target) => target instanceof Element && target.closest("button") !== null;

// Before anything else on the page sees them.
window.addEventListener("keydown", onKey, true);
window.addEventListener("click", onClick, true);

function onKey(event) {
  const presses = event.key === "Enter" || event.key === " ";
  if (event.repeat && presses && isButton(event.target)) event.preventDefault();
}

function onClick(event) {
  if (event.detail === 0) return; // from the keyboard, or from a script
  const { detail, timeStamp: at, clientX: x, clientY: y } = event;
  const near = Math.hypot(x - last.x, y - last.y) <= NEAR;
  // A mouse counts the clicks. A touch screen may call every tap the first.
  const again = detail > 1 || (near && at - last.at < DOUBLE);
  last = { at, x, y };
  if (!again || !isButton(event.target)) return;
  event.preventDefault();
  event.stopImmediatePropagation();
}
