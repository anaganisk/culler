# Contributing to Culler

Culler is a local-first photo culling app: point it at a folder (later Ente, Google Photos, Immich) and it finds exact copies, near-duplicates, bursts and soft shots on the device, suggests the best frame and helps you remove the rest safely. Python engine, local web UI, for macOS, Windows and Linux.

Read these first:

- `docs/PLAN.md`: phases, scope and acceptance criteria
- `docs/SAFETY.md`: rules for touching user files (non-negotiable)
- `docs/DESIGN.md`: the approved visual design (Friendly bento), with tokens in `docs/design/tokens.css`
- `docs/DECISIONS.md`: decisions so far, and why

## 1. How work is done

- One phase at a time, in the order in `docs/PLAN.md`. Each phase starts with a short plan that the maintainer approves.
- Tests come with the code, in the same change. Safety code (`docs/SAFETY.md`) gets its tests before the implementation.
- When a task is done: tick the checklist in `docs/PLAN.md` and add any decision to `docs/DECISIONS.md`.

## 2. Stack and conventions

- Python ≥ 3.12 (develop on 3.13), managed with `uv`. `ruff` for lint and format, `pytest` for tests, type hints throughout, checked by `mypy --strict`.
- Engine and UI are separate: `culler/` (engine, no web imports) and `culler/server/` + `culler/web/` (FastAPI on 127.0.0.1, static UI with no build step).
- Cross-platform only: `pathlib` everywhere, no shell-outs for core work, nothing POSIX-only. Test paths with spaces, unicode and Windows drive letters.
- Lookalike detection runs on ONNX Runtime with automatic provider choice (CUDA → MIGraphX → DirectML → Core ML → OpenVINO → CPU), a warm-up test per provider, and CPU fallback.
- No network calls except an explicit, user-consented model download. No telemetry.
- Big libraries are normal (hundreds of GB of RAW+JPEG). Anything O(n²), any full-file read, or anything that loads every photo into memory needs a reason and a benchmark.
- Dependencies: discuss before adding one. Prefer the standard library, numpy, OpenCV, Pillow, rawpy.

## 3. Design rules

- The UI follows `docs/DESIGN.md` exactly. Colours, type, radii and spacing come only from `docs/design/tokens.css`: no hard-coded hex values or font sizes in components.
- Use the words in `docs/DESIGN.md` §9 everywhere: UI, API messages, docs, code comments the user sees ("Keep", "Set aside", "Our pick", "Holding area"). Internal code names may differ (`flag = -1`); user-facing text may not.
- A screen or component the design doesn't cover gets a sketch, agreed before it is built.
- UI changes come with screenshots of every changed screen, light and dark, at 1440 and 1024 px wide, with keyboard focus visible.

## 4. Testing rules

- Tests use synthetic libraries generated in temp folders (`tests/fixtures/`). Never point tests, scripts or the app at real photo folders.
- Any test that moves or deletes files runs only inside a temp directory and asserts that it did.
- CI matrix: macOS (arm64), Windows, Ubuntu.
