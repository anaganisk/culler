// The sharp areas of the photo on show (B9) and its details, as GET /api/photos/{id} has them:
// shared by the screens that show one big photo at a time, such as Bursts and Soft.

import { ApiError, get, LIMIT } from "./api.js";
import { fitFrame, hasSharpAreas, sharpAreas } from "./sharp.js";

/**
 * `isShown(id)`: that photo is on show now. `redraw()`: the screen is drawn again, once the
 * details of the photo on show have come or couldn't be had. `on`: sharp areas are on at the
 * start; they stay as set while the screen is open. `close()`: nothing is drawn after it.
 */
export function openSharpView({ isShown, redraw, on = false }) {
  let sharp = on;
  let closed = false;
  let areas = null; // {id, tiles, node, stop}: the sharp areas on the big picture, while on
  const details = new Map(); // photo id -> GET /api/photos/{id}, as last answered
  const asking = new Set(); // photo ids whose details are on their way
  const stale = new Set(); // photo ids whose details are from before the last new scan
  const unread = new Set(); // photo ids whose details couldn't be had, the last time
  let scans = 0; // counts new scans: details asked for before one are stale when they come

  /** Asked for when the photo comes on show, unless they are there and not stale. What was
   * there stays until the answer comes. If they can't be had, they are asked for again the next
   * time it is on show, and meanwhile it has no sharp areas (B9). */
  async function load(id) {
    if (asking.has(id) || (details.has(id) && !stale.has(id))) return;
    asking.add(id);
    const scan = scans;
    let photo;
    try {
      photo = await get(`/api/photos/${id}`, LIMIT);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      asking.delete(id);
      details.delete(id);
      stale.delete(id);
      unread.add(id);
      if (!closed && isShown(id)) redraw();
      return;
    }
    asking.delete(id);
    details.set(id, photo);
    unread.delete(id);
    if (scan === scans) stale.delete(id);
    if (closed || !isShown(id)) return;
    redraw();
    if (stale.has(id)) load(id); // a new scan came while it was on its way
  }

  /** A new scan: the details there are stay shown until new ones come, so that sharp areas
   * that are on don't blink. */
  function newScan() {
    scans += 1;
    for (const id of details.keys()) stale.add(id);
  }

  /** Known to have none, or they couldn't be had. Until GET /api/photos/{id} has answered,
   * that isn't known. */
  function noSharpAreas(id) {
    if (unread.has(id)) return true;
    const photo = details.get(id);
    return Boolean(photo) && !hasSharpAreas(photo.sharp_tiles);
  }

  /** The grid on the big picture, kept while the same photo is on show. Null while off. */
  function overlay(id, picture) {
    const tiles = details.get(id)?.sharp_tiles;
    if (!sharp || !hasSharpAreas(tiles)) {
      areas?.stop();
      areas = null;
      return null;
    }
    if (areas?.id !== id || areas.tiles !== tiles) {
      areas?.stop();
      const node = sharpAreas(tiles);
      areas = { id, tiles, node, stop: fitFrame(node, picture) };
    }
    return areas.node;
  }

  function close() {
    closed = true;
    areas?.stop();
    areas = null;
  }

  return {
    load,
    newScan,
    details: (id) => details.get(id),
    noSharpAreas,
    isOn: () => sharp,
    toggle: () => {
      sharp = !sharp;
    },
    overlay,
    close,
  };
}
