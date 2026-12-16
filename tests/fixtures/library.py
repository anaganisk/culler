"""Synthetic photo library generator.

`build_library(root)` writes a small, deterministic library into `root` (always a temp dir)
and returns a `Manifest`: the ground truth later phases assert against. Paths in the
manifest are relative to `root`, POSIX-style.

Nothing here may ever point at real photos.
"""

from __future__ import annotations

import json
import os
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

from tests.fixtures import images as im
from tests.fixtures.dng import make_dng
from tests.fixtures.xmp import xmp_sidecar

BASE_MTIME = 1_717_236_000  # 2024-06-01T10:00:00Z; each file gets BASE_MTIME + 60 * n

SKIP_DIRS = (
    ".hidden",
    "#recycle",
    "$RECYCLE.BIN",
    "System Volume Information",
    ".culler-holding/20240601-0001",
    "pairs/@eaDir/IMG_0001.JPG",  # Synology thumbnails live next to the photos
)


def os_path(p: Path) -> Path:
    """On Windows, use the extended-length form so paths over 260 characters work."""
    if os.name == "nt":
        s = str(p.absolute())
        if not s.startswith("\\\\?\\"):
            return Path("\\\\?\\" + s)
    return p


@dataclass
class FileEntry:
    kind: str  # jpeg | raw | xmp | corrupt | junk
    scene: int | None = None  # same scene id = same subject (lookalike ground truth)
    tags: list[str] = field(default_factory=list)


@dataclass
class Pair:
    jpeg: str
    raw: str


@dataclass
class Sidecar:
    xmp: str
    photo: str | None  # the JPEG (or RAW-only) of the photo it belongs to; None = orphan
    style: str  # "stem" (IMG.xmp) | "full-name" (IMG.CR3.xmp) | "orphan"


@dataclass
class CopySet:
    files: list[str]
    keeper: str | None  # None: no rule in docs/PLAN.md decides it yet


@dataclass
class QuickHashTrap:
    a: str
    b: str
    max_equal_chunk: int  # head and tail of this many bytes are identical


@dataclass
class Burst:
    camera: str
    frames: list[str]
    pick: str


@dataclass
class Soft:
    blurred: str
    sharp: str
    kind: str  # gaussian | motion
    strength: float


@dataclass
class Noisy:
    path: str
    sigma: float
    clean: str


@dataclass
class Manifest:
    root: str
    seed: int
    files: dict[str, FileEntry] = field(default_factory=dict)
    pairs: list[Pair] = field(default_factory=list)
    raw_only: list[str] = field(default_factory=list)
    sidecars: list[Sidecar] = field(default_factory=list)
    copy_sets: list[CopySet] = field(default_factory=list)
    quick_hash_trap: QuickHashTrap | None = None
    bursts: list[Burst] = field(default_factory=list)
    soft: list[Soft] = field(default_factory=list)
    blown: list[str] = field(default_factory=list)
    crushed: list[str] = field(default_factory=list)
    exposure_control: list[str] = field(default_factory=list)
    noisy: list[Noisy] = field(default_factory=list)
    lookalikes: list[list[str]] = field(default_factory=list)
    rotated: list[str] = field(default_factory=list)
    heic: list[str] = field(default_factory=list)
    no_exif: list[str] = field(default_factory=list)
    corrupt: list[str] = field(default_factory=list)
    unicode_nfc: list[str] = field(default_factory=list)
    unicode_nfd: list[str] = field(default_factory=list)
    long_path: str | None = None
    skip_dirs: list[str] = field(default_factory=list)
    skip_files: list[str] = field(default_factory=list)
    symlinks_supported: bool = False
    symlinks: list[str] = field(default_factory=list)
    outside_dir: str | None = None  # absolute; a symlink points here, outside the library
    case_clash: list[str] | None = None  # None on case-insensitive file systems

    def path(self, rel: str) -> Path:
        return Path(self.root).joinpath(*rel.split("/"))

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)


