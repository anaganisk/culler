from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from culler.scan.walk import skip_dir, walk


@pytest.mark.parametrize(
    "name",
    [
        ".hidden",
        ".culler-holding",
        "@eaDir",
        "#recycle",
        "$RECYCLE.BIN",
        "System Volume Information",
        "Photos Library.photoslibrary",
        "Lightroom Catalog Previews.lrdata",
        "@recycle",
    ],
)
def test_skipped_dirs(name: str) -> None:
    assert skip_dir(name)


@pytest.mark.parametrize("name", ["2024", "My Photos", "Café", "recycle", "eaDir"])
def test_normal_dirs(name: str) -> None:
    assert not skip_dir(name)


def test_windows_hidden_or_system_attribute() -> None:
    assert skip_dir("Folder", win_attrs=2)
    assert skip_dir("Folder", win_attrs=4)
    assert not skip_dir("Folder", win_attrs=0x10)


def test_only_photo_files_are_listed(tmp_path: Path) -> None:
    for name in ("a.jpg", "a.CR3", "a.xmp", "clip.mov", "notes.txt", ".DS_Store", "._a.jpg"):
        (tmp_path / name).write_bytes(b"x")
    assert sorted(f.name for f in walk(tmp_path).files) == ["a.CR3", "a.jpg", "a.xmp"]


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user",
)
def test_unreadable_folder_is_reported_not_fatal(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "a.jpg").write_bytes(b"x")
    (tmp_path / "b.jpg").write_bytes(b"x")
    locked.chmod(0)
    try:
        result = walk(tmp_path)
    finally:
        locked.chmod(0o755)
    assert [f.name for f in result.files] == ["b.jpg"]
    assert result.unreadable_dirs == ["locked"]
