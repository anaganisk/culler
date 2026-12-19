from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest

from culler.catalog import flags
from culler.scan.pairing import group_folder, role_of
from tests import held_library
from tests.held_library import HeldLibrary

small = held_library.small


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


# --- Stars when pairing joins files (K2) ------------------------------------------------------


def rate(small: HeldLibrary, rel: str, rating: int) -> None:
    with small.cat.write() as conn:
        conn.execute("UPDATE photos SET rating = ? WHERE id = ?", (rating, small.photo(rel)))


def ratings(small: HeldLibrary) -> dict[str, int]:
    """The stars of every picture file on screen outside the Holding area."""
    return {
        rel: small.shown(photo).photo.rating
        for rel, photo in small.current().items()
        if not rel.endswith(".xmp")
    }


@pytest.mark.parametrize(
    ("given", "joined"), [((), 0), ((0,), 0), ((3, 5), 5), ((5, 3), 5), ((0, 2, 0), 2)]
)
def test_joined_rating_is_the_highest(given: tuple[int, ...], joined: int) -> None:
    assert flags.joined_rating(given) == joined
    assert flags.joined_rating(iter(given)) == joined


def test_a_rating_survives_joining(small: HeldLibrary, tmp_path: Path) -> None:
    """A RAW with 3 stars and a JPEG with 5 are one photo once the PNG of their stem is gone."""
    small.write("IMG.CR3", "IMG.jpg", "IMG.png")
    small.scan()
    rate(small, "IMG.CR3", 3)
    rate(small, "IMG.jpg", 5)
    rate(small, "IMG.png", 4)
    small.take_away(tmp_path, "IMG.png")
    small.scan()
    assert small.photo("IMG.CR3") == small.photo("IMG.jpg")
    assert ratings(small) == {"IMG.CR3": 5, "IMG.jpg": 5}
    small.scan()
    assert ratings(small) == {"IMG.CR3": 5, "IMG.jpg": 5}


def test_a_rated_raw_keeps_its_stars_when_its_jpeg_arrives(small: HeldLibrary) -> None:
    """The new file has none, so the RAW's are the highest."""
    small.write("IMG.CR3")
    small.scan()
    rate(small, "IMG.CR3", 4)
    small.write("IMG.jpg")
    small.scan()
    assert small.photo("IMG.CR3") == small.photo("IMG.jpg")
    assert ratings(small) == {"IMG.CR3": 4, "IMG.jpg": 4}


def test_a_file_that_came_back_changed_lends_no_rating(small: HeldLibrary, tmp_path: Path) -> None:
    """As it lends no Set aside: the stars were for the picture as it was."""
    small.write("a.jpg", "b.jpg")
    small.scan()
    rate(small, "a.jpg", 5)
    rate(small, "b.jpg", 5)
    for rel in ("a.jpg", "b.jpg"):
        small.path(rel).rename(tmp_path / rel)
    small.scan()
    (tmp_path / "a.jpg").rename(small.path("a.jpg"))
    small.write("b.jpg")  # another size and time
    assert small.scan().returned == 2
    assert ratings(small) == {"a.jpg": 5, "b.jpg": 0}
