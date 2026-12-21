# Culler: build plan

Each phase starts only after the user approves it (see `docs/CONTRIBUTING.md` §1). Tick boxes as criteria are met.

## Product in one paragraph

Culler takes any photo folder and helps amateurs and professionals cut it down: it stacks bursts and lookalikes, finds byte-identical copies, flags missed focus and closed eyes, suggests the best frame in each stack, and lets the user keep, reject and rate with the keyboard. Removal is always reviewed, re-checked and undoable. Everything runs locally, on the GPU when there is one. Connectors for Ente, Google Photos and Immich come after the local core.

## Users

- **Amateur:** "clean up my phone and camera dump." Wants one summary ("1,240 copies, 310 soft, 85 closed eyes"), sensible defaults, one confirm.
- **Professional:** "cull 2,000 frames from a wedding tonight." Wants speed, keyboard flow, a side-by-side compare, trustworthy picks, XMP for Lightroom/Capture One/darktable.

## Architecture

```
culler/
  catalog/     SQLite (WAL) schema, migrations, queries
  scan/        folder walk, RAW+JPEG pairing, sidecars, incremental updates
  analyze/     decode (DCT-scaled JPEG, embedded RAW previews), hashes, pHash,
               sharpness, exposure, noise, faces/eyes, worker pool
  ai/          ONNX Runtime provider selection, model registry and download, embeddings
  group/       exact copies, near duplicates, bursts, scoring, suggested pick
  safety/      removal plans, holding area, restore, trash (docs/SAFETY.md)
  sidecar/     XMP read/write
  sources/     Source/Sink interface; local folder first, then Ente, Google Photos, Immich
  server/      FastAPI API (localhost only, per-launch token)
  web/         UI per docs/DESIGN.md
  cli.py       `culler`, `culler doctor`, `culler add PATH`
tests/
```

Data folder: macOS `~/Library/Application Support/Culler`, Windows `%LOCALAPPDATA%\Culler`, Linux `~/.local/share/culler`; `CULLER_HOME` overrides.

## Phases

### Phase 0: Scaffold
- [x] `uv` project, package layout above, `ruff`, `pytest`, pre-commit
- [x] CI on macOS arm64, Windows, Ubuntu (first fully green run: 50599694806 on `a855d73`, 2026-12-20)
- [x] Synthetic library generator in `tests/fixtures/`: JPEG with EXIF (incl. SubSecTime), fake RAW partners, bursts, blurred frames, blown exposures, exact copies, sidecars, unicode/space paths
- **Done when:** `uv run pytest` passes on all three CI runners.

### Phase 1: Catalog and scanning
- [x] Schema plus migrations; one connection per thread; write lock
- [x] Walk with `os.scandir`, skip hidden/system/NAS folders and the holding area
- [x] RAW+JPEG pairing by folder and stem (case-insensitive); sidecars `IMG.xmp` and `IMG.CR3.xmp` attach
- [x] Incremental: unchanged files (size and mtime) are skipped; changed ones re-queued; vanished ones marked missing
- **Done when:** re-scanning an unchanged 20k-file fixture takes < 5 s and touches no photo data.

### Phase 2: Analysis
- [x] Decode at reduced size (PIL draft for JPEG, embedded preview for RAW-only, `pillow-heif` optional)
- [x] Quick hash (size + head + tail); full BLAKE2 only for candidates
- [x] pHash; tiled Laplacian sharpness (mean of sharpest tiles); highlight and shadow clipping; noise estimate
- [x] Thumbnails (480 px) and on-demand previews (2560 px) in the cache
- [x] Process pool sized to cores, bounded queue, resumable, corrupt files recorded instead of crashing
- **Done when:** fixture metrics match expectations (blurred < sharp, blown frames flagged) and memory stays flat on 20k items.

