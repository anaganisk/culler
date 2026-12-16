from __future__ import annotations

import unicodedata

from culler.scan.pairing import group_folder, role_of


def photos(names: list[str]) -> list[list[str]]:
    return sorted(sorted(files) for files in group_folder(names).photos.values())


def test_roles() -> None:
    assert role_of("a.JPG") == "jpeg"
    assert role_of("a.cr3") == "raw"
    assert role_of("a.HEIC") == "heic"
    assert role_of("a.tif") == "image"
    assert role_of("a.CR3.xmp") == "xmp"
    assert role_of("a.mov") is None
    assert role_of("noext") is None
    assert role_of(".jpg") is None


def test_pair_ignores_case() -> None:
    assert photos(["IMG_1.JPG", "img_1.cr3", "IMG_2.jpg"]) == [
        ["IMG_1.JPG", "img_1.cr3"],
        ["IMG_2.jpg"],
    ]


def test_pair_ignores_unicode_normalisation() -> None:
    nfc = unicodedata.normalize("NFC", "Café.jpg")
    nfd = unicodedata.normalize("NFD", "Café.NEF")
    assert photos([nfc, nfd]) == [sorted([nfc, nfd])]


def test_ambiguous_stem_pairs_nothing() -> None:
    got = group_folder(["IMG.jpg", "IMG.JPG", "IMG.CR3", "IMG.xmp"])
    assert sorted(sorted(f) for f in got.photos.values()) == [["IMG.CR3"], ["IMG.JPG"], ["IMG.jpg"]]
    assert got.orphans == ["IMG.xmp"]


def test_jpeg_and_heic_same_stem_are_separate() -> None:
    assert photos(["IMG.jpg", "IMG.heic"]) == [["IMG.heic"], ["IMG.jpg"]]


def test_sidecar_styles() -> None:
    got = group_folder(["A.JPG", "A.CR3", "A.xmp", "B.JPG", "B.CR3", "B.CR3.xmp", "C.xmp"])
    assert sorted(sorted(f) for f in got.photos.values()) == [
        ["A.CR3", "A.JPG", "A.xmp"],
        ["B.CR3", "B.CR3.xmp", "B.JPG"],
    ]
    assert got.orphans == ["C.xmp"]


def test_full_name_sidecar_on_ambiguous_stem_follows_its_file() -> None:
    got = group_folder(["IMG.jpg", "IMG.heic", "IMG.heic.xmp"])
    assert ["IMG.heic", "IMG.heic.xmp"] in [sorted(f) for f in got.photos.values()]


def test_raw_only_and_sidecar() -> None:
    assert photos(["X.NEF", "X.xmp"]) == [["X.NEF", "X.xmp"]]
