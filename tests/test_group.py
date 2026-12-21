from __future__ import annotations

import dataclasses
import random
import shutil
import sqlite3
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from culler.analyze.metrics import ANALYZER_VERSION
from culler.analyze.runner import analyze_library
from culler.catalog import marks
from culler.catalog.db import Catalog
from culler.group import stacks as stacks_module
from culler.group.copies import copy_sets, load_photo_facts
from culler.group.stacks import GroupReport, group_library
from culler.group.vectors import Vectors, cosine_pairs
from culler.scan.scanner import add_library, scan_library
from tests.bench import limit
from tests.fixtures import assert_in_temp
from tests.fixtures import images as im
from tests.fixtures.library import Manifest
from tests.fixtures.vectors import insert_vectors, near, unit


@dataclass
class Grouped:
    m: Manifest
    cat: Catalog
    lib: int
    report: GroupReport

    def photo_of(self, rel: str) -> int:
        row = self.cat.conn.execute(
            "SELECT photo_id FROM files WHERE library_id = ? AND rel_path = ?", (self.lib, rel)
        ).fetchone()
        assert row is not None, rel
        return int(row[0])


def stacks_of(cat: Catalog, lib: int) -> dict[int, tuple[str, int, frozenset[int]]]:
    """stack id -> (kind, pick, member photo ids)"""
    out: dict[int, tuple[str, int, frozenset[int]]] = {}
    for s in cat.conn.execute(
        "SELECT id, kind, pick_photo_id FROM stacks WHERE library_id = ?", (lib,)
    ):
        members = frozenset(
            int(r[0])
            for r in cat.conn.execute(
                "SELECT photo_id FROM stack_members WHERE stack_id = ?", (s["id"],)
            )
        )
        out[int(s["id"])] = (str(s["kind"]), int(s["pick_photo_id"]), members)
    return out


def stack_containing(g: Grouped, pid: int) -> tuple[str, int, frozenset[int]]:
    found = [s for s in stacks_of(g.cat, g.lib).values() if pid in s[2]]
    assert len(found) == 1, f"photo {pid} is in {len(found)} stacks"
    return found[0]


def run_all(m: Manifest, cat_path: Path) -> Grouped:
    cat = Catalog(cat_path)
    lib = add_library(cat, Path(m.root))
    scan_library(cat, lib)
    analyze_library(cat, lib, workers=0)
    return Grouped(m, cat, lib, group_library(cat, lib))


@pytest.fixture(scope="module")
def grouped(
    synthetic_library: Manifest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Grouped]:
    g = run_all(synthetic_library, tmp_path_factory.mktemp("group") / "catalog.sqlite")
    yield g
    g.cat.close()


def is_sorted(cat: Catalog, lib: int) -> bool:
    return bool(cat.conn.execute("SELECT sorted FROM libraries WHERE id = ?", (lib,)).fetchone()[0])


@pytest.fixture
def own_library(synthetic_library: Manifest, tmp_path: Path) -> Iterator[Grouped]:
    """A private copy of the synthetic library, for tests that change files."""
    root = tmp_path / "Photos"
    assert_in_temp(root)
    shutil.copytree(synthetic_library.root, root, symlinks=True)
    g = run_all(dataclasses.replace(synthetic_library, root=str(root)), tmp_path / "catalog.sqlite")
    yield g
    g.cat.close()


def scene_photos(g: Grouped) -> dict[int, set[int]]:
    """Ground truth: scene id -> present photos measured without error."""
    ok = {
        int(r[0])
        for r in g.cat.conn.execute(
            "SELECT f.photo_id FROM files f JOIN analysis a ON a.file_id = f.id "
            "WHERE f.library_id = ? AND a.error IS NULL",
            (g.lib,),
        )
    }
    scanned = {
        str(r[0]): int(r[1])
        for r in g.cat.conn.execute(
            "SELECT rel_path, photo_id FROM files WHERE library_id = ? AND photo_id IS NOT NULL",
            (g.lib,),
        )
    }
    by_scene: dict[int, set[int]] = {}
    for rel, entry in g.m.files.items():
        if entry.scene is None or entry.kind == "corrupt" or rel not in scanned:
            continue
        pid = scanned[rel]
        if pid in ok:
            by_scene.setdefault(entry.scene, set()).add(pid)
    return by_scene


