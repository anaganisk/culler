// Motion in answer to an action (§10), for screens that are drawn again while it runs, such as
// Bursts and Copies: a mark animates in, the next pile or set slides in.

/**
 * `fresh()` reads the motion tokens again at the next drawing: less motion may have been asked
 * for since. `inMotion(node, look, since, token)`: motion that began at `since`
 * (performance.now(), or null) and lasts the duration token `token`, as the class `look` on
 * `node`. It goes on from where it was however often the screen is drawn meanwhile: an element
 * put back on the page starts its animation again, so it is told how long ago it began, and one
 * left in place (setScreen) is left alone, as its animation runs on. With less motion asked
 * for, the token is 0 and nothing moves.
 */
export function openMotion() {
  let durations = null; // the motion tokens in ms, read once per drawing
  const begun = new WeakMap(); // node -> the `since` of the motion it shows

  function inMotion(node, look, since, token) {
    const took = since === null ? Infinity : performance.now() - since;
    if (!durations) {
      const style = getComputedStyle(document.documentElement);
      const ms = (name) => Number.parseFloat(style.getPropertyValue(name));
      durations = { "--t-mark": ms("--t-mark"), "--t-next": ms("--t-next") };
    }
    const on = took < durations[token];
    const running = node.isConnected && node.classList.contains(look);
    if (on && running && begun.get(node) === since) return; // in place: it runs on by itself
    if (on && running) {
      node.classList.remove(look); // another motion on the same node: from its beginning
      void node.offsetWidth;
    }
    node.classList.toggle(look, on);
    if (on) {
      node.style.setProperty("--since", `${-Math.round(took)}ms`);
      begun.set(node, since);
    } else {
      node.style.removeProperty("--since");
      begun.delete(node);
    }
  }

  return { fresh: () => (durations = null), inMotion };
}
