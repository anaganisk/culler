// Motion in answer to an action (§10), for screens that are drawn again while it runs, such as
// Bursts and Copies: a mark animates in, the next pile or set slides in.

/**
 * `fresh()` reads the motion tokens again at the next drawing: less motion may have been asked
 * for since. `inMotion(node, look, since, token)`: motion that began at `since`
 * (performance.now(), or null) and lasts the duration token `token`, as the class `look` on
 * `node`. It goes on from where it was however often the screen is drawn meanwhile, because an
 * element put back on the page starts its animation again. With less motion asked for, the
 * token is 0 and nothing moves.
 */
export function openMotion() {
  let durations = null; // the motion tokens in ms, read once per drawing

  function inMotion(node, look, since, token) {
    const took = since === null ? Infinity : performance.now() - since;
    if (!durations) {
      const style = getComputedStyle(document.documentElement);
      const ms = (name) => Number.parseFloat(style.getPropertyValue(name));
      durations = { "--t-mark": ms("--t-mark"), "--t-next": ms("--t-next") };
    }
    const on = took < durations[token];
    node.classList.toggle(look, on);
    if (on) node.style.setProperty("--since", `${-Math.round(took)}ms`);
    else node.style.removeProperty("--since");
  }

  return { fresh: () => (durations = null), inMotion };
}