def test_every_multi_photo_scene_is_one_stack(grouped: Grouped) -> None:
    by_scene = scene_photos(grouped)
    scene_of = {pid: sid for sid, pids in by_scene.items() for pid in pids}
    stacks = stacks_of(grouped.cat, grouped.lib)
    member_sets = {members for _, _, members in stacks.values()}
    for sid, pids in by_scene.items():
        if len(pids) >= 2:
            assert frozenset(pids) in member_sets, f"scene {sid} is not exactly one stack"
    for _, _, members in stacks.values():
        assert len({scene_of.get(p) for p in members}) == 1, "a stack mixes scenes"
    assert len(stacks) == sum(len(p) >= 2 for p in by_scene.values())


def test_report_counts(grouped: Grouped) -> None:
    stacks = stacks_of(grouped.cat, grouped.lib)
    r = grouped.report
    assert r.stacks == len(stacks)
    assert r.bursts == sum(k == "burst" for k, _, _ in stacks.values())
    assert r.lookalikes == r.stacks - r.bursts
    assert r.photos_in_stacks == sum(len(m) for _, _, m in stacks.values())
    assert r.copy_sets == 2
    assert r.seconds >= 0


def test_bursts_are_burst_stacks_with_the_sharp_pick(grouped: Grouped) -> None:
    for burst in grouped.m.bursts:
        frames = {grouped.photo_of(f) for f in burst.frames}
        kind, pick, members = stack_containing(grouped, next(iter(frames)))
        assert members == frames
        assert kind == "burst"
        assert pick == grouped.photo_of(burst.pick)


def test_copy_set_stack_is_lookalikes_not_burst(grouped: Grouped) -> None:
    a = grouped.m.copy_sets[0]
    kind, _, members = stack_containing(grouped, grouped.photo_of(a.files[0]))
    assert members == {grouped.photo_of(f) for f in a.files}
    assert kind == "lookalikes"


def test_copy_set_stack_picks_the_keeper(grouped: Grouped) -> None:
    for c in grouped.m.copy_sets:
        _, pick, _ = stack_containing(grouped, grouped.photo_of(c.files[0]))
        keeper = next(
            k
            for k, members in copy_sets(load_photo_facts(grouped.cat.conn, grouped.lib))
            if pick in members
        )
        assert pick == keeper  # identical files tie on score; the tie goes to the keeper
    a = grouped.m.copy_sets[0]
    assert a.keeper is not None
    assert stack_containing(grouped, grouped.photo_of(a.keeper))[1] == grouped.photo_of(a.keeper)


def test_soft_pairs_pick_the_sharp_frame(grouped: Grouped) -> None:
    for soft in grouped.m.soft:
        _, pick, members = stack_containing(grouped, grouped.photo_of(soft.sharp))
        assert grouped.photo_of(soft.blurred) in members
        assert pick == grouped.photo_of(soft.sharp)


def test_noise_stack_picks_the_clean_frame(grouped: Grouped) -> None:
    clean = grouped.photo_of(grouped.m.noisy[0].clean)
    _, pick, members = stack_containing(grouped, clean)
    assert pick == clean
    assert {grouped.photo_of(n.path) for n in grouped.m.noisy} <= members


def test_lookalikes_months_apart_stack(grouped: Grouped) -> None:
    big, small = grouped.m.lookalikes[0]
    kind, _, members = stack_containing(grouped, grouped.photo_of(big))
    assert members == {grouped.photo_of(big), grouped.photo_of(small)}
    assert kind == "lookalikes"


def test_copy_sets_match_copy_detection(grouped: Grouped) -> None:
    expected = {
        (keep, tuple(members))
        for keep, members in copy_sets(load_photo_facts(grouped.cat.conn, grouped.lib))
    }
    stored = set()
    for row in grouped.cat.conn.execute(
        "SELECT id, keeper_photo_id FROM copy_sets WHERE library_id = ?", (grouped.lib,)
    ):
        members = tuple(
            sorted(
                int(r[0])
                for r in grouped.cat.conn.execute(
                    "SELECT photo_id FROM copy_members WHERE copy_set_id = ?", (row["id"],)
                )
            )
        )
        stored.add((int(row["keeper_photo_id"]), members))
    assert stored == expected
    a = grouped.m.copy_sets[0]
    assert a.keeper is not None
    assert grouped.photo_of(a.keeper) in {keep for keep, _ in stored}


