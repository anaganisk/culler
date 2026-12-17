// Starts the app.

import { el } from "./dom.js";
import { renderShell, SCREENS, setActive, setScreen } from "./shell.js";

function showScreen() {
  const asked = location.hash.replace("#/", "");
  const name = SCREENS.has(asked) ? asked : "home";
  setActive(name);
  setScreen(
    el(
      "section",
      { class: "card span-12" },
      el("h1", {}, SCREENS.get(name)),
      el("p", {}, "Coming soon"),
    ),
  );
}

renderShell(document.getElementById("app"));
window.addEventListener("hashchange", showScreen);
showScreen();
