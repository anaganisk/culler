// Starts the app.

import { onLost } from "./api.js";
import { el } from "./dom.js";
import { showNotice } from "./notice.js";
import "./press.js";
import { onRoute } from "./router.js";
import { renderShell, SCREENS, setActive, setScreen } from "./shell.js";

function showScreen(name) {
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
const stopRoutes = onRoute(showScreen);
onLost((error) => {
  stopRoutes();
  showNotice(error);
});