class _Writer:
    def __init__(self, root: Path, manifest: Manifest) -> None:
        self.root = root
        self.m = manifest
        self.n = 0

    def put(self, rel: str, data: bytes, entry: FileEntry) -> str:
        target = os_path(self.root.joinpath(*rel.split("/")))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        t = BASE_MTIME + 60 * self.n
        os.utime(target, (t, t))
        self.n += 1
        self.m.files[rel] = entry
        return rel

    def jpeg(
        self,
        rel: str,
        img: im.RGB,
        scene: int,
        exif: im.Exif | None,
        *tags: str,
        quality: int = 90,
    ) -> str:
        return self.put(
            rel,
            im.encode_jpeg(img, quality=quality, exif=exif),
            FileEntry("jpeg", scene, list(tags)),
        )

    def raw(self, rel: str, seed: int, scene: int | None) -> str:
        ext = rel.rsplit(".", 1)[1]
        return self.put(rel, im.fake_raw(ext, seed), FileEntry("raw", scene, ["fake-raw"]))

    def dng(
        self,
        rel: str,
        seed: int,
        scene: int,
        exif: im.Exif,
        *,
        preview: bool = True,
        orientation: int = 1,
    ) -> str:
        """A real, decodable DNG of `im.scene(seed)`."""
        data = make_dng(seed=seed, exif=exif, preview=preview, orientation=orientation)
        return self.put(rel, data, FileEntry("raw", scene, ["dng"]))

    def xmp(self, rel: str, rating: int) -> str:
        return self.put(rel, xmp_sidecar(rating).encode("utf-8"), FileEntry("xmp"))


def _taken(day: str, sec: int) -> str:
    return f"{day} 10:{sec // 60:02d}:{sec % 60:02d}"


