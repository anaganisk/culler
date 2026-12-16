# Decisions

Newest at the bottom. Format: date, decision, why.

- **2026-12-16** Python engine and local web app (not a desktop toolkit). Fast iteration on the ML parts; the same app runs headless on a NAS later.
- **2026-12-16** RAW+JPEG pairs count as one photo, are analysed via the JPEG and always move together. The owner shoots RAW+JPEG only.
- **2026-12-16** GPU or CPU chosen automatically through ONNX Runtime providers, with fallback. Public release must cover Apple Silicon, NVIDIA, AMD and Intel.
- **2026-12-16** Culler may delete, but only through the three-step flow in `SAFETY.md`.
- **2026-12-16** Must handle large libraries: the owner's is 140 GB.
- **2026-12-16** Distinctive visual design required: no generic dashboard look.
- **2026-12-16** Ente has no public API; read via its official CLI export. Google Photos' API can't read a whole library or delete since 31 Mar 2025; use the Picker API or Takeout.
- **2026-12-16** Nothing is built without the maintainer's express approval per phase (`docs/CONTRIBUTING.md` §1).
- **2026-12-16** Design approved: **Friendly bento** (canvas artboards F and F2). Basecamp-like warmth and plain-spoken copy, laid out as a full-screen bento grid so no space is wasted. Explored and not chosen: contact sheet, light table, instrument, neo-brutalist, brutalist bento, roomy friendly (too much empty space), maximalist.
- **2026-12-16** Light theme is the default; dark follows the OS and has a toggle. Photos always sit on the same neutral grey mat in both themes.
- **2026-12-16** Blue = keep, orange = set aside (distinguishable with colour blindness, and always paired with words/shape). Culler's suggestion is "Our pick", styled as a hint, not a decision. Yellow is decorative only.
- **2026-12-16** User-facing words: "Set aside" instead of "reject", "Our pick" instead of "suggestion", "Holding area", "Put them back", "Send to Trash" (`DESIGN.md` §9).
- **2026-12-16** Nunito Sans, bundled with the app; no fonts fetched at runtime.
- **2026-12-16** Python ≥ 3.12, developed on 3.13. numpy 2.5 dropped 3.11; onnxruntime 1.32 doesn't list 3.15 yet. CI also tests 3.12.
- **2026-12-16** `mypy --strict` on `culler/` and `tests/`, in CI. Makes "type hints throughout" enforced.
- **2026-12-16** Build backend `uv_build` (no extra tool). Distribution name still open: `culler` is taken on PyPI; decide before Phase 11. Import name and CLI stay `culler`.
- **2026-12-16** Fixture RAWs are opaque fake files (pairing and moving only). Decoding RAW previews gets a real fixture in Phase 2.
- **2026-12-16** The fixture's quick-hash trap guarantees identical first and last 64 KiB, so Phase 2's quick hash must read at most 64 KiB at each end for the trap to bite.
- **2026-12-16** Pairing: by folder and stem, case- and NFC-insensitive. A photo holds at most one RAW and one other image; an ambiguous stem (`IMG.jpg` + `IMG.JPG`, or `IMG.jpg` + `IMG.heic`) pairs nothing and each file is its own photo. `IMG.xmp` goes to the photo with that stem, `IMG.CR3.xmp` to the photo holding `IMG.CR3`; anything else is an orphan sidecar (catalogued, no photo).
- **2026-12-16** The scan neither follows nor catalogues symlinks, Windows junctions or other reparse points, so they can never enter a removal plan.
- **2026-12-16** The scan skips hidden files and folders, Windows hidden/system folders, NAS and OS system folders (`@eaDir`, `#recycle`, `@Recycle`, `$RECYCLE.BIN`, …), and other apps' library packages (`.photoslibrary`, `.aplibrary`, `.lrdata`, …), so Culler can never offer to move files inside Apple Photos or Lightroom.
- **2026-12-16** A file is "missing" only if its folder was read successfully. An unreadable folder (unmounted share, permissions) leaves its files as they were and is reported as an error.
- **2026-12-16** Photos and files are never deleted from the catalog by a scan, only marked missing, so later decisions (keep, set aside, ratings) survive a file going away and coming back.
- **2026-12-16** Linux data folder honours `$XDG_DATA_HOME`. Tests always point `CULLER_HOME` at a temp folder.
- **2026-12-16** Benchmarks carry the `slow` marker, are off in the default `pytest` run, and run as a separate CI step (`pytest -m slow`).
- **2026-12-16** Analysis decodes at a 1024 px long edge; thumbnails 480 px; previews 2560 px made on demand and cached.
- **2026-12-16** Sharpness = mean of the 3 sharpest tiles of a 6×4 grid (the same grid as the "Show sharp areas" overlay); clipping = share of luma ≥ 250 / ≤ 5; noise = Immerkær's estimate on the flattest half of the frame; pHash = 64-bit DCT, stored signed in SQLite.
- **2026-12-16** A RAW+JPEG pair is measured through its JPEG; its RAW is hashed only. Quick hash = blake2b of size + first and last 64 KiB; full BLAKE2 only for quick-hash collisions (copy candidates).
- **2026-12-16** rawpy (LibRaw) is a required dependency so every install previews RAW-only photos; pillow-heif stays the optional `heic` extra; HEIC files without it stay queued and are counted, not marked as errors.
- **2026-12-16** RAW previews: embedded preview first; none, unsupported, or long edge < 640 px → half-size demosaic; LibRaw flip decides rotation when the preview carries no EXIF orientation.
- **2026-12-16** RAW capture time/camera come from the file header (TIFF-family, CR3, RAF; ≤ 512 KiB read) first; the preview's EXIF (including LibRaw-synthesised EXIF) only fills gaps, so formats without a header reader may get whole-second times and can join bursts.
- **2026-12-16** On Windows, RAWs at non-ASCII paths are opened by Python and handed to LibRaw as a file object (LibRaw's narrow-char open can't be trusted with unicode); costs an in-memory copy for those files only.
- **2026-12-16** Real RAW samples (raw.pixls.us, CC0) are never committed; scripts/fetch_raw_samples.py downloads them into the git-ignored .cache/raw-samples/ with sha256 checks; tests marked `raw_samples` run in a dedicated CI job with a cache.
