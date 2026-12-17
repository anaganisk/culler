// One press, one action, for every button in the app. A held key and the later clicks of a
// double click would otherwise press a button again, or the button of a dialog that has just
// opened under the finger.

const DOUBLE = 500; // ms, the usual time for a double click
const NEAR = 5; // px, how far a hand moves a mouse within one
const NEAR_TOUCH = 40; // px, how far apart a finger lands

let last = { at: -Infinity, x: 0, y: 0 }; // the last click of a mouse, pen or finger
let pointer = ""; // what made it: "mouse", "pen" or "touch"

const isButton = (target) => target instanceof Element && target.closest("button") !== null;

// Before anything else on the page sees them.
window.addEventListener("keydown", onKey, true);
window.addEventListener("click", onClick, true);
// Not every browser says on the click itself what made it.
window.addEventListener("pointerdown", (event) => (pointer = event.pointerType), true);

function onKey(event) {
  const presses = event.key === "Enter" || event.key === " ";
  if (event.repeat && presses && isButton(event.target)) event.preventDefault();
}

function onClick(event) {
  if (event.detail === 0) return; // from the keyboard, or from a script
  const { detail, timeStamp: at, clientX: x, clientY: y } = event;
  const reach = pointer === "touch" ? NEAR_TOUCH : NEAR;
  const near = Math.hypot(x - last.x, y - last.y) <= reach;
  // A mouse counts the clicks. A touch screen may call every tap the first.
  const again = detail > 1 || (near && at - last.at < DOUBLE);
  last = { at, x, y };
  if (!again || !isButton(event.target)) return;
  event.preventDefault();
  event.stopImmediatePropagation();
}
