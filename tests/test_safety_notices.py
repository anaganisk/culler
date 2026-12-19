"""Holding-area notices (ruling O6): the exact words the UI shows for stuck states.

Every test builds its library under tmp_path. `notices` only reads: it never moves,
writes or recovers anything.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from culler.instance import LOCK_NAME
from culler.safety.checks import Blocked
from culler.safety.move import holding_root, recover_interrupted
from culler.safety.notices import Notice, notices
from tests import test_safety_plan as tsp
from tests.fixtures import assert_in_temp
from tests.test_safety_holding import (
    PARTLY_BACK,
    FakeTrash,
    _held_but_unsettled,
    do_empty,
    do_put_back,
    moved,
    never_trash,
)
from tests.test_safety_move import (
    SPACES,
    _interrupted,
    batch_state,
    files_of,
    in_holding,
    symlink_or_skip,
)
from tests.test_safety_plan import Lib, sidecar_photo

prepared = tsp.prepared
lib = tsp.lib

UNREACHABLE = (
    "Some photos are still being moved into the Holding area, but its folder can't be "
    "reached. Connect the drive with your library and try again."
)
LINKED = (
    "Culler stopped moving some photos because the Holding area folder was replaced by a "
    "link. Nothing more will move until it is a normal folder again."
)


def other(words: str) -> str:
    return (
        f"Culler couldn't finish moving {words}. Their files are safe; try again after "
        "checking the library folder."
    )


def name_taken(name: str, photo: str) -> str:
    return (
        f"Something named {name} is already where {photo} was. Move or rename it, then "
        "Put them back."
    )


def partly_back(photo: str, file: str) -> str:
    return (
        f"Part of {photo} ({file}) is back where it was, so Culler can't Put it back or "
        f"Send to Trash the rest. Move {file} back into the Holding area, or somewhere else."
    )


def all_back(photo: str) -> str:
    return (
        f"All of {photo} is back where it was. Choose Put them back to clear it from the "
        "Holding area."
    )


def all_back_but_changed(photo: str) -> str:
    return (
        f"All of {photo} is back where it was. Culler can't Put it back or Send to Trash "
        "it; this will be sorted out in a later version."
    )


def files_gone(photo: str) -> str:
    return (
        f"Some files of {photo} are already gone from the Holding area. You can still "
        "Send to Trash the rest."
    )


def all_gone(photo: str) -> str:
    return f"All files of {photo} are already gone from the Holding area. Send to Trash to finish."


def notes(lib: Lib) -> list[Notice]:
    assert_in_temp(lib.root)
    return notices(lib.cat, lib.lib)


def folder_of(lib: Lib, batch_id: int) -> str:
    row = lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch_id,)).fetchone()
    return str(row[0])


def free_pairs(lib: Lib) -> list[int]:
    """Photos of two or more image files in no stack and no copy set, other than IMG_0010."""
    side = lib.photo_of(sidecar_photo(lib))
    return [
        int(r[0])
        for r in lib.cat.conn.execute(
            "SELECT p.id FROM photos p WHERE p.library_id = ? AND p.status = 'present' "
            "AND p.held_batch_id IS NULL AND p.id != ? "
            "AND NOT EXISTS (SELECT 1 FROM stack_members m WHERE m.photo_id = p.id) "
            "AND NOT EXISTS (SELECT 1 FROM copy_members c WHERE c.photo_id = p.id) "
            "AND (SELECT COUNT(*) FROM files f WHERE f.photo_id = p.id AND f.role != 'xmp') >= 2 "
            "ORDER BY p.id",
            (lib.lib, side),
        )
    ]


def name_of(rel: str) -> str:
    return rel.rsplit("/", 1)[-1]


def main_name(lib: Lib, pid: int) -> str:
    """The JPEG of a RAW+JPEG pair."""
    rank = {"jpeg": 0, "heic": 1, "image": 2}
    rows = lib.cat.conn.execute(
        "SELECT rel_path, role FROM files WHERE photo_id = ? AND role != 'xmp'", (pid,)
    ).fetchall()
    best = min(rows, key=lambda r: (rank.get(str(r[1]), 3), str(r[0])))
    return name_of(str(best[0]))


# --- Waiting for recovery ------------------------------------------------------------


def test_waiting_batch_unreachable(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    batch, first, second, _ = _interrupted(lib, monkeypatch)
    bdir = holding_root(lib.root) / folder_of(lib, batch)
    away = tmp_path / "away"
    assert_in_temp(away)
    bdir.rename(away)

    assert notes(lib) == [Notice("waiting", batch, [first, second], UNREACHABLE)]
    assert sorted(recover_interrupted(lib.cat, lib.lib)) == [first, second]  # agrees


@pytest.mark.parametrize("which", ["holding", "batch"])
def test_waiting_batch_holding_is_a_link(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, which: str
) -> None:
    batch, first, second, _ = _interrupted(lib, monkeypatch)
    hold = holding_root(lib.root)
    target = hold if which == "holding" else hold / folder_of(lib, batch)
    away = tmp_path / "elsewhere"
    assert_in_temp(away)
    target.rename(away)
    symlink_or_skip(target, away, is_dir=True)

    assert notes(lib) == [Notice("waiting", batch, [first, second], LINKED)]
    assert sorted(recover_interrupted(lib.cat, lib.lib)) == [first, second]


def _two_unsettled(lib: Lib) -> tuple[int, list[int]]:
    """A `moving` batch where two photos never reached the holding area and are gone from
    their places too (a crash mid-confirm, then files lost): recovery waits for both.
    The third photo is wholly in the holding area and settles fine."""
    side = lib.photo_of(sidecar_photo(lib))
    a, b = lib.photo_of(SPACES), lib.photo_of(lib.m.unicode_nfc[0])
    result = moved(lib, [side, a, b])
    with lib.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving' WHERE id = ?", (result.batch_id,))
        for pid in (a, b):
            conn.execute(
                "UPDATE batch_files SET moved = 0 WHERE batch_id = ? AND photo_id = ?",
                (result.batch_id, pid),
            )
            conn.execute("UPDATE photos SET held_batch_id = NULL WHERE id = ?", (pid,))
    for pid in (a, b):
        for r in files_of(lib, pid):
            in_holding(lib, result.folder, r).unlink()
    return result.batch_id, sorted([a, b])


@pytest.mark.parametrize("n", [1, 2])
def test_waiting_batch_other(lib: Lib, monkeypatch: pytest.MonkeyPatch, n: int) -> None:
    if n == 1:
        batch, side, _ = _held_but_unsettled(lib, monkeypatch)
        stuck, words = [side], "1 photo"
    else:
        batch, stuck = _two_unsettled(lib)
        words = "2 photos"

    expected = [Notice("waiting", batch, stuck, other(words))]
    assert notes(lib) == expected
    # Recovery agrees on which photos it can't settle, and the notice stays.
    assert sorted(recover_interrupted(lib.cat, lib.lib)) == stuck
    assert batch_state(lib, batch) == "moving"
    assert notes(lib) == expected


# --- Held photos ---------------------------------------------------------------------


def test_name_taken_notice(lib: Lib) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side, lib.photo_of(SPACES)])
    rels = files_of(lib, side)  # CR3, JPG, xmp
    lib.path(rels[2]).write_bytes(b"a new sidecar")
    lib.path(rels[0]).write_bytes(b"a new raw")

    assert notes(lib) == [
        Notice("name_taken", result.batch_id, [side], name_taken(name_of(rels[0]), "IMG_0010.JPG"))
    ]
    out = do_put_back(lib, result.batch_id, [side])  # the same first name
    assert out.not_restored == [
        Blocked(side, f"Something named {name_of(rels[0])} is already where it was.")
    ]


def test_partly_back_notice(lib: Lib) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    jpeg = files_of(lib, side)[1]
    in_holding(lib, result.folder, jpeg).rename(lib.path(jpeg))

    assert notes(lib) == [
        Notice("partly_back", result.batch_id, [side], partly_back("IMG_0010.JPG", name_of(jpeg)))
    ]
    # Both actions the notice names refuse...
    out = do_empty(lib, result.batch_id, never_trash, permanent=True)
    assert out.refused == [Blocked(side, PARTLY_BACK)]
    back = do_put_back(lib, result.batch_id)
    assert back.restored == []
    assert back.not_restored == [
        Blocked(side, f"Something named {name_of(jpeg)} is already where it was.")
    ]
    # ...and doing what it says (moving the file back into the Holding area) lets Put
    # them back work.
    lib.path(jpeg).rename(in_holding(lib, result.folder, jpeg))
    assert notes(lib) == []
    assert do_put_back(lib, result.batch_id).restored == [side]


def test_partly_back_names_the_first_returned_file(lib: Lib) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)  # CR3, JPG, xmp: the RAW and the sidecar come back
    for r in (rels[2], rels[0]):
        in_holding(lib, result.folder, r).rename(lib.path(r))

    assert notes(lib) == [
        Notice(
            "partly_back", result.batch_id, [side], partly_back("IMG_0010.JPG", name_of(rels[0]))
        )
    ]


def test_all_back_notice(lib: Lib) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    for r in rels:
        in_holding(lib, result.folder, r).rename(lib.path(r))

    assert notes(lib) == [Notice("all_back", result.batch_id, [side], all_back("IMG_0010.JPG"))]
    # Empty still refuses it, and Put them back does what the notice says.
    out = do_empty(lib, result.batch_id, never_trash, permanent=True)
    assert out.emptied == []
    assert out.refused == [Blocked(side, PARTLY_BACK)]
    assert do_put_back(lib, result.batch_id).restored == [side]
    assert all(lib.path(r).exists() for r in rels)
    assert notes(lib) == []


def test_all_back_notice_without_the_batch_folder(lib: Lib) -> None:
    """The user also deleted the folders that were left empty."""
    pid = lib.photo_of(SPACES)
    result = moved(lib, [pid])
    in_holding(lib, result.folder, SPACES).rename(lib.path(SPACES))
    batch_dir = holding_root(lib.root) / result.folder
    assert_in_temp(batch_dir)
    for folder in sorted(batch_dir.rglob("*"), reverse=True):
        folder.rmdir()
    batch_dir.rmdir()
    assert notes(lib) == [
        Notice("all_back", result.batch_id, [pid], all_back(name_of(SPACES))),
    ]
    assert do_put_back(lib, result.batch_id).restored == [pid]


def test_all_back_notice_when_a_file_changed(lib: Lib) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    for r in rels:
        in_holding(lib, result.folder, r).rename(lib.path(r))
    lib.path(rels[2]).write_bytes(b"edited since")

    assert notes(lib) == [
        Notice("all_back", result.batch_id, [side], all_back_but_changed("IMG_0010.JPG"))
    ]
    # Neither action works on it.
    back = do_put_back(lib, result.batch_id)
    assert back.restored == []
    assert back.not_restored == [
        Blocked(side, f"Something named {name_of(rels[0])} is already where it was.")
    ]
    out = do_empty(lib, result.batch_id, never_trash, permanent=True)
    assert out.refused == [Blocked(side, PARTLY_BACK)]
    assert all(lib.path(r).exists() for r in rels)  # nothing touched


def test_files_gone_notice(lib: Lib) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    in_holding(lib, result.folder, files_of(lib, side)[0]).unlink()  # the RAW, by hand

    assert notes(lib) == [Notice("files_gone", result.batch_id, [side], files_gone("IMG_0010.JPG"))]
    out = do_put_back(lib, result.batch_id)
    assert out.not_restored == [
        Blocked(side, "Couldn't put it back (some of its files are no longer in the Holding area).")
    ]


def test_all_files_gone_notice(lib: Lib, tmp_path: Path) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    for r in files_of(lib, side):
        in_holding(lib, result.folder, r).unlink()  # all of it, by hand

    assert notes(lib) == [Notice("files_gone", result.batch_id, [side], all_gone("IMG_0010.JPG"))]
    # Send to Trash finishes it, as the notice says.
    trash = FakeTrash(tmp_path / "Trash")
    out = do_empty(lib, result.batch_id, trash)
    assert out.emptied == [side] and out.refused == []
    assert batch_state(lib, result.batch_id) == "emptied"
    assert notes(lib) == []


def test_no_notices_for_a_healthy_library(lib: Lib, tmp_path: Path) -> None:
    assert notes(lib) == []
    side = lib.photo_of(sidecar_photo(lib))
    a, b = lib.photo_of(SPACES), lib.photo_of(lib.m.unicode_nfc[0])
    held = moved(lib, [side, a])
    assert notes(lib) == []
    assert do_put_back(lib, held.batch_id, [a]).restored == [a]  # history rows stay
    assert notes(lib) == []
    emptied = moved(lib, [b])
    out = do_empty(lib, emptied.batch_id, FakeTrash(tmp_path / "Trash"))
    assert out.emptied == [b] and batch_state(lib, emptied.batch_id) == "emptied"
    assert do_put_back(lib, held.batch_id).restored == [side]
    assert batch_state(lib, held.batch_id) == "restored"
    assert notes(lib) == []


# --- Many states at once -------------------------------------------------------------


def _many_states(lib: Lib, tmp_path: Path) -> list[Notice]:
    """Batch 1 held: two names taken, one partly back, one with files gone. Batch 2 is
    waiting: its folder can't be reached. Returns the notices expected, in order."""
    side = lib.photo_of(sidecar_photo(lib))
    spaces = lib.photo_of(SPACES)
    pairs = free_pairs(lib)
    assert len(pairs) >= 2, "the fixture needs two more RAW+JPEG photos"
    pair, waiting = pairs[0], pairs[1]
    first = moved(lib, [side, spaces, pair])
    # IMG_0010 partly back; SPACES and the pair have their names taken.
    jpeg = files_of(lib, side)[1]
    in_holding(lib, first.folder, jpeg).rename(lib.path(jpeg))
    lib.path(SPACES).write_bytes(b"someone else's photo")
    pair_rels = files_of(lib, pair)
    lib.path(pair_rels[-1]).write_bytes(b"taken")
    # A fourth photo with files gone.
    gone = lib.photo_of(lib.m.unicode_nfc[0])
    second_held = moved(lib, [gone])
    for r in files_of(lib, gone):
        in_holding(lib, second_held.folder, r).unlink()

    stuck = moved(lib, [waiting])
    with lib.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving' WHERE id = ?", (stuck.batch_id,))
    away = tmp_path / "away"
    assert_in_temp(away)
    (holding_root(lib.root) / stuck.folder).rename(away)

    taken = sorted(
        [
            (spaces, name_taken(name_of(SPACES), name_of(SPACES))),
            (pair, name_taken(name_of(pair_rels[-1]), main_name(lib, pair))),
        ]
    )
    return [
        *(Notice("name_taken", first.batch_id, [pid], msg) for pid, msg in taken),
        Notice("partly_back", first.batch_id, [side], partly_back("IMG_0010.JPG", name_of(jpeg))),
        Notice("files_gone", second_held.batch_id, [gone], all_gone(name_of(lib.m.unicode_nfc[0]))),
        Notice("waiting", stuck.batch_id, [waiting], UNREACHABLE),
    ]


