// Which screen is open: the address after the #, so that Back and reloading work.

import { SCREENS } from "./shell.js";

function openName() {
  const name = location.hash.replace("#/", "");
  return SCREENS.has(name) ? name : "home";
}

/** To the screen with this name. If it is open already, it is shown again. */
export function go(name) {
  const address = `#/${name}`;
  if (location.hash === address) window.dispatchEvent(new HashChangeEvent("hashchange"));
  else location.hash = address;
}

/**
 * Calls `handler` with the name of the open screen, now and for each new address. Any address
 * that isn't a screen is Home. Returns a function that stops that.
 */
export function onRoute(handler) {
  const show = () => handler(openName());
  window.addEventListener("hashchange", show);
  show();
  return () => window.removeEventListener("hashchange", show);
}