def test_corrupt_photos_are_in_no_stack(grouped: Grouped) -> None:
    in_stacks = {p for _, _, m in stacks_of(grouped.cat, grouped.lib).values() for p in m}
    for rel in grouped.m.corrupt:
        assert grouped.photo_of(rel) not in in_stacks


def test_idempotent(grouped: Grouped) -> None:
    before = sorted((k, p, sorted(m)) for k, p, m in stacks_of(grouped.cat, grouped.lib).values())
    group_library(grouped.cat, grouped.lib)
    after = sorted((k, p, sorted(m)) for k, p, m in stacks_of(grouped.cat, grouped.lib).values())
    assert after == before
    n_sets = grouped.cat.conn.execute("SELECT count(*) FROM copy_sets").fetchone()[0]
    assert n_sets == 2


def test_deleted_burst_frame_leaves_the_stack(own_library: Grouped) -> None:
    g = own_library
    burst = g.m.bursts[1]  # Canon, JPEG only, 5 frames
    victim = next(f for f in burst.frames if f != burst.pick)
    victim_id = g.photo_of(victim)
    path = g.m.path(victim)
    assert_in_temp(path)
    path.unlink()
    scan_library(g.cat, g.lib)
    group_library(g.cat, g.lib)
    in_stacks = {p for _, _, m in stacks_of(g.cat, g.lib).values() for p in m}
    assert victim_id not in in_stacks
    kind, pick, members = stack_containing(g, g.photo_of(burst.pick))
    assert members == {g.photo_of(f) for f in burst.frames if f != victim}
    assert kind == "burst"
    assert pick == g.photo_of(burst.pick)


def test_overwritten_lookalike_breaks_the_stack(own_library: Grouped) -> None:
    g = own_library
    big, small = g.m.lookalikes[0]
    path = g.m.path(small)
    assert_in_temp(path)
    path.write_bytes(im.encode_jpeg(im.scene(987_654, 600, 400), quality=90))
    scan_library(g.cat, g.lib)
    analyze_library(g.cat, g.lib, workers=0)
    group_library(g.cat, g.lib)
    in_stacks = {p for _, _, m in stacks_of(g.cat, g.lib).values() for p in m}
    assert g.photo_of(big) not in in_stacks
    assert g.photo_of(small) not in in_stacks


# --- photos inserted straight into the catalog ---------------------------------------------


def insert_photos(
    cat: Catalog, lib: int, rows: list[tuple[int | None, str | None, str | None]]
) -> list[int]:
    """Insert one JPEG photo per (phash, camera, taken_at); returns photo ids in order."""
    ids: list[int] = []
    with cat.write() as conn:
        for i, (phash, camera, taken_at) in enumerate(rows):
            pid = int(
                conn.execute(
                    "INSERT INTO photos (library_id, folder, key) VALUES (?, 'x', ?)",
                    (lib, f"p{i:06d}"),
                ).lastrowid
                or 0
            )
            fid = conn.execute(
                "INSERT INTO files (library_id, photo_id, rel_path, role, size, mtime_ns, "
                "needs_analysis) VALUES (?, ?, ?, 'jpeg', 1000, 0, 0)",
                (lib, pid, f"x/p{i:06d}.jpg"),
            ).lastrowid
            signed = None if phash is None else (phash - (1 << 64) if phash >= 1 << 63 else phash)
            conn.execute(
                "INSERT INTO analysis (file_id, width, height, taken_at, camera, phash, "
                "sharpness, highlights, shadows, noise, version, analyzed_at) "
                "VALUES (?, 600, 400, ?, ?, ?, ?, 0.01, 0.01, 2.0, ?, 0)",
                (fid, taken_at, camera, signed, 10.0 + i % 7, ANALYZER_VERSION),
            )
            ids.append(pid)
    return ids


def fresh(tmp_path: Path) -> tuple[Catalog, int]:
    root = tmp_path / "lib"
    root.mkdir()
    cat = Catalog(tmp_path / "catalog.sqlite")
    return cat, add_library(cat, root)