def build_library(root: Path, seed: int = 0) -> Manifest:
    root.mkdir(parents=True, exist_ok=True)
    m = Manifest(root=str(root), seed=seed)
    w = _Writer(root, m)
    scene_no = 0

    def new_scene(width: int = 600, height: int = 400) -> tuple[int, im.RGB]:
        nonlocal scene_no
        scene_no += 1
        return scene_no, im.scene(seed * 1000 + scene_no, width, height)

    # Bursts: 10 fps, one clearly sharpest frame each.
    bursts = [
        ("bursts/fuji", "FUJIFILM", "X-T5", "DSCF1{:03d}", 3, 1, "RAF", "2024:06:01", 0),
        ("bursts/canon", "Canon", "EOS R6", "IMG_2{:03d}", 5, 3, None, "2024:06:01", 120),
        ("bursts/sony", "SONY", "ILCE-7M4", "DSC03{:03d}", 7, 5, None, "2024:06:01", 240),
        # Same second, two cameras, interleaved sub-seconds: must stay two bursts.
        (
            "bursts/two cameras",
            "NIKON CORPORATION",
            "NIKON Z 6",
            "DSC_4{:03d}",
            3,
            0,
            None,
            "2024:06:02",
            0,
        ),
        (
            "bursts/two cameras",
            "Apple",
            "iPhone 15 Pro",
            "IMG_5{:03d}",
            3,
            2,
            None,
            "2024:06:02",
            0,
        ),
    ]
    blur_steps = (0.9, 1.3, 1.7, 2.1, 2.5, 2.9)
    for b_index, (folder, make, model, pattern, count, pick, raw_ext, day, sec) in enumerate(
        bursts
    ):
        sid, base = new_scene()
        frames: list[str] = []
        offset_ms = 50 if model == "iPhone 15 Pro" else 0
        for i in range(count):
            img = im.shift(base, 3 * i, i % 2)
            if i != pick:
                img = im.gaussian_blur(img, blur_steps[abs(i - pick) - 1 + (b_index % 2)])
            ms = i * 100 + offset_ms
            exif = im.Exif(make, model, _taken(day, sec + ms // 1000), subsec=f"{ms % 1000:03d}")
            name = pattern.format(i + 1)
            rel = w.jpeg(f"{folder}/{name}.JPG", img, sid, exif, "burst")
            frames.append(rel)
            if raw_ext:
                raw = w.raw(f"{folder}/{name}.{raw_ext}", seed * 7919 + scene_no * 10 + i, sid)
                m.pairs.append(Pair(rel, raw))
        m.bursts.append(Burst(f"{make} {model}", frames, frames[pick]))

    cam = ("OLYMPUS CORPORATION", "E-M10MarkIII")

    # Soft: each blurred frame has a sharp twin of the same scene.
    for i, (kind, strength) in enumerate(
        (("gaussian", 1.5), ("gaussian", 3.0), ("gaussian", 6.0), ("motion", 9.0))
    ):
        sid, base = new_scene()
        exif = im.Exif(*cam, _taken("2024:06:03", i * 10))
        sharp = w.jpeg(f"soft/sharp {i + 1}.jpg", base, sid, exif, "sharp")
        blurred_img = (
            im.gaussian_blur(base, strength)
            if kind == "gaussian"
            else im.motion_blur(base, int(strength))
        )
        blurred = w.jpeg(f"soft/soft {i + 1}.jpg", blurred_img, sid, exif, "soft")
        m.soft.append(Soft(blurred, sharp, kind, strength))

    # Exposure.
    for name, fn, bucket in (
        ("blown", im.blow_highlights, m.blown),
        ("crushed", im.crush_shadows, m.crushed),
        ("normal", None, m.exposure_control),
    ):
        sid, base = new_scene()
        img = fn(base) if fn else base
        bucket.append(
            w.jpeg(f"exposure/{name}.jpg", img, sid, im.Exif(*cam, _taken("2024:06:04", 0)), name)
        )

    # Noise: same scene at rising ISO.
    sid, base = new_scene()
    clean = w.jpeg(
        "noise/iso 200.jpg", base, sid, im.Exif(*cam, _taken("2024:06:05", 0)), "clean", quality=95
    )
    for iso, sigma in ((3200, 10.0), (12800, 25.0), (51200, 45.0)):
        noisy = im.add_noise(base, sigma, seed + iso)
        rel = w.jpeg(
            f"noise/iso {iso}.jpg",
            noisy,
            sid,
            im.Exif(*cam, _taken("2024:06:05", iso // 100)),
            "noisy",
            quality=95,
        )
        m.noisy.append(Noisy(rel, sigma, clean))

    # Copies. Set A: keeper hints (RAW partner + sidecar). Set B: no hints, different mtimes.
    sid, base = new_scene(1200, 800)
    exif = im.Exif("Canon", "EOS R5", _taken("2024:06:06", 0))
    data = im.encode_jpeg(base, quality=92, exif=exif)
    a_files = [
        w.put("copies/2024 trip/IMG_3001.JPG", data, FileEntry("jpeg", sid, ["copy"])),
        w.put("copies/backup/IMG_3001.JPG", data, FileEntry("jpeg", sid, ["copy"])),
        w.put("copies/backup old/IMG_3001 (1).JPG", data, FileEntry("jpeg", sid, ["copy"])),
    ]
    raw = w.raw("copies/2024 trip/IMG_3001.CR3", seed + 3001, sid)
    m.pairs.append(Pair(a_files[0], raw))
    xmp = w.xmp("copies/2024 trip/IMG_3001.xmp", 3)
    m.sidecars.append(Sidecar(xmp, a_files[0], "stem"))
    m.copy_sets.append(CopySet(a_files, keeper=a_files[0]))

    sid, base = new_scene()
    data = im.encode_jpeg(base, exif=im.Exif("Google", "Pixel 8", _taken("2024:06:06", 30)))
    b_files = [
        w.put("copies/phone/PXL_3002.jpg", data, FileEntry("jpeg", sid, ["copy"])),
        w.put("copies/phone backup/PXL_3002.jpg", data, FileEntry("jpeg", sid, ["copy"])),
    ]
    m.copy_sets.append(CopySet(b_files, keeper=None))

    # Quick-hash trap: same size, same head and tail, one byte differs in the middle.
    sid, base = new_scene(1200, 800)
    data = im.encode_jpeg(
        base, quality=95, exif=im.Exif("Canon", "EOS R5", _taken("2024:06:06", 60))
    )
    mid = len(data) // 2
    while data[mid] == 0xFF or data[mid - 1] == 0xFF or (data[mid] ^ 0x01) == 0xFF:
        mid += 1
    edited = data[:mid] + bytes([data[mid] ^ 0x01]) + data[mid + 1 :]
    ta = w.put("copies/trap/IMG_3003.JPG", data, FileEntry("jpeg", sid, ["quick-hash-trap"]))
    tb = w.put(
        "copies/trap/IMG_3003 edited.JPG", edited, FileEntry("jpeg", sid, ["quick-hash-trap"])
    )
    m.quick_hash_trap = QuickHashTrap(ta, tb, min(mid, len(data) - mid - 1))

    # Lookalikes months apart (not a burst), plus a different-scene control.
    sid, base = new_scene(1200, 800)
    big = w.jpeg(
        "lookalikes/2023-05/park.jpg",
        base,
        sid,
        im.Exif(*cam, "2023:05:14 16:20:00"),
        "lookalike",
        quality=92,
    )
    small = w.jpeg(
        "lookalikes/2023-11/park small.jpg",
        im.resize(base, 600, 400),
        sid,
        im.Exif(*cam, "2023:11:02 09:05:00"),
        "lookalike",
        quality=70,
    )
    m.lookalikes.append([big, small])
    sid, base = new_scene()
    w.jpeg(
        "lookalikes/2023-11/lake.jpg", base, sid, im.Exif(*cam, "2023:11:02 09:06:00"), "control"
    )

    # RAW+JPEG pairing.
    pair_specs = (
        ("IMG_0001.JPG", "img_0001.cr3"),  # case mismatch
        ("DSC_0002.JPG", "DSC_0002.NEF"),
        ("_DSC0003.jpg", "_DSC0003.ARW"),
        ("DSCF0004.JPG", "DSCF0004.RAF"),
        ("PXL_0005.jpg", "PXL_0005.dng"),
    )
    for i, (jpg_name, raw_name) in enumerate(pair_specs):
        sid, base = new_scene()
        j = w.jpeg(f"pairs/{jpg_name}", base, sid, im.Exif(*cam, _taken("2024:06:07", i)), "paired")
        r = w.raw(f"pairs/{raw_name}", seed + 100 + i, sid)
        m.pairs.append(Pair(j, r))
    # RAW-only photos are real DNGs: previewed and measured from the RAW itself.
    sid, _ = new_scene()
    leica = im.Exif("Leica Camera AG", "LEICA Q2", _taken("2024:06:13", 0), subsec="250")
    m.raw_only.append(w.dng("pairs/IMG_0006.DNG", seed * 1000 + sid, sid, leica))
    sid, base = new_scene()
    jpeg_only = w.jpeg(
        "pairs/IMG_0007.JPG", base, sid, im.Exif(*cam, _taken("2024:06:07", 7)), "jpeg-only"
    )
    m.skip_files.append(
        w.put(
            "pairs/._IMG_0001.JPG",
            b"\x00\x05\x16\x07" + bytes(4092),
            FileEntry("junk", None, ["appledouble"]),
        )
    )

    sid, _ = new_scene()
    pentax = im.Exif("RICOH IMAGING COMPANY, LTD.", "PENTAX K-3 Mark III", _taken("2024:06:14", 0))
    m.raw_only.append(w.dng("raw/no preview.DNG", seed * 1000 + sid, sid, pentax, preview=False))
    sid, _ = new_scene()
    pentax = im.Exif("RICOH IMAGING COMPANY, LTD.", "PENTAX K-3 Mark III", _taken("2024:06:15", 0))
    rotated = unicodedata.normalize("NFC", "raw/Café 写真/rotated.DNG")  # a non-ASCII folder
    m.raw_only.append(w.dng(rotated, seed * 1000 + sid, sid, pentax, orientation=6))

    # Sidecars.
    for n, styles in ((10, ("stem",)), (11, ("full-name",)), (12, ("stem", "full-name"))):
        sid, base = new_scene()
        j = w.jpeg(
            f"sidecars/IMG_00{n}.JPG", base, sid, im.Exif(*cam, _taken("2024:06:08", n)), "sidecar"
        )
        r = w.raw(f"sidecars/IMG_00{n}.CR3", seed + 200 + n, sid)
        m.pairs.append(Pair(j, r))
        for style in styles:
            name = f"IMG_00{n}.xmp" if style == "stem" else f"IMG_00{n}.CR3.xmp"
            m.sidecars.append(Sidecar(w.xmp(f"sidecars/{name}", n % 6), j, style))
    m.sidecars.append(Sidecar(w.xmp("sidecars/IMG_0099.xmp", 1), None, "orphan"))

    # HEIC (iPhone), written with pillow-heif.
    sid, base = new_scene()
    m.heic.append(
        w.put(
            "heic/IMG_6001.HEIC",
            im.encode_heic(base, im.Exif("Apple", "iPhone 15 Pro", _taken("2024:06:12", 0))),
            FileEntry("heic", sid, ["heic"]),
        )
    )

    # EXIF edge cases.
    sid, base = new_scene()
    m.rotated.append(
        w.jpeg(
            "exif/rotated.jpg",
            base,
            sid,
            im.Exif(*cam, _taken("2024:06:09", 0), orientation=6),
            "rotated",
        )
    )
    sid, base = new_scene()
    m.no_exif.append(w.jpeg("exif/no exif.jpg", base, sid, None, "no-exif"))

    # Awkward paths.
    def plain(rel: str, *tags: str) -> str:
        sid, base = new_scene()
        return w.jpeg(rel, base, sid, im.Exif(*cam, _taken("2024:06:10", scene_no)), *tags)

    plain("paths/with spaces/My Photo 01.jpg", "spaces")
    nfc = unicodedata.normalize("NFC", "paths/Café/Jalapeño.jpg")
    nfd = unicodedata.normalize("NFD", "paths/crème brûlée.jpg")
    m.unicode_nfc.append(plain(nfc, "unicode-nfc"))
    m.unicode_nfd.append(plain(nfd, "unicode-nfd"))
    plain("paths/\U0001f305 sunrise.jpg", "emoji")
    deep = "/".join(f"a rather long folder name {i:02d}" for i in range(12))
    m.long_path = plain(f"paths/deep/{deep}/deep photo.jpg", "long-path")

    # Corrupt files.
    sid, base = new_scene()
    whole = im.encode_jpeg(base, exif=im.Exif(*cam, _taken("2024:06:11", 0)))
    m.corrupt += [
        w.put(
            "corrupt/truncated.jpg",
            whole[: len(whole) // 2],
            FileEntry("corrupt", sid, ["truncated"]),
        ),
        w.put("corrupt/empty.jpg", b"", FileEntry("corrupt", None, ["empty"])),
        w.put(
            "corrupt/not a photo.jpg",
            b"This is a text file, not a photo.\n",
            FileEntry("corrupt", None, ["text"]),
        ),
    ]

    # Folders a scan must skip; each holds a real photo so a scanner that doesn't skip finds it.
    for d in SKIP_DIRS:
        plain(f"{d}/should not be scanned.jpg", "in-skip-dir")
        m.skip_dirs.append(d)

    # Symlinks (the scanner must not follow them).
    # Windows without the privilege: recorded as unsupported.
    outside = root.parent / f"{root.name}-outside"
    outside.mkdir(exist_ok=True)
    sid, base = new_scene()
    (outside / "elsewhere.jpg").write_bytes(im.encode_jpeg(base))
    m.outside_dir = str(outside)
    links = root / "links"
    links.mkdir(exist_ok=True)
    link_specs = (
        ("folder", Path("..", "bursts", "fuji"), True),
        ("loop", Path(".."), True),
        ("photo.jpg", Path("..", *jpeg_only.split("/")), False),
        ("outside.jpg", outside / "elsewhere.jpg", False),
    )
    try:
        for name, target, is_dir in link_specs:
            (links / name).symlink_to(target, target_is_directory=is_dir)
            m.symlinks.append(f"links/{name}")
        m.symlinks_supported = True
    except OSError:
        m.symlinks = []
        m.symlinks_supported = False

    # Case clash: only possible on case-sensitive file systems.
    first = plain("case/clash.jpg", "case-clash")
    if (root / "case" / "CLASH.JPG").exists():
        m.case_clash = None
    else:
        m.case_clash = [first, plain("case/CLASH.JPG", "case-clash")]

    return m


def build_stub_library(
    root: Path, n: int, per_folder: int = 250, *, real_jpegs: bool = False
) -> Manifest:
    """About `n` tiny stub files for benchmarks.

    Mix per 10 photos: 6 JPEG-only, 3 RAW+JPEG pairs, 1 RAW+JPEG pair with a sidecar.
    With `real_jpegs`, each JPEG is a tiny decodable image made unique by trailing bytes
    (ignored by decoders); otherwise files hold a few placeholder bytes.
    """
    tiny = im.encode_jpeg(im.scene(1, 160, 128), quality=80) if real_jpegs else b""
    root.mkdir(parents=True, exist_ok=True)
    m = Manifest(root=str(root), seed=0)
    i = 0
    while len(m.files) < n:
        folder = root / "stub" / f"folder {i // per_folder:04d}"
        folder.mkdir(parents=True, exist_ok=True)
        rel = f"stub/{folder.name}"
        jpeg = f"{rel}/IMG_{i:06d}.JPG"
        data = tiny + i.to_bytes(4, "little") if real_jpegs else b"stub jpeg"
        (folder / f"IMG_{i:06d}.JPG").write_bytes(data)
        m.files[jpeg] = FileEntry("jpeg")
        if i % 10 >= 6:
            raw = f"{rel}/IMG_{i:06d}.CR3"
            (folder / f"IMG_{i:06d}.CR3").write_bytes(b"stub raw")
            m.files[raw] = FileEntry("raw")
            m.pairs.append(Pair(jpeg, raw))
        if i % 10 == 9:
            xmp = f"{rel}/IMG_{i:06d}.xmp"
            (folder / f"IMG_{i:06d}.xmp").write_bytes(b"<x:xmpmeta/>")
            m.files[xmp] = FileEntry("xmp")
            m.sidecars.append(Sidecar(xmp, jpeg, "stem"))
        i += 1
    return m
