"""Group a library: exact copies, bursts and lookalikes become stacks, each with Our pick.

Stacks are rebuilt from scratch on every run (decisions belong to photos, not stacks):
the library's copy sets and stacks are deleted and rewritten in one transaction.

Linking is union-find, in this order:

1. copy links (byte-identical photos), always applied;
2. burst links (one camera, seconds apart, look alike), always applied;
3. lookalike links, closest first. A lookalike link that would make a stack bigger than
   ``MAX_STACK`` photos is skipped, so flat or near-blank frames can't chain thousands
   of unrelated photos together.

A stack is a ``burst`` if a burst link joined two photos that are not copies of each other
(copies share their camera and time, so they always look like a burst); otherwise it is
``lookalikes``. Every photo is measured from one file, chosen by the same rule as the
analysis step (JPEG, then HEIC, other images, RAW). Bad or missing measurements never stop
grouping: such photos simply can't link by time or look, and score 0.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from culler.analyze.runner import IS_SOURCE_SQL, unsigned64
from culler.catalog.db import Catalog
from culler.group.bursts import Shot, burst_pairs
from culler.group.copies import copy_sets, load_photo_facts
from culler.group.scoring import Candidate, score_stack
from culler.group.similar import lookalike_pairs

MAX_STACK = 200
LOOKALIKE_BLOCK = 1024  # a 2048 tile can briefly need ~100 MB; 1024 keeps it near 25 MB

# One row per present photo: its measured file's analysis (NULLs if it has none yet).
_MEASURED = f"""
    SELECT f.photo_id, a.width, a.height, a.taken_at, a.camera, a.phash, a.sharpness,
           a.highlights, a.shadows, a.noise, a.error, a.file_id IS NULL AS unmeasured
    FROM files f
    JOIN photos p ON p.id = f.photo_id
    LEFT JOIN analysis a ON a.file_id = f.id
    WHERE f.library_id = ? AND f.state = 'present' AND p.status = 'present'
      AND p.held_batch_id IS NULL
      AND f.role != 'xmp' AND {IS_SOURCE_SQL}
"""


@dataclass
class GroupReport:
    copy_sets: int = 0
    stacks: int = 0
    bursts: int = 0
    lookalikes: int = 0
    photos_in_stacks: int = 0
    seconds: float = 0.0


class _Union:
    def __init__(self, ids: list[int]) -> None:
        self.parent = {i: i for i in ids}
        self.size = dict.fromkeys(ids, 1)
        self.burst = dict.fromkeys(ids, False)

    def find(self, x: int) -> int:
        parent = self.parent
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def join(self, a: int, b: int, *, limit: int | None = None) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if limit is not None and self.size[ra] + self.size[rb] > limit:
            return False
        if self.size[ra] < self.size[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.size[ra] += self.size[rb]
        self.burst[ra] = self.burst[ra] or self.burst[rb]
        return True


def _pixels(width: object, height: object) -> int | None:
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        return width * height
    return None


def _phash(value: object) -> int | None:
    return unsigned64(value) if isinstance(value, int) else None


def group_library(catalog: Catalog, library_id: int) -> GroupReport:
    """Rebuild the library's copy sets and stacks. Never raises on bad analysis data.

    Reading and linking happen before the write transaction; only the delete and rebuild
    run inside it, which is what keeps a run atomic (R7) without holding the writer lock
    during the lookalike search.
    """
    started = time.perf_counter()
    conn = catalog.conn

    sets = copy_sets(load_photo_facts(conn, library_id))
    candidates: dict[int, Candidate] = {}
    shots: list[Shot] = []
    for r in conn.execute(_MEASURED, (library_id,)):
        pid = int(r["photo_id"])
        if pid in candidates:
            continue  # defensive: the source rule yields one file per photo
        error = bool(r["unmeasured"]) or r["error"] is not None
        taken_at = r["taken_at"] if isinstance(r["taken_at"], str) else None
        candidates[pid] = Candidate(
            photo_id=pid,
            sharpness=r["sharpness"],
            highlights=r["highlights"],
            shadows=r["shadows"],
            noise=r["noise"],
            pixels=_pixels(r["width"], r["height"]),
            taken_at=taken_at,
            error=error,
        )
        phash = None if error else _phash(r["phash"])
        camera = r["camera"] if isinstance(r["camera"], str) else None
        shots.append(Shot(pid, camera, taken_at, phash))

    keepers = {keeper for keeper, _ in sets}
    copy_of: dict[int, int] = {}
    for n, (_, members) in enumerate(sets):
        for pid in members:
            copy_of[pid] = n
    uf = _Union(sorted(candidates.keys() | copy_of.keys()))

    for keeper, members in sets:
        for pid in members:
            uf.join(keeper, pid)

    for a, b in burst_pairs(shots):
        uf.join(a, b)
        if a in copy_of and copy_of.get(a) == copy_of.get(b):
            continue  # copies of each other share camera and time: that's no burst
        uf.burst[uf.find(a)] = True

    hashed = [s for s in shots if s.phash is not None]
    links = lookalike_pairs(
        [s.photo_id for s in hashed],
        [s.phash for s in hashed if s.phash is not None],
        block=LOOKALIKE_BLOCK,
    )
    links.sort(key=lambda link: (link[2], link[0], link[1]))
    for a, b, _ in links:
        uf.join(a, b, limit=MAX_STACK)

    groups: dict[int, list[int]] = {}
    for pid in uf.parent:
        groups.setdefault(uf.find(pid), []).append(pid)
    stacks: list[tuple[str, int, dict[int, float]]] = []
    for root, members in groups.items():
        if len(members) < 2:
            continue
        members.sort()
        pick, scores = score_stack(
            [
                candidates.get(p) or Candidate(p, None, None, None, None, None, None, True)
                for p in members
            ],
            keepers,
        )
        stacks.append(("burst" if uf.burst[root] else "lookalikes", pick, scores))
    stacks.sort(key=lambda s: min(s[2]))

    with catalog.write() as w:
        w.execute("DELETE FROM copy_sets WHERE library_id = ?", (library_id,))
        w.execute("DELETE FROM stacks WHERE library_id = ?", (library_id,))
        for keeper, members in sets:
            set_id = w.execute(
                "INSERT INTO copy_sets (library_id, keeper_photo_id) VALUES (?, ?)",
                (library_id, keeper),
            ).lastrowid
            w.executemany(
                "INSERT INTO copy_members (copy_set_id, photo_id) VALUES (?, ?)",
                [(set_id, pid) for pid in members],
            )
        for kind, pick, scores in stacks:
            stack_id = w.execute(
                "INSERT INTO stacks (library_id, kind, pick_photo_id) VALUES (?, ?, ?)",
                (library_id, kind, pick),
            ).lastrowid
            w.executemany(
                "INSERT INTO stack_members (stack_id, photo_id, score) VALUES (?, ?, ?)",
                [(stack_id, pid, score) for pid, score in sorted(scores.items())],
            )
        # Final until something makes them outdated (U12), in this same write.
        w.execute("UPDATE libraries SET sorted = 1 WHERE id = ?", (library_id,))

    bursts = sum(kind == "burst" for kind, _, _ in stacks)
    return GroupReport(
        copy_sets=len(sets),
        stacks=len(stacks),
        bursts=bursts,
        lookalikes=len(stacks) - bursts,
        photos_in_stacks=sum(len(scores) for _, _, scores in stacks),
        seconds=time.perf_counter() - started,
    )
