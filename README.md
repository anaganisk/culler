<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/hero-dark.gif">
    <img src="docs/images/hero-light.gif" width="900" alt="Photos sort themselves: lookalikes stack, soft frames fade, one photo stays and becomes the Culler logo. Find your best shots. Clear out the rest, safely.">
  </picture>
</p>

<p align="center">
  <strong>Find your best shots. Clear out the rest, safely.</strong><br>
  A calm, friendly photo culling app that runs entirely on your own computer.
</p>

You came home with 2,000 frames from a wedding, a trip or a Saturday at the park. Somewhere in there are the forty you love. Culler helps you find them without spending your evening squinting at near-identical shots.

Point it at a folder, and Culler goes through every photo. It gathers bursts and lookalikes into piles, finds exact copies, spots the soft shots, and suggests the best frame in each pile. You make the calls. **Nothing is deleted until you say so.**

> **Early preview.** Culler works today on macOS, Windows and Linux, but it's young. Try it on a copy of a folder first, and [tell us](https://github.com/anaganisk/culler/issues) what feels wrong.

---

## What it does for you

**Bursts and lookalikes, sorted.** Ten shots of the same moment become one pile. Culler shows them side by side, explains its pick in plain words ("the sharpest of the three, with no blown highlights") and lets you keep it with one press.

**Copies, found.** The same photo saved in three folders, byte for byte? Culler finds every copy, tells you how much space they take, and suggests which one to keep, preferring the copy that still has its RAW file.

**Soft shots, caught.** Missed focus and camera shake are easy to miss on a small screen. Culler flags them and can show you exactly where each photo is sharp, so you can decide in a second.

**Your keepers, in one place.** Every photo you keep, from every screen, waits for you in Keepers, filterable by month and camera.

**A safety net you can trust.** What you set aside goes to a Holding area first. You can look through it, put photos back, and only send them to the Trash when you're sure.

<table>
  <tr>
    <td width="50%" align="center"><img src="docs/images/clip-bursts.gif" alt="A pile of lookalike shots with Our pick marked; one press keeps it and sets the rest aside, and the next pile arrives" width="100%"><br><em>Bursts: keep our pick, set the rest aside</em></td>
    <td width="50%" align="center"><img src="docs/images/clip-compare.gif" alt="Compare shows the pile's shots side by side, zoomed to 100%; one drag pans all four panels together to the same spot, so you can check the sharp detail" width="100%"><br><em>Compare: 100%, panning together</em></td>
  </tr>
  <tr>
    <td width="50%" align="center"><img src="docs/images/clip-soft.gif" alt="The Soft screen shows a photo with the caption &quot;Blurry, probably a miss&quot;, and one press sets it aside" width="100%"><br><em>Soft: a blurry shot, set aside</em></td>
    <td width="50%" align="center"><img src="docs/images/clip-holding.gif" alt="Moving photos to the Holding area by typing their number, then putting them all back with one button" width="100%"><br><em>Holding area: move, then put them back</em></td>
  </tr>
</table>

<p align="center"><sub>Demo photos from Pexels: <a href="docs/images/CREDITS.md">credits</a>.</sub></p>

<table>
  <tr>
    <td width="50%"><img src="docs/images/copies-dark.png" alt="The Copies screen in dark mode: three copies of the same photo in different folders, with Our pick on the one that has its RAW file"></td>
    <td width="50%"><img src="docs/images/keepers-dark.png" alt="The Keepers screen in dark mode: a grid of kept photos with a large preview and filters"></td>
  </tr>
  <tr>
    <td align="center"><em>Copies, in dark mode</em></td>
    <td align="center"><em>Keepers</em></td>
  </tr>
</table>

---

## Your photos are safe with Culler

Culler handles photos you can't replace, so it's careful by design.

- **Your photos stay on your computer.** Nothing is uploaded, ever. There's no account and no tracking. Culler connects to the internet only to download the model that finds lookalikes (about 89 MB), and only after you agree.
- **Looking never changes anything.** While Culler goes through a folder, it only reads.
- **Nothing is deleted until you say so.** Setting a photo aside only marks it.
- **Three steps, always.** Photos you set aside first move to a Holding area: a folder called `.culler-holding` inside your library. To move them, you type how many there are, so nothing happens by accident. Emptying the Holding area takes a second confirmation, and it sends the photos to your computer's Trash, not into thin air.
- **Put them back, any time.** Photos in the Holding area go back to exactly where they were with one button.
- **Keepers are protected.** A photo you've kept can't be moved, and Culler never moves the last photo of a burst.
- **It double-checks.** If a file changed since Culler last looked, it's skipped. Before a copy is moved, Culler confirms that the copy staying behind is still identical.

---

## Get started

Culler is currently installed with **uv**, a small free tool that takes care of everything else for you, including Python. You only need to do this once.

**1. Install uv.**

On a Mac or Linux, open **Terminal** and paste:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

On Windows, open **PowerShell** and paste:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then close the window and open a new one.

**2. Start Culler.**

```sh
uvx --from git+https://github.com/anaganisk/culler culler
```

The first start takes a minute while it downloads. After that, Culler opens in your web browser. It only runs on your computer, and the page isn't reachable from the internet.

**3. Choose a folder** and let Culler look through it. You can stop at any time and pick up where you left off.

<p align="center">
  <img src="docs/images/choose-folder.png" alt="Choosing a folder: a simple folder list, with the note that Culler only looks and never changes your photos" width="720">
