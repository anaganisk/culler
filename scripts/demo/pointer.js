// The recorder's pointer (scripts/demo/clips.py, Ruling D17): Playwright's videos don't show
// the mouse, so this draws an arrow where the mouse is, for the recording only. The app is
// unchanged: the arrow is styled through `element.style` alone (the app's CSP allows that, and
// no style element or attribute is added), and its colours are the app's tokens.
//
// The arrow sits in the top layer as a manual popover, so it stays above an open dialog
// (Compare, the Move dialog); each time a dialog opens it is raised again.
(() => {
  const SIZE = 36; // px
  const ARROW =
    "polygon(0% 0%, 0% 76%, 20% 60%, 34% 94%, 48% 88%, 35% 55%, 60% 55%)";

  function layer(inset, colour) {
    const part = document.createElement("div");
    Object.assign(part.style, {
      position: "absolute",
      left: `${inset}px`,
      top: `${inset * 1.6}px`,
      width: `${SIZE - inset * 2.6}px`,
      height: `${SIZE - inset * 2.6}px`,
      background: colour,
      clipPath: ARROW,
    });
    return part;
  }

  const arrow = document.createElement("div");
  arrow.setAttribute("popover", "manual");
  arrow.setAttribute("aria-hidden", "true");
  Object.assign(arrow.style, {
    position: "fixed",
    inset: "auto",
    left: "0",
    top: "0",
    width: `${SIZE}px`,
    height: `${SIZE}px`,
    margin: "0",
    padding: "0",
    border: "0",
    background: "transparent",
    overflow: "visible",
    pointerEvents: "none",
    transform: "translate(-100px, -100px)",
  });
  arrow.append(layer(0, "var(--card)"), layer(2.5, "var(--ink)"));

  function raise() {
    if (!arrow.isConnected) return;
    if (arrow.matches(":popover-open")) arrow.hidePopover();
    arrow.showPopover();
  }

  function place(event) {
    arrow.style.transform = `translate(${event.clientX}px, ${event.clientY}px)`;
    if (!arrow.matches(":popover-open")) raise();
  }

  function start() {
    document.body.append(arrow);
    raise();
    new MutationObserver(raise).observe(document.body, {
      subtree: true,
      attributes: true,
      attributeFilter: ["open"],
    });
    window.addEventListener("mousemove", place, { capture: true, passive: true });
  }

  if (document.body) start();
  else document.addEventListener("DOMContentLoaded", start, { once: true });
})();
