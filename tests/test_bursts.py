from __future__ import annotations

from pathlib import Path

from culler.analyze.runner import analyze_library, unsigned64
from culler.catalog.db import Catalog
from culler.group.bursts import Shot, burst_pairs
from culler.scan.scanner import add_library, scan_library
from tests.fixtures.library import Manifest

CAM = "Canon EOS"


def shot(pid: int, t: str | None, camera: str | None = CAM, phash: int | None = 0) -> Shot:
    return Shot(pid, camera, t, phash)


def test_three_frames_form_a_chain() -> None:
    shots = [
        shot(1, "2024-05-01 10:00:00.000"),
        shot(2, "2024-05-01 10:00:00.100", phash=0b11),
        shot(3, "2024-05-01 10:00:00.200", phash=0b111),
    ]
    assert burst_pairs(shots) == [(1, 2), (2, 3)]


def test_input_order_does_not_matter() -> None:
    shots = [shot(3, "2024-05-01 10:00:00.2"), shot(1, "2024-05-01 10:00:00.0")]
    assert burst_pairs(shots) == [(1, 3)]


def test_two_cameras_interleaved_do_not_cross_link() -> None:
    shots = [
        shot(1, "2024-05-01 10:00:00", "Nikon"),
        shot(2, "2024-05-01 10:00:00", "Apple iPhone"),
        shot(3, "2024-05-01 10:00:01", "Nikon"),
        shot(4, "2024-05-01 10:00:01", "Apple iPhone"),
    ]
    assert sorted(burst_pairs(shots)) == [(1, 3), (2, 4)]


def test_gap_limit() -> None:
    assert burst_pairs([shot(1, "2024-05-01 10:00:00"), shot(2, "2024-05-01 10:00:02")]) == [(1, 2)]
    assert burst_pairs([shot(1, "2024-05-01 10:00:00"), shot(2, "2024-05-01 10:00:02.5")]) == []


def test_missing_fields_never_link() -> None:
    base = shot(1, "2024-05-01 10:00:00")
    for other in (
        shot(2, None),
        shot(2, "2024-05-01 10:00:00", camera=None),
        shot(2, "2024-05-01 10:00:00", phash=None),
    ):
        assert burst_pairs([base, other]) == []


def test_malformed_time_is_skipped_not_raised() -> None:
    shots = [
        shot(1, "2024-05-01 10:00:00"),
        shot(2, "not a date"),
        shot(3, ""),
        shot(4, "2024-05-01 10:00:01"),
    ]
    assert burst_pairs(shots) == [(1, 4)]


def test_distance_limit() -> None:
    t1, t2 = "2024-05-01 10:00:00", "2024-05-01 10:00:01"
    assert burst_pairs([shot(1, t1, phash=0), shot(2, t2, phash=(1 << 16) - 1)]) == [(1, 2)]
    assert burst_pairs([shot(1, t1, phash=0), shot(2, t2, phash=(1 << 17) - 1)]) == []


def test_burst_pairs_cosine() -> None:
    t0, t1, t3 = "2024-05-01 10:00:00", "2024-05-01 10:00:01", "2024-05-01 10:00:03"
    far = (1 << 30) - 1
    table = {(1, 2): 0.86, (2, 3): 0.84, (3, 4): 0.99, (4, 5): 0.10}

    def cosine(a: int, b: int) -> float | None:
        return table.get((min(a, b), max(a, b)))

    shots = [
        shot(1, t0, phash=0),
        shot(2, t1, phash=far),  # far hash, cosine 0.86: helped
        shot(3, "2024-05-01 10:00:02", phash=0),  # cosine 0.84: not enough
        shot(4, t3, phash=far),  # cosine 0.99: helped
        shot(5, "2024-05-01 10:00:04", phash=far ^ 0b1),  # pHash 1 apart: joins on its own
        shot(6, "2024-05-01 10:00:05", phash=0),  # far, and no cosine at all
    ]
    assert burst_pairs(shots) == [(4, 5)]
    assert burst_pairs(shots, cosine=cosine) == [(1, 2), (3, 4), (4, 5)]
    assert burst_pairs(shots, cosine=cosine, min_cosine=0.84) == [(1, 2), (2, 3), (3, 4), (4, 5)]
    assert burst_pairs(shots, cosine=lambda a, b: None) == [(4, 5)]
    # the gap still rules: a helped pair further apart than max_gap_s doesn't join
    assert (
        burst_pairs([shot(1, t0, phash=0), shot(2, t3, phash=far)], cosine=lambda a, b: 1.0) == []
    )
    # a camera, a time and a hash are still needed
    assert burst_pairs([shot(1, t0), shot(2, t1, phash=None)], cosine=lambda a, b: 1.0) == []


def test_integration_manifest_bursts(synthetic_library: Manifest, tmp_path: Path) -> None:
    m = synthetic_library
    cat = Catalog(tmp_path / "catalog.sqlite")
    lib = add_library(cat, Path(m.root))
    scan_library(cat, lib)
    analyze_library(cat, lib, workers=0)
    rows = cat.conn.execute(
        """
        SELECT f.photo_id, f.rel_path, a.camera, a.taken_at, a.phash
        FROM files f
        JOIN photos p ON p.id = f.photo_id
        JOIN analysis a ON a.file_id = f.id
        WHERE f.library_id = ? AND f.state = 'present' AND p.status = 'present'
        ORDER BY f.photo_id, f.id
        """,
        (lib,),
    ).fetchall()
    shots: dict[int, Shot] = {}
    path_of: dict[str, int] = {}
    for r in rows:
        pid = int(r["photo_id"])
        path_of[str(r["rel_path"])] = pid
        # first measured file per photo is enough: frames of one photo share a time and camera
        shots.setdefault(
            pid,
            Shot(
                pid,
                r["camera"],
                r["taken_at"],
                None if r["phash"] is None else unsigned64(int(r["phash"])),
            ),
        )
    parent = {pid: pid for pid in shots}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in burst_pairs(list(shots.values())):
        parent[find(a)] = find(b)
    comps: dict[int, set[int]] = {}
    for pid in shots:
        comps.setdefault(find(pid), set()).add(pid)
    burst_ids = [{path_of[f] for f in burst.frames} for burst in m.bursts]
    for ids in burst_ids:
        assert ids in comps.values()  # exactly one component, nothing else joined in
    assert len({frozenset(ids) for ids in burst_ids}) == len(m.bursts)
    cat.close()
