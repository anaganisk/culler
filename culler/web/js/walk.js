// Walking through the piles, copy sets or soft photos of every sorted library as one list (B3,
// C4): the libraries in the order they were added, each one's list in id order. Finds the one
// to show and the one after it, steps on and wraps round, and remembers where Back goes. The
// screens draw; this only finds.

import { get, LIMIT } from "./api.js";

/** Each list's address, and how many a library has of it. Its key in a page is its name. */
const ADDRESSES = { piles: "piles", sets: "copies", soft: "soft" };
const TOTALS = { piles: "piles", sets: "copy_sets", soft: "soft" };

/**
 * `list` is "piles", "sets" or "soft", the key of the page. `ask(library, after, leftOnly)`
 * asks for a page of two from `after` (from the start when it is 0); without one, the list's
 * own address is asked. `libraries()` gives the sorted libraries as they are now.
 * `total` is the field of a library that counts its whole list.
 */
export function openWalk({ list, ask, libraries, total = TOTALS[list] }) {
  ask ??= (library, after, leftOnly) => {
    const query = `left_only=${leftOnly}${after > 0 ? `&after=${after}` : ""}&limit=2`;
    return get(`/api/libraries/${library.id}/${ADDRESSES[list]}?${query}`, LIMIT);
  };
  let reviewing = false; // every one, decided or not, since "Go through them again"
  let at = null; // what was shown last: {place, item, next}, as find() gave it
  const history = []; // {library, after, id} of the ones shown before, for Back

  const sum = (of) => of.reduce((all, library) => all + library[total], 0);

  /** Where to look, in turn, from `after` in the library at `index` of `of`: on to its end,
   * then the libraries after it, then round again from the first. */
  function stepsFrom(of, index, after) {
    const steps = [[index, after]];
    for (let k = 1; k < of.length; k += 1) steps.push([(index + k) % of.length, 0]);
    if (after > 0) steps.push([index, 0]);
    return steps;
  }

  /** The first step with one other than `skip`: {index, after, page}. */
  async function first(of, steps, leftOnly, skip = null) {
    for (const [index, after] of steps) {
      const page = await ask(of[index], after, leftOnly);
      if (page[list].some((one) => one.id !== skip)) return { index, after, page };
    }
    return null;
  }

  /**
   * The one at `target` ({library, after, id}), or the first one after it, and the one after
   * that: {place: {library, after}, item: {one, place, total}, next: {one, library, after}}.
   * `exact`: the very one, decided or not (Back); if it is gone, the one that took its place.
   * Null if there is none.
   */
  async function find(target, exact) {
    const of = libraries(); // as they are now, whatever comes meanwhile
    if (!of.length) return null;
    let index = target ? of.findIndex((library) => library.id === target.library) : -1;
    let after = target?.after ?? 0;
    if (index < 0) [index, after] = [0, 0];
    let hit = null;
    if (exact) {
      const page = await ask(of[index], after, false);
      if (page[list][0]?.id === target.id) hit = { index, after, page };
    }
    hit ??= await first(of, stepsFrom(of, index, after), !reviewing);
    if (!hit) return null;
    const [current, second] = hit.page[list];
    let later = null;
    if (second && (reviewing || second.left)) {
      later = { index: hit.index, after: current.id, one: second };
    } else {
      const steps = stepsFrom(of, hit.index, current.id);
      if (!second) steps.shift(); // nothing after it in its library
      const found = await first(of, steps, !reviewing, current.id);
      const one = found?.page[list].find((other) => other.id !== current.id);
      later = found && { index: found.index, after: found.after, one };
    }
    const before = sum(of.slice(0, hit.index));
    const others = sum(of) - of[hit.index][total];
    return {
      place: { library: of[hit.index].id, after: hit.after },
      item: { one: current, place: before + current.place, total: others + hit.page.total },
      next: later && { one: later.one, after: later.after, library: of[later.index].id },
    };
  }

  /** `found` is on screen now. `from`, the one before it, is where Back goes, once it is left. */
  function show(found, from = null) {
    at = found;
    if (from && from.id !== found.item.one.id) history.push(from);
  }

  /** Leaving the one on show: `from` for show(), and `to`, the next one's place. Both are null
   * with nothing shown yet, `to` alone without a next one. */
  function next() {
    if (!at) return { from: null, to: null };
    const { place, item, next: later } = at;
    return {
      from: { library: place.library, after: item.one.id - 1, id: item.one.id },
      to: later && { library: later.library, after: later.after },
    };
  }

  /** Where Back goes, or null. It is taken off the list. */
  function back() {
    return history.pop() ?? null;
  }

  /** Every one, decided or not (on), or only those with something left (off). Back starts
   * again. */
  function review(on) {
    reviewing = on;
    history.length = 0;
  }

  return { find, show, next, back, review, history };
}