def test_chaining_guard_caps_stacks_at_200(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    insert_photos(cat, lib, [(0x0123_4567_89AB_CDEF, None, None)] * 300)
    group_library(cat, lib)
    sizes = [len(m) for _, _, m in stacks_of(cat, lib).values()]
    assert sorted(sizes) == [100, 200]
    cat.close()


def test_bad_rows_do_not_break_grouping(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    ids = insert_photos(
        cat,
        lib,
        [
            (5, "Cam", "not a date"),
            (5, "Cam", "2024-06-01 10:00:00"),
            (None, "Cam", "2024-06-01 10:00:01"),
            (7, None, None),
        ],
    )
    # a photo with a file but no analysis row at all
    with cat.write() as conn:
        pid = conn.execute(
            "INSERT INTO photos (library_id, folder, key) VALUES (?, 'x', 'bare')", (lib,)
        ).lastrowid
        conn.execute(
            "INSERT INTO files (library_id, photo_id, rel_path, role, size, mtime_ns) "
            "VALUES (?, ?, 'x/bare.jpg', 'jpeg', 1, 0)",
            (lib, pid),
        )
    group_library(cat, lib)
    stacks = list(stacks_of(cat, lib).values())
    assert [(k, sorted(m)) for k, _, m in stacks] == [("lookalikes", [ids[0], ids[1], ids[3]])]
    cat.close()


@pytest.mark.slow
def test_group_20k_under_15s(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    rng = random.Random(20_000)
    rows: list[tuple[int | None, str | None, str | None]] = []
    start = datetime(2024, 1, 1, 8, 0, 0)
    for b in range(2000):
        base = rng.getrandbits(64)
        camera = f"Camera {b % 20}"
        t0 = start + timedelta(seconds=30 * b)
        for i in range(5):
            h = base ^ (1 << rng.randrange(64)) if i else base
            when = (t0 + timedelta(milliseconds=100 * i)).isoformat(
                sep=" ", timespec="milliseconds"
            )
            rows.append((h, camera, when))
    rows += [(rng.getrandbits(64), None, None) for _ in range(10_000)]
    insert_photos(cat, lib, rows)

    t = time.perf_counter()
    report = group_library(cat, lib)
    elapsed = time.perf_counter() - t
    print(f"\ngroup_library on 20,000 photos: {elapsed:.2f} s ({report})")
    assert report.bursts >= 2000
    print(f"limit {limit(15.0):.1f}s")
    assert elapsed < limit(15.0)
    cat.close()


@pytest.mark.slow
def test_group_20k_with_vectors_under_15s(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    rng = random.Random(20_000)
    rows: list[tuple[int | None, str | None, str | None]] = []
    start = datetime(2024, 1, 1, 8, 0, 0)
    for b in range(2000):
        base = rng.getrandbits(64)
        camera = f"Camera {b % 20}"
        t0 = start + timedelta(seconds=30 * b)
        for i in range(5):
            h = base ^ (1 << rng.randrange(64)) if i else base
            when = (t0 + timedelta(milliseconds=100 * i)).isoformat(
                sep=" ", timespec="milliseconds"
            )
            rows.append((h, camera, when))
    rows += [(rng.getrandbits(64), None, None) for _ in range(10_000)]
    ids = insert_photos(cat, lib, rows)
    # A vector per photo: the 2,000 bursts of 5 are near each other, the rest random.
    vrng = np.random.default_rng(20_000)
    vecs: dict[int, np.ndarray] = {}
    for b in range(2000):
        centre = unit(vrng, 1)[0]
        vecs[ids[5 * b]] = centre
        for i in range(1, 5):
            vecs[ids[5 * b + i]] = near(centre, 0.95, vrng)
    for pid, vec in zip(ids[10_000:], unit(vrng, 10_000), strict=True):
        vecs[pid] = vec
    insert_vectors(cat, vecs)

    t = time.perf_counter()
    report = group_library(cat, lib, vectors_from=VEC)
    elapsed = time.perf_counter() - t
    print(f"\ngroup_library on 20,000 photos with vectors: {elapsed:.2f} s ({report})")
    assert report.bursts >= 2000
    assert report.with_vectors == 20_000
    print(f"limit {limit(15.0):.1f}s")
    assert elapsed < limit(15.0)
    cat.close()


def test_held_photos_are_left_out_of_grouping(own_library: Grouped) -> None:
    g = own_library
    burst_pid = g.photo_of(g.m.bursts[0].frames[1])
    copy_pid = g.photo_of(g.m.copy_sets[0].files[1])
    with g.cat.write() as conn:
        conn.execute(
            "INSERT INTO batches (id, library_id, folder, created_at, state) "
            "VALUES (1, ?, 'b', 1.0, 'held')",
            (g.lib,),
        )
        conn.execute(
            "UPDATE photos SET held_batch_id = 1 WHERE id IN (?, ?)", (burst_pid, copy_pid)
        )
    group_library(g.cat, g.lib)
    in_stacks = {int(r[0]) for r in g.cat.conn.execute("SELECT photo_id FROM stack_members")}
    in_copies = {int(r[0]) for r in g.cat.conn.execute("SELECT photo_id FROM copy_members")}
    assert burst_pid not in in_stacks
    assert copy_pid not in in_copies
    assert g.photo_of(g.m.bursts[0].frames[0]) in in_stacks


def test_a_library_is_sorted_once_its_groups_are_made(tmp_path: Path) -> None:
    root = tmp_path / "Trips"
    assert_in_temp(root)
    root.mkdir()
    for name in ("a.jpg", "b.jpg"):
        (root / name).write_bytes(im.encode_jpeg(im.scene(1, 160, 128)))
    cat = Catalog(tmp_path / "catalog.sqlite")
    (tmp_path / "other").mkdir()
    lib, other = add_library(cat, root), add_library(cat, tmp_path / "other")
    assert not is_sorted(cat, lib)
    scan_library(cat, lib)
    analyze_library(cat, lib, workers=0)
    assert not is_sorted(cat, lib)
    # Only in the write that has the groups: a failure in it leaves neither.
    cat.conn.execute(
        "CREATE TEMP TRIGGER full BEFORE INSERT ON copy_members "
        "BEGIN SELECT raise(FAIL, 'disk full'); END"
    )
    with pytest.raises(sqlite3.Error):
        group_library(cat, lib)
    assert not is_sorted(cat, lib)
    cat.conn.execute("DROP TRIGGER full")
    group_library(cat, lib)
    assert is_sorted(cat, lib)
    assert not is_sorted(cat, other)
    cat.close()


# --- grouping with the embedding vectors ---------------------------------------------------

VEC = ("test-0000", 1)
FAR = (1 << 30) - 1  # 30 bits away from a hash of 0
SAME = 0x0123_4567_89AB_CDEF  # one hash shared by several photos
T0, T1, T3 = "2024-06-01 10:00:00", "2024-06-01 10:00:01", "2024-06-01 10:00:03"


def piles(cat: Catalog, lib: int) -> list[tuple[str, list[int]]]:
    return sorted((k, sorted(m)) for k, _, m in stacks_of(cat, lib).values())


def two_at(cosine: float, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    base = unit(rng, 1)[0]
    return base, near(base, cosine, rng)


def test_no_vectors_is_identical(grouped: Grouped) -> None:
    def snapshot() -> list[tuple[str, int, list[int]]]:
        return sorted((k, p, sorted(m)) for k, p, m in stacks_of(grouped.cat, grouped.lib).values())

    today = snapshot()
    without = group_library(grouped.cat, grouped.lib)
    assert snapshot() == today
    report = group_library(grouped.cat, grouped.lib, vectors_from=VEC)
    assert snapshot() == today
    assert report.with_vectors == report.vetoed == report.burst_help == report.vector_links == 0
    for field in ("copy_sets", "stacks", "bursts", "lookalikes", "photos_in_stacks"):
        assert getattr(report, field) == getattr(without, field) == getattr(grouped.report, field)


def test_cosine_joins_far_hashes(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    a, b = insert_photos(cat, lib, [(0, None, None), (FAR, None, None)])
    insert_vectors(cat, dict(zip((a, b), two_at(0.90), strict=True)))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("lookalikes", [a, b])]
    assert report.vector_links == 1
    assert report.with_vectors == 2
    insert_vectors(cat, dict(zip((a, b), two_at(0.86), strict=True)))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == []
    assert report.vector_links == 0
    cat.close()


def test_veto_drops_a_phash_link(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    a, b = insert_photos(cat, lib, [(0, None, None), (0b1111, None, None)])
    insert_vectors(cat, dict(zip((a, b), two_at(0.70), strict=True)))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == []
    assert report.vetoed == 1
    assert group_library(cat, lib).vetoed == 0  # without vectors the pHash link holds
    assert piles(cat, lib) == [("lookalikes", [a, b])]
    insert_vectors(cat, dict(zip((a, b), two_at(0.80), strict=True)))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("lookalikes", [a, b])]
    assert report.vetoed == 0
    with cat.write() as conn:
        conn.execute(
            "DELETE FROM embeddings WHERE file_id IN (SELECT id FROM files WHERE photo_id = ?)",
            (b,),
        )
    insert_vectors(cat, {a: two_at(0.70)[0]})
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("lookalikes", [a, b])]
    assert (report.with_vectors, report.vetoed) == (1, 0)
    cat.close()


def test_burst_help(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    a, b = insert_photos(cat, lib, [(0, "Cam", T0), (FAR, "Cam", T1)])
    insert_vectors(cat, dict(zip((a, b), two_at(0.86), strict=True)))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("burst", [a, b])]
    assert report.burst_help == 1
    assert report.vector_links == 0
    insert_vectors(cat, dict(zip((a, b), two_at(0.84), strict=True)))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == []
    assert report.burst_help == 0
    cat.close()

    (tmp_path / "apart").mkdir()
    cat, lib = fresh(tmp_path / "apart")
    a, b = insert_photos(cat, lib, [(0, "Cam", T0), (FAR, "Cam", T3)])
    insert_vectors(cat, dict(zip((a, b), two_at(0.99), strict=True)))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("lookalikes", [a, b])]
    assert (report.burst_help, report.vector_links) == (0, 1)
    cat.close()

    (tmp_path / "noveto").mkdir()
    cat, lib = fresh(tmp_path / "noveto")
    a, b = insert_photos(cat, lib, [(0, "Cam", T0), ((1 << 12) - 1, "Cam", T1)])
    insert_vectors(cat, dict(zip((a, b), two_at(0.10), strict=True)))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("burst", [a, b])]
    assert (report.burst_help, report.vetoed) == (0, 0)
    cat.close()


def test_photo_without_vector_groups_as_today(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    a, b, c = insert_photos(cat, lib, [(0, None, None), (0b11, None, None), (0b1, None, None)])
    insert_vectors(cat, dict(zip((a, b), two_at(0.70), strict=True)))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("lookalikes", [a, b, c])]
    assert report.with_vectors == 2
    assert report.vetoed == 1
    cat.close()


def with_gram(gram: list[list[float]], seed: int = 0) -> list[np.ndarray]:
    """Unit float16 vectors whose pairwise cosines are ``gram`` (before the rounding)."""
    rng = np.random.default_rng(seed)
    basis, _ = np.linalg.qr(rng.standard_normal((384, len(gram))))
    coords = np.linalg.cholesky(np.array(gram)).T  # column i: vector i in the basis
    return [(basis @ coords[:, i]).astype(np.float16) for i in range(len(gram))]


def test_veto_drops_only_the_links_whose_own_cosine_is_low(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    a, b, c = insert_photos(cat, lib, [(SAME, None, None)] * 3)
    gram = [[1.0, 0.70, 0.80], [0.70, 1.0, 0.70], [0.80, 0.70, 1.0]]
    insert_vectors(cat, dict(zip((a, b, c), with_gram(gram), strict=True)))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("lookalikes", [a, c])]  # b's links are both under 0.75
    assert report.vetoed == 1  # b -> c's cut is undone by c -> a
    assert group_library(cat, lib).vetoed == 0  # without vectors all three share a pile
    assert piles(cat, lib) == [("lookalikes", [a, b, c])]
    cat.close()


def test_cut_member_rejoins_its_nearest_earlier_member(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    a, b, c, d = insert_photos(cat, lib, [(SAME, None, None)] * 4)
    # c -> d is vetoed; d passes with both a (0.80) and b (0.76) and rejoins b, the nearer.
    gram = [
        [1.0, 0.90, 0.90, 0.80],
        [0.90, 1.0, 0.90, 0.76],
        [0.90, 0.90, 1.0, 0.60],
        [0.80, 0.76, 0.60, 1.0],
    ]
    insert_vectors(cat, dict(zip((a, b, c, d), with_gram(gram), strict=True)))
    joined: list[tuple[int, int]] = []
    real_join = stacks_module._Union.join

    def spy(self: stacks_module._Union, x: int, y: int, *, limit: int | None = None) -> bool:
        joined.append((x, y))
        return real_join(self, x, y, limit=limit)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(stacks_module._Union, "join", spy)
        report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("lookalikes", [a, b, c, d])]
    assert (b, d) in joined and (a, d) not in joined and (c, d) not in joined
    assert report.vetoed == 0
    cat.close()


def test_identical_hashes_without_vectors_are_unchanged(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    ids = insert_photos(cat, lib, [(SAME, None, None)] * 3)
    for vectors_from in (None, VEC):  # no vectors stored: VEC changes nothing
        report = group_library(cat, lib, vectors_from=vectors_from)
        assert piles(cat, lib) == [("lookalikes", ids)]
        assert (report.with_vectors, report.vetoed, report.vector_links) == (0, 0, 0)
    cat.close()


def test_only_current_vectors_count(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    a, b = insert_photos(cat, lib, [(0, None, None), (FAR, None, None)])
    pair = dict(zip((a, b), two_at(0.95), strict=True))
    file_b = cat.conn.execute("SELECT id FROM files WHERE photo_id = ?", (b,)).fetchone()[0]

    def grouped_with(change: str, *params: object) -> tuple[list[tuple[str, list[int]]], int]:
        insert_vectors(cat, pair)
        with cat.write() as conn:
            conn.execute(change, params)
        report = group_library(cat, lib, vectors_from=VEC)
        return piles(cat, lib), report.with_vectors

    together = [("lookalikes", [a, b])]
    assert grouped_with("SELECT 1") == (together, 2)
    assert grouped_with("UPDATE embeddings SET model = 'other'") == ([], 0)
    assert grouped_with("UPDATE embeddings SET version = 0") == ([], 0)
    assert grouped_with("UPDATE embeddings SET thumb = 'old.jpg' WHERE file_id = ?", file_b) == (
        [],
        1,
    )
    assert grouped_with("UPDATE embeddings SET version = 2") == (together, 2)
    assert grouped_with(
        "UPDATE embeddings SET vector = zeroblob(10) WHERE file_id = ?", file_b
    ) == ([], 1)
    cat.close()


def test_join_order_prefers_cosine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stacks_module, "MAX_STACK", 3)
    cat, lib = fresh(tmp_path)
    rng = np.random.default_rng(3)
    # a and b are far from everything by pHash; c and d are 1 bit apart; d has no vector
    a, b, c, d = insert_photos(
        cat, lib, [(FAR << 30, None, None), (FAR, None, None), (0, None, None), (1, None, None)]
    )
    base = unit(rng, 1)[0]
    insert_vectors(cat, {b: base, a: near(base, 0.99, rng), c: near(base, 0.99, rng)})
    group_library(cat, lib)
    assert piles(cat, lib) == [("lookalikes", [c, d])]
    group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("lookalikes", [a, b, c])]  # not d: the cosine links went first
    cat.close()


def test_chaining_guard_holds_with_vectors(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    ids = insert_photos(cat, lib, [(0x0123_4567_89AB_CDEF, None, None)] * 300)
    same = unit(np.random.default_rng(4), 1)[0]
    insert_vectors(cat, dict.fromkeys(ids, same))
    report = group_library(cat, lib, vectors_from=VEC)
    sizes = [len(m) for _, _, m in stacks_of(cat, lib).values()]
    assert sorted(sizes) == [100, 200]
    assert report.with_vectors == 300
    cat.close()


def test_join_order_ignores_last_bit_noise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # BLAS kernels differ in the last bits of a float32 dot. Cosines that differ only that
    # much must join in (a, b) order, as exact ties do, or the cap leaves fragments.
    exact = Vectors.cosines

    def noise(a: int, b: int) -> float:
        return ((a * 31 + b) % 5) * 6e-8

    def noisy(self: Vectors, pairs: Sequence[tuple[int, int]]) -> list[float | None]:
        return [
            None if c is None else c - noise(a, b)
            for (a, b), c in zip(pairs, exact(self, pairs), strict=True)
        ]

    def noisy_search(v: Vectors) -> list[tuple[int, int, float]]:
        return [(a, b, c - noise(a, b)) for a, b, c in cosine_pairs(v)]

    monkeypatch.setattr(Vectors, "cosines", noisy)
    monkeypatch.setattr(stacks_module, "cosine_pairs", noisy_search)
    cat, lib = fresh(tmp_path)
    ids = insert_photos(cat, lib, [(0x0123_4567_89AB_CDEF, None, None)] * 300)
    same = unit(np.random.default_rng(4), 1)[0]
    insert_vectors(cat, dict.fromkeys(ids, same))
    group_library(cat, lib, vectors_from=VEC)
    sizes = [len(m) for _, _, m in stacks_of(cat, lib).values()]
    assert sorted(sizes) == [100, 200]
    cat.close()


def test_held_and_xmp_vectors_ignored(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    a, b, c = insert_photos(cat, lib, [(0, None, None), (FAR, None, None), (FAR << 31, None, None)])
    rng = np.random.default_rng(5)
    base = unit(rng, 1)[0]
    insert_vectors(cat, {a: base, b: near(base, 0.95, rng), c: near(base, 0.95, rng)})
    with cat.write() as conn:
        conn.execute(
            "INSERT INTO batches (id, library_id, folder, created_at, state) "
            "VALUES (1, ?, 'b', 1.0, 'held')",
            (lib,),
        )
        conn.execute("UPDATE photos SET held_batch_id = 1 WHERE id = ?", (b,))
        conn.execute("UPDATE files SET role = 'xmp' WHERE photo_id = ?", (c,))
    report = group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == []
    assert report.with_vectors == 1
    cat.close()


def test_marks_survive_regrouping(tmp_path: Path) -> None:
    cat, lib = fresh(tmp_path)
    a, b, c, d = insert_photos(
        cat, lib, [(0, None, None), (0b11, None, None), (FAR, None, None), (FAR ^ 0b1, None, None)]
    )
    group_library(cat, lib)
    before = stacks_of(cat, lib)
    assert sorted(sorted(m) for _, _, m in before.values()) == [[a, b], [c, d]]
    marks.set_flag(cat, [a], marks.KEEP)
    marks.set_flag(cat, [c], marks.SET_ASIDE)
    flags = {int(r[0]): int(r[1]) for r in cat.conn.execute("SELECT id, flag FROM photos")}

    rng = np.random.default_rng(6)
    base = unit(rng, 1)[0]
    insert_vectors(cat, {p: near(base, 0.97, rng) for p in (a, b, c, d)})
    group_library(cat, lib, vectors_from=VEC)
    assert piles(cat, lib) == [("lookalikes", [a, b, c, d])]
    assert {int(r[0]): int(r[1]) for r in cat.conn.execute("SELECT id, flag FROM photos")} == flags
    for pile_id, (_, pick, members) in before.items():
        with pytest.raises(marks.PileChanged):
            marks.keep_pick(cat, pile_id, pick, sorted(members))
    assert {int(r[0]): int(r[1]) for r in cat.conn.execute("SELECT id, flag FROM photos")} == flags
    cat.close()


def test_vectors_load_whatever_the_file_sizes(tmp_path: Path) -> None:
    """Files of different sizes must not split the vectors into separate groups."""
    cat, lib = fresh(tmp_path)
    ids = insert_photos(cat, lib, [(0, None, None)] * 6)
    insert_vectors(cat, dict(zip(ids, unit(np.random.default_rng(3), 6), strict=True)))
    with cat.write() as conn:
        for i, pid in enumerate(ids):
            conn.execute("UPDATE files SET size = ? WHERE photo_id = ?", (1000 + i, pid))
    report = group_library(cat, lib, vectors_from=VEC)
    assert report.with_vectors == 6
    cat.close()
