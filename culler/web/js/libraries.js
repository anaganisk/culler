// The libraries, with everything that First run, Home and the analysing screen show of them.

import { get, LIMIT } from "./api.js";

/**
 * Every library as GET /api/libraries has it, plus `piles`, how many of those have something
 * `left` to decide, and `bytes_back`, the size of its extra copies.
 */
export async function loadLibraries() {
  const { libraries } = await get("/api/libraries", LIMIT);
  return Promise.all(
    libraries.map(async (library) => {
      const here = `/api/libraries/${library.id}`;
      const [piles, copies] = await Promise.all([
        get(`${here}/piles?limit=1`, LIMIT),
        get(`${here}/copies?limit=1`, LIMIT),
      ]);
      return {
        ...library,
        piles: piles.total,
        left: piles.left,
        bytes_back: copies.bytes_back,
      };
    }),
  );
}
