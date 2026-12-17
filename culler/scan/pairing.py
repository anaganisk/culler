"""Which files make up one photo: RAW+JPEG pairs and their XMP sidecars, per folder.

Rules (docs/DECISIONS.md):
- Files pair by folder and stem, ignoring case and Unicode normalisation (NFC).
- A photo has at most one RAW and one other image. If a stem is ambiguous (IMG.jpg + IMG.JPG,
  or IMG.jpg + IMG.heic), nothing pairs: each file is its own photo.
- `IMG.xmp` belongs to the photo with stem IMG; `IMG.CR3.xmp` belongs to the photo holding
  IMG.CR3. A sidecar that matches nothing, or only an ambiguous stem, is an orphan.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

# Every RAW format LibRaw reads. `.tif`/`.tiff` stay images: decode() retries them as RAWs.
RAW_EXTS = frozenset(
    [
        ".3fr",
        ".ari",
        ".arq",
        ".arw",
        ".bay",
        ".cam",
        ".cap",
        ".cr2",
        ".cr3",
        ".crw",
        ".cs1",
        ".dcr",
        ".dng",
        ".erf",
        ".fff",
        ".gpr",
        ".iiq",
        ".k25",
        ".kdc",
        ".lri",
        ".mdc",
        ".mef",
        ".mfw",
        ".mos",
        ".mrw",
        ".nef",
        ".nrw",
        ".orf",
        ".ori",
        ".pef",
        ".raf",
        ".raw",
        ".rdc",
        ".rw2",
        ".rwl",
        ".rwz",
        ".sr2",
        ".srf",
        ".srw",
        ".sti",
        ".x3f",
    ]
)
JPEG_EXTS = frozenset({".jpg", ".jpeg", ".jpe"})
HEIC_EXTS = frozenset({".heic", ".heif", ".hif"})
IMAGE_EXTS = frozenset({".png", ".tif", ".tiff", ".webp", ".avif"})
XMP_EXT = ".xmp"


def role_of(name: str) -> str | None:
    """'jpeg' | 'heic' | 'image' | 'raw' | 'xmp', or None for files Culler ignores."""
    dot = name.rfind(".")
    if dot <= 0:
        return None
    ext = name[dot:].lower()
    if ext in JPEG_EXTS:
        return "jpeg"
    if ext in RAW_EXTS:
        return "raw"
    if ext in HEIC_EXTS:
        return "heic"
    if ext in IMAGE_EXTS:
        return "image"
    if ext == XMP_EXT:
        return "xmp"
    return None


def fold(name: str) -> str:
    """The same for names that differ only in upper and lower case or in Unicode form."""
    return unicodedata.normalize("NFC", name).casefold()


def _stem(name: str) -> str:
    return name[: name.rfind(".")]


def real_key(key: str) -> str:
    """The key that `group_folder` gave, without the mark of a name that is hidden
    (`culler/catalog/names.py`)."""
    end = key.find("\x00", 1)
    return key if end < 0 else key[:end]


def stem_of_key(key: str) -> str:
    """The folded stem of a photo's files, from its key."""
    key = real_key(key)
    return fold(_stem(key[1:])) if key.startswith("\x00") else key


@dataclass
class FolderPhotos:
    photos: dict[str, list[str]] = field(default_factory=dict)  # key -> file names
    orphans: list[str] = field(default_factory=list)  # sidecars with no photo


def group_folder(names: list[str]) -> FolderPhotos:
    """Group the file names of one folder into photos. Names must all have a role."""
    by_stem: dict[str, list[str]] = {}
    sidecars: list[str] = []
    for name in sorted(names):
        if role_of(name) == "xmp":
            sidecars.append(name)
        else:
            by_stem.setdefault(fold(_stem(name)), []).append(name)

    result = FolderPhotos()
    file_to_key: dict[str, str] = {}
    ambiguous: set[str] = set()
    for stem_key, files in by_stem.items():
        raws = [f for f in files if role_of(f) == "raw"]
        if len(raws) <= 1 and len(files) - len(raws) <= 1:
            result.photos[stem_key] = list(files)
            file_to_key.update((f, stem_key) for f in files)
        else:
            ambiguous.add(stem_key)
            for f in files:
                key = "\x00" + f  # the exact name: unique in its folder
                result.photos[key] = [f]
                file_to_key[f] = key

    lowered: dict[str, str | None] = {}
    for f in file_to_key:
        lowered[fold(f)] = None if fold(f) in lowered else f  # None: two names differ only in case
    for xmp in sidecars:
        target = _stem(xmp)
        target_key = fold(target)
        if target_key in result.photos and target_key not in ambiguous:
            result.photos[target_key].append(xmp)  # IMG.xmp
        elif role_of(target) not in (None, "xmp") and (match := lowered.get(target_key)):
            result.photos[file_to_key[match]].append(xmp)  # IMG.CR3.xmp
        else:
            result.orphans.append(xmp)
    return result
