// Starts the app. Text reaches the page only through textContent, never as HTML.

const heading = document.createElement("h1");
heading.textContent = "Culler";
document.getElementById("app").append(heading);