### Phase 3: Stacks and picks
- [x] Exact-copy sets (confirmed by full hash) with a recommended keeper (has RAW partner > has sidecars > oldest)
- [x] Near duplicates anywhere in time (pHash, later embeddings); bursts by capture time + camera + similarity
- [x] Union of the above into stacks; per-stack scoring (sharpness, exposure, resolution, noise); suggested pick
- [x] Chunked similarity so memory stays bounded
- **Done when:** fixture stacks match ground truth; 20k photos group in < 15 s on a laptop. (Met: 20k group in 0.33 s, 20k lookalike search 0.16 s.)
- [x] **Open before release:** metric definitions changed (sharpness is now noise-corrected, see `docs/DECISIONS.md`), so catalogs analysed before that change needed re-analysis. (Done 2026-12-20: `ANALYZER_VERSION` in `culler/analyze/metrics.py`, now 2, is saved with every photo's measures (migration 8; older rows read 1). The next analysis measures each photo saved with an older number once more; marks and stars stay, and the piles are made again.)

### Phase 4: Safe removal (tests first)
- [x] Everything in `docs/SAFETY.md`, with a test per rule written before the code
- **Done when:** every rule has a failing-then-passing test, including the adversarial ones. (Met: `docs/SAFETY_TESTS.md` maps each rule to its tests. The local-server rules were built in Phase 5, with their tests; the cloud rule is Phase 10, with no code yet. XMP sidecar writing doesn't exist yet, so it has no test.)

### Phase 5: Local server
- [x] FastAPI on 127.0.0.1; Host-header check; per-launch token on every change
- [x] Endpoints: status, libraries, folder browser, items, stacks, mark, accept suggestions, plan/execute, holding, restore, empty, preferences
- [x] Background job runner with progress and stop
- **Done when:** API tests cover each endpoint; a request without the token or with a foreign Host is refused. (Met on macOS: the API is complete, with no screens yet, only a plain page at `/`. `tests/test_server_e2e.py` drives a real `culler` from adding a folder to Put them back. Not verified: nothing has run on Windows or Linux, only type checks, because CI has never run.)
- **Open:** questions and known limits are at the end of `docs/DECISIONS.md`.

### Phase 6: Interface (Friendly bento)
Split into reviewable steps; each needs its own approval.
- [x] 6a. Shell: `tokens.css` wired in, bundled Nunito Sans, light/dark (OS default + toggle), top bar, 12-column bento grid with the three breakpoints, toast, dialog. First run, the analysing screen and Home came with it. Screenshots approved by the user 2026-12-18; merged.
- [x] 6b. Bursts screen exactly as the reference layout in `docs/DESIGN.md` §6, including "Show sharp areas", progress hill and Up next. Screenshots approved by the user 2026-12-18; merged.
- [x] 6c-1. Copies and Every photo, per `docs/DESIGN.md` §8, with paged loading (pages of 120). Screenshots approved by the user 2026-12-18; merged.
- [x] 6c-2 with 6f. Holding area (list batches, Put them back) together with the removal dialogs as specified in `docs/SAFETY.md`, worded per `docs/DESIGN.md` §9. Screenshots approved by the user 2026-12-18; merged.
- [x] 6c-3. Soft and Keepers (soft rule B: MISS 0.4, ALONE_FLOOR 3.0, LOST 0.05). Screenshots approved by the user 2026-12-19; merged.
- [x] 6d. Full screen and compare (1–4 photos, synced 100% zoom and pan). Screenshots approved by the user 2026-12-19; merged.
- [x] 6e. Keyboard: P, X, U, 1–5, A, Space, C, S, arrows; live-region announcements; stars (0–5) and the Stars filter. Screenshots approved by the user 2026-12-20; merged.
- [x] 6f. Removal dialogs: built with 6c-2 above; merged 2026-12-18.
- [x] Paged loading for 50k+ items (done in 6c-1); reduced motion respected
- **Done when:** the user signs off on screenshots of every screen, light and dark, at 1440 and 1024 px.

### Phase 7: AI similarity
- [x] Opt-in: the user approves a one-time model download (DINOv2-small, ONNX; chosen over CLIP ViT-B/32 on 2026-12-20, see DECISIONS) (7b, merged 2026-12-20: `culler model download` and `/api/ai`)
- [x] Provider auto-selection and CPU fallback; `culler doctor` reports what was chosen and why (7a, merged 2026-12-20; checked on real models in 7f)
- [x] Embeddings computed from cached thumbnails (7c, merged 2026-12-20: one spawned process per update; Core ML 122.8 photos/s on an M3)
- [x] pip extras: `cpu`, `cuda`, `directml`, `openvino`; ROCm documented (7a, 2026-12-20: AMD through MIGraphX only, see DECISIONS)
- [x] Lookalikes grouped with the vectors (burst help, veto) (7d, merged 2026-12-20)
- [x] Lookalike model on Home: consent, download, where it runs, Remove; a crashing accelerator is remembered and skipped (7e, merged 2026-12-21)
- **Done when:** verified on real hardware for each platform the user can test (Apple Silicon at least).

### Phase 8: XMP and pro workflow
- [ ] Opt-in XMP sidecars: rating, label, reject (-1); edit existing sidecars in place without losing other fields
- [ ] Import existing ratings from XMP on scan
- **Done when:** Lightroom Classic and darktable read the ratings back.

### Phase 9: Better judgement
- [ ] Face detection, eyes-closed and face-focus checks
- [ ] Aesthetic score
- [ ] Learn the user's taste from keep/reject decisions (small local model over the features)
- **Done when:** on a labelled shoot from the user, suggested picks match the user's picks more often than sharpness alone.

### Phase 10: Connectors
- [ ] `Source`/`Sink` interface (list, thumbnail, original, metadata; optional rate, album, delete)
- [ ] Ente: via the official CLI's incremental export into a local cache. Read-only first. Write-back (delete/album) is a separate design to approve
- [ ] Google Photos: Picker API selections or a Takeout import. The API can't read the whole library or delete, so deletions stay manual (export a list)
- [ ] Immich (full API) as the first source with write-back
- **Done when:** each source's limits are shown honestly in the UI.

### Phase 11: Release
- [ ] `pipx install culler`; standalone builds (macOS .app, Windows .exe) — tool to be decided then
- [ ] Docker image for NAS (headless, web UI)
- [ ] Licence notices for bundled fonts (Nunito Sans, OFL)
- [ ] Docs, licence, signed builds

## Out of scope until approved
Editing photos, cloud sync of the catalog, accounts, video culling, mobile apps.