def disk(root: Path) -> dict[str, tuple[str, int, int, bytes]]:
    """Every path under root, the holding area included: kind, size, mtime, bytes hash.
    The lock file is kind, size and mtime only: on Windows it is byte-locked while open."""
    out: dict[str, tuple[str, int, int, bytes]] = {}
    for p in sorted(root.rglob("*")):
        st = p.lstat()
        if p.is_symlink():
            kind, data = "link", str(p.readlink()).encode()
        elif p.is_dir():
            kind, data = "dir", b""
        elif p.name == LOCK_NAME:
            kind, data = "file", b""
        else:
            kind, data = "file", p.read_bytes()
        out[p.relative_to(root).as_posix()] = (
            kind,
            st.st_size if kind == "file" else 0,
            st.st_mtime_ns,
            hashlib.blake2b(data).digest(),
        )
    return out


def tables(lib: Lib) -> dict[str, list[tuple[object, ...]]]:
    names = ["batches", "batch_files", "photos", "files", "removal_plans", "libraries"]
    return {t: sorted(tuple(r) for r in lib.cat.conn.execute(f"SELECT * FROM {t}")) for t in names}


def test_notices_never_change_anything(lib: Lib, tmp_path: Path) -> None:
    expected = _many_states(lib, tmp_path)
    assert_in_temp(tmp_path)
    before_disk, before_db = disk(tmp_path), tables(lib)
    total = lib.cat.conn.total_changes

    assert notes(lib) == expected

    assert disk(tmp_path) == before_disk
    assert tables(lib) == before_db
    assert lib.cat.conn.total_changes == total


def test_notices_order_is_stable(lib: Lib, tmp_path: Path) -> None:
    expected = _many_states(lib, tmp_path)
    got = notes(lib)
    assert got == expected
    keys = [(n.batch_id, n.kind) for n in got]
    assert keys == sorted(
        keys,
        key=lambda k: (
            k[0],
            ["waiting", "name_taken", "all_back", "partly_back", "files_gone"].index(k[1]),
        ),
    )
    assert notes(lib) == got