</p>

To quit, close the browser tab and press <kbd>Ctrl</kbd>+<kbd>C</kbd> in the Terminal window.

> A one-click app for Mac and Windows is planned. Until then, the command above is the way in.

### Photos it understands

- **JPEG**, of course.
- **RAW files** from most cameras (Canon, Nikon, Sony, Fujifilm, Olympus, Panasonic, Pentax, Leica, Hasselblad and many more). RAW and JPEG pairs are treated as one photo. See the [list of tested cameras](docs/RAW_SUPPORT.md).
- **iPhone HEIC photos**, if you start Culler with HEIC support:

  ```sh
  uvx --from "culler[heic] @ git+https://github.com/anaganisk/culler" culler
  ```

---

## Handy shortcuts

Culler is quick to use with the keyboard. The keys for each screen are shown at the top.

| Key | What it does |
|---|---|
| <kbd>P</kbd> | Keep |
| <kbd>X</kbd> | Set aside |
| <kbd>U</kbd> | Clear mark |
| <kbd>1</kbd> to <kbd>5</kbd> | Stars |
| <kbd>A</kbd> | Keep our pick and set the rest aside |
| <kbd>S</kbd> | Show sharp areas |
| <kbd>Space</kbd> | Full screen |
| <kbd>C</kbd> | Compare |
| Arrow keys | Move between photos |

Press the **Keys** button to see the keys for the screen you're on.

Light and dark themes follow your computer, and you can switch with one button.

---

## Coming next

Culler is built step by step. Here's what's on the way:

- **Smarter lookalikes:** on-device AI that recognises the same scene even when the framing changes. It's optional, and the model is downloaded only if you agree.
- **Lightroom, Capture One and darktable:** your keeps, ratings and set-asides written to XMP sidecar files, so your editor sees them.
- **Better judgement:** closed eyes, faces in focus, and a pick that learns your taste over time.
- **Your other libraries:** Immich, Ente and Google Photos.
- **Easy install:** a one-click app for Mac and Windows, and a Docker image for your NAS.

---

## Questions

**Does Culler change my photos or folders?**
Only if you ask it to. Looking through a folder only reads. The only thing Culler ever adds to your folder is the `.culler-holding` folder, when you move photos there.

**Where does Culler keep its own data?**
Thumbnails and your decisions live in Culler's own folder, never next to your photos:
- macOS: `~/Library/Application Support/Culler`
- Windows: `%LOCALAPPDATA%\Culler`
- Linux: `~/.local/share/culler`

To remove Culler completely, delete that folder.

**Will it cope with a big library?**
Yes. Culler is built and tested for libraries of tens of thousands of photos, including RAW+JPEG archives of well over 100 GB. Big libraries take longer the first time; later visits only look at what changed.

**Does it need a fast computer or a graphics card?**
No. Culler runs on an ordinary laptop. The optional AI features, when they arrive, will use your graphics card if you have one.

---

## For developers

Culler is a Python engine (`culler/`) with a local FastAPI server and a plain HTML, CSS and JavaScript interface with no build step (`culler/server/`, `culler/web/`).

```sh
uv sync                  # set up
uv run culler            # run from source
uv run pytest            # tests (browser tests: uv run playwright install chromium)
uv run ruff check && uv run mypy
```

The AI add-on: a plain `uv sync` includes the CPU runtime (`onnxruntime`, with Core ML on Apple Silicon). To try a GPU, run `uv sync --no-dev --extra cuda` (or `directml`, `openvino`), then `uv run --no-dev culler doctor --model path/to/model.onnx`. The extras can't be combined. For AMD ROCm, install an onnxruntime build with MIGraphX into the environment yourself; Culler uses `MIGraphXExecutionProvider` when it is there. `culler doctor` shows what was chosen and why. On Intel Macs, macOS before 14 and Python 3.15, onnxruntime 1.32 has no wheel, so `uv sync` leaves it out there and the AI tests skip. Regenerate the test model with `uv run --no-project --with onnx --with numpy python scripts/make_tiny_model.py`.

The lookalike model (DINOv2-small, about 89 MB, from Hugging Face, pinned by commit and checksum; Apache-2.0, Meta's model converted to ONNX by onnx-community) is the only thing Culler ever downloads, and only after you agree:
- `uv run culler model status` shows whether it is downloaded and its checksum.
- `uv run culler model download` asks first (`--yes` skips the question, and is needed without a terminal). It goes on from where it stopped.
- `uv run culler model install FILE` adds a copy you already have, checked against the same checksum, with no network.
- `uv run culler model remove` removes the model and its Core ML cache.
- `CULLER_TEST_MODEL_HOME=<data folder> uv run pytest -m ai_model` runs the tests that use the real model.

Regenerate the README media: `uv run python scripts/make_demo.py` (needs ffmpeg, Playwright's Chromium via `uv run playwright install chromium`, and a network connection).

To try Culler without touching your usual data, give it a separate data folder: `CULLER_HOME=~/culler-test uv run culler`.

The project's docs:
- [Build plan](docs/PLAN.md)
- [Safety rules](docs/SAFETY.md)
- [Design](docs/DESIGN.md)
- [Decisions and why we made them](docs/DECISIONS.md)

Issues and ideas are welcome.

## Licence

Culler is free software under the [GNU General Public License v3.0](LICENSE).
