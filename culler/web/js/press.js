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
// A click is remembered once it has reached the page: one stopped on its way (as a test tool
// does when what is under the pointer changed, before it clicks again) is no half of a double.
window.addEventListener("click", remember);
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
  if (!again || !isButton(event.target)) return;
  remember(event); // stopped here, it still counts as a click of the double
  event.preventDefault();
  event.stopImmediatePropagation();
}

function remember(event) {
  if (event.detail === 0) return;
  last = { at: event.timeStamp, x: event.clientX, y: event.clientY };
}
