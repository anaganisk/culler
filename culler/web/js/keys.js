// Shortcut keys. One press is one action: a held key, a key with Ctrl, Cmd or Alt, a key typed
// in a field and a key pressed while a dialog is open all do nothing.

const FIELDS = "input, textarea, select, [contenteditable]:not([contenteditable='false'])";

/**
 * Calls the function of the key that was pressed, such as `{ p: keep, x: setAside }`. Keys
 * are compared without regard to case. Returns the function that stops listening.
 */
export function onKeys(bindings) {
  const known = new Map(Object.entries(bindings).map(([key, run]) => [key.toLowerCase(), run]));
  const listener = (event) => {
    if (event.repeat || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.target instanceof Element && event.target.closest(FIELDS)) return;
    if (document.querySelector("dialog[open]")) return;
    const run = known.get(String(event.key).toLowerCase());
    if (!run) return;
    event.preventDefault();
    run();
  };
  document.addEventListener("keydown", listener);
  return () => document.removeEventListener("keydown", listener);
}
