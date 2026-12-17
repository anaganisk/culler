"""Exact-copy sets: photos whose files are byte-identical, with a recommended copy to keep."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class PhotoFacts:
    photo_id: int
    has_raw: bool
    has_sidecar: bool
    earliest_mtime_ns: int
    first_rel_path: str
    full_hashes: frozenset[bytes]


def load_photo_facts(conn: sqlite3.Connection, library_id: int) -> list[PhotoFacts]:
    """One row per present photo, counting its present files only."""
    rows = conn.execute(
        """
        SELECT f.photo_id, f.role, f.rel_path, f.mtime_ns, f.full_hash
        FROM files f JOIN photos p ON p.id = f.photo_id
        WHERE f.library_id = ? AND f.state = 'present' AND p.status = 'present'
          AND p.held_batch_id IS NULL
        ORDER BY f.photo_id, f.rel_path
        """,
        (library_id,),
    ).fetchall()
    by_photo: dict[int, list[sqlite3.Row]] = {}
    for r in rows:
        by_photo.setdefault(int(r["photo_id"]), []).append(r)
    out: list[PhotoFacts] = []
    for pid, files in by_photo.items():
        images = [r for r in files if r["role"] != "xmp"]
        if not images:
            continue
        out.append(
            PhotoFacts(
                photo_id=pid,
                has_raw=any(r["role"] == "raw" for r in files),
                has_sidecar=any(r["role"] == "xmp" for r in files),
                earliest_mtime_ns=min(int(r["mtime_ns"]) for r in images),
                first_rel_path=min(str(r["rel_path"]) for r in images),
                full_hashes=frozenset(bytes(r["full_hash"]) for r in images if r["full_hash"]),
            )
        )
    return out


def copy_sets(facts: list[PhotoFacts]) -> list[tuple[int, list[int]]]:
    """(keeper photo id, sorted member ids) for each group of 2+ photos sharing a full hash."""
    parent: dict[int, int] = {f.photo_id: f.photo_id for f in facts}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    owner: dict[bytes, int] = {}
    for f in facts:
        for h in f.full_hashes:
            if h in owner:
                parent[find(f.photo_id)] = find(owner[h])
            else:
                owner[h] = f.photo_id
    groups: dict[int, list[PhotoFacts]] = {}
    for f in facts:
        groups.setdefault(find(f.photo_id), []).append(f)
    result = []
    for members in groups.values():
        if len(members) < 2:
            continue
        best = min(
            members,
            key=lambda f: (
                not f.has_raw,
                not f.has_sidecar,
                f.earliest_mtime_ns,
                len(f.first_rel_path),
                f.first_rel_path,
            ),
        )
        result.append((best.photo_id, sorted(f.photo_id for f in members)))
    return sorted(result, key=lambda s: s[1][0])
