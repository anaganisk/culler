// The libraries, with everything that First run, Home and the analysing screen show of them.

import { get, LIMIT } from "./api.js";

const SHOTS = 4; // photos on each of Home's large cards (U14)

/**
 * Every library as GET /api/libraries has it, plus `piles`, how many of those have something
 * `left` to decide, `bytes_back`, the size of its extra copies, `copies_left`, how many of its
 * copy sets have a copy without a mark, and `shots`: for "copies",
 * "burst" and "lookalikes", the photo Culler keeps or our pick of each of the first sets and
 * piles, as {id, name}, only those with a thumbnail. A library that isn't sorted has none of
 * these: its piles and copies aren't final, and Home doesn't count them (U12).
 */
export async function loadLibraries() {
  const { libraries } = await get("/api/libraries", LIMIT);
  return Promise.all(
    libraries.map(async (library) => {
      if (!library.sorted) {
        return { ...library, piles: 0, left: 0, bytes_back: 0, copies_left: 0, shots: {} };
      }
      const here = `/api/libraries/${library.id}`;
      const [bursts, lookalikes, copies] = await Promise.all([
        get(`${here}/piles?kind=burst&limit=${SHOTS}`, LIMIT),
        get(`${here}/piles?kind=lookalikes&limit=${SHOTS}`, LIMIT),
        get(`${here}/copies?limit=${SHOTS}`, LIMIT),
      ]);
      return {
        ...library,
        piles: bursts.total + lookalikes.total,
        left: bursts.left + lookalikes.left,
        bytes_back: copies.bytes_back,
        copies_left: copies.left,
        shots: {
          burst: bursts.piles.map((pile) => shot(pile.photos, pile.pick_photo_id)),
          lookalikes: lookalikes.piles.map((pile) => shot(pile.photos, pile.pick_photo_id)),
          copies: copies.sets.map((set) => shot(set.photos, set.keeper_photo_id)),
        },
      };
    }),
  ).then((all) => all.map(withShown));
}

function shot(photos, id) {
  const photo = photos.find((one) => one.id === id);
  return photo?.has_thumb ? { id: photo.id, name: photo.name } : null;
}

function withShown(library) {
  const shots = Object.fromEntries(
    Object.entries(library.shots).map(([kind, list]) => [kind, list.filter(Boolean)]),
  );
  return { ...library, shots };
}
