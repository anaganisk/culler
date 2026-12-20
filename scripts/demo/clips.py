"""The README clips and the re-shot stills, from a real `culler` on the demo library (Rulings D17,
D18).

`session` builds the demo library in a fresh temp folder (inside the child's home folder, so
the folder picker finds it) and starts a real `culler` on it, with its data in temp folders too
(D9). `record_clips` drives it in Chromium with Playwright's video recording: real clicks and
keys, a pointer drawn by `pointer.js`, and a mark logged at the start and end of each clip, so
that each clip can be trimmed from the one recording with `trim_args`. `shoot_stills` takes the
README's screenshots from the same kind of run.

Nothing here can reach the real Trash: every browser context refuses Empty at the route level
(`guard_routes`), and the run fails afterwards if anything tried (`check_guard`). Photos are
moved only inside the temp library, which is checked before each Move.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from PIL import Image, ImageDraw

from scripts.demo import DemoError, app, encode, manifest, verify
from scripts.demo.library import plan_library, write_library
from scripts.demo.manifest import ROOT, Manifest

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Locator, Page, Route

# What the recorder refuses, as tests/browser/conftest.py's EMPTY: Empty on a real Culler
# would reach the real Trash.
EMPTY: Final[re.Pattern[str]] = re.compile(r"/empty(\?|$)")

DEMO = ROOT / ".cache" / "demo"
CLIPS = DEMO / "clips"  # the recording, its marks and the trimmed clips
STILLS = DEMO / "stills"  # the stills at full size, before they are scaled
POINTER = ROOT / "scripts" / "demo" / "pointer.js"
NAMES: Final = ("bursts", "compare", "soft", "holding")
STILL_NAMES: Final = (
    "choose-folder",
    "bursts",
    "soft",
    "copies-dark",
    "keepers-dark",
    "holding-area",
)
WIDTH, HEIGHT = 1440, 900  # css px: the window, and the video's size
STILL_SCALE = 2
STILL_SIZE: Final = (1200, 750)  # px, as the README's stills were first saved
CLIP_SECONDS: Final = (4.0, 6.0)
MOVE_MS = 350  # the pointer's trip to what it clicks
BEFORE_CLICK_MS = 150
PAUSE_MS = 600  # after each action, so a viewer can follow
REST: Final = (WIDTH * 0.62, HEIGHT * 0.7)  # where the pointer waits at a clip's start
END_HOLD_MS = 800  # after a clip's end, before the next screen
LIBRARY = "Summer 2026"  # the demo library's folder, in the child's Pictures folder
SESSION_PREFIX = "Culler demo "  # the folder the picker shows, in the still
SLOW_MS = 60_000
TRIM_CRF = 12  # the trimmed clips are kept nearly as recorded; encode makes them small

_refused: dict[int, list[str]] = {}


def guard_routes(context: BrowserContext) -> None:
    """Abort every request to Empty in `context`; `check_guard` fails the run afterwards."""
    refused: list[str] = []
    _refused[id(context)] = refused

    def refuse(route: Route) -> None:
        refused.append(route.request.url)
        route.abort()

    context.route(EMPTY, refuse)


def check_guard(context: BrowserContext) -> None:
    """Raise if anything in `context` tried to Empty (it was refused)."""
    refused = _refused.get(id(context), [])
    if refused:
        raise DemoError(
            "the recorder refused Empty, which a script step sent: " + ", ".join(refused)
        )


def trim_args(src: Path, out: Path, start: float, end: float) -> list[str]:
    """ffmpeg's arguments to cut [start, end] seconds out of the recording, nearly lossless.
    A clip must last 4-6 s."""
    low, high = CLIP_SECONDS
    if not low <= end - start <= high:
        raise DemoError(
            f"{out.stem} would last {end - start:.2f} s ({start:.2f}-{end:.2f} s of the"
            f" recording); a clip should last {low:g}-{high:g} s."
        )
    return [
        "-y",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-to",
        f"{end:.3f}",
        "-i",
        str(src),
        "-c:v",
        "libx264",
        "-crf",
        str(TRIM_CRF),
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(out),
    ]


def fit_still(shot: Image.Image) -> Image.Image:
    """A 1440 x 900 screenshot at any scale, at the README stills' size."""
    if shot.width * STILL_SIZE[1] != shot.height * STILL_SIZE[0]:
        raise DemoError(f"a still of {shot.width} x {shot.height} px isn't 16:10")
    return shot.convert("RGB").resize(STILL_SIZE, Image.Resampling.LANCZOS)


class Recorder:
    """Drives a page for the video: the pointer travels to what it clicks, and every action is
    followed by a pause. `mark` logs seconds from when the page (and its video) began."""

    def __init__(self, page: Page, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.page = page
        self.clock = clock
        self.began = clock()
        self.marks: dict[str, float] = {}
        self.at = REST

    def mark(self, name: str) -> None:
        self.marks[name] = self.clock() - self.began

    def span(self, clip: str) -> tuple[float, float]:
        return self.marks[f"{clip}-start"], self.marks[f"{clip}-end"]

    def pause(self, ms: float = PAUSE_MS) -> None:
        self.page.wait_for_timeout(ms)

    def show(self) -> None:
        """Puts the pointer where it rests, before a clip starts."""
        self.at = REST
        self.page.mouse.move(*self.at)

    def travel(self, x: float, y: float, ms: float = MOVE_MS) -> None:
        steps = max(1, round(ms / 25))
        x0, y0 = self.at
        for i in range(1, steps + 1):
            t = i / steps
            ease = t * t * (3 - 2 * t)
            self.page.mouse.move(x0 + (x - x0) * ease, y0 + (y - y0) * ease)
            self.page.wait_for_timeout(ms / steps)
        self.at = (x, y)

    def _centre(self, locator: Locator) -> tuple[float, float]:
        locator.scroll_into_view_if_needed()
        box = locator.bounding_box()
        if box is None:
            raise DemoError(f"nothing to click: {locator}")
        return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    def click(self, locator: Locator) -> None:
        self.travel(*self._centre(locator))
        self.pause(BEFORE_CLICK_MS)
        self.page.mouse.click(*self.at)
        self.pause()

    def press(self, key: str) -> None:
        self.page.keyboard.press(key)
        self.pause()

    def type(self, text: str) -> None:
        self.page.keyboard.type(text, delay=140)
        self.pause(300)

    def drag(self, locator: Locator, dx: float, dy: float, ms: float = 1000) -> None:
        """Press at the middle of `locator`, less half the way, and drag by (dx, dy)."""
        x, y = self._centre(locator)
        self.travel(x - dx / 2, y - dy / 2)
        self.pause(BEFORE_CLICK_MS)
        self.page.mouse.down()
        x, y = self.at
        self.travel(x + dx, y + dy, ms)
        self.page.mouse.up()
        self.pause()


# --- A real culler on the demo library --------------------------------------------------------


@dataclass(frozen=True)
class Session:
    address: str
    library: Path  # the demo library's folder, in the temp dir
    manifest: Manifest


def library_in(work: Path) -> Path:
    """Where the demo library goes: the child's Pictures folder, in `work`."""
    return work / app.CHILD_HOME / "Pictures" / LIBRARY


@contextmanager
def session(m: Manifest, temp: Path | None = None) -> Iterator[Session]:
    """The demo library built in a fresh folder in the temp dir (or in `temp`, a temp dir with
    a short path, which the guard accepts for the length of the session), and a real `culler` on it
    (not yet scanned). Everything is removed at the end."""
    with contextlib.ExitStack() as stack:
        if temp is not None:
            stack.enter_context(app.also_temp(temp))
        work = Path(tempfile.mkdtemp(prefix=SESSION_PREFIX, dir=temp))
        try:
            app.assert_temp(work)
            library = library_in(work)
            write_library(plan_library(m), library)
            with app.running_culler(work) as address:
                yield Session(address, library, m)
        finally:
            shutil.rmtree(work, ignore_errors=True)


def wait_for_job(address: str) -> None:
    """Until no job runs; the last one must have ended well."""
    deadline = time.monotonic() + app.SCAN_S
    while True:
        job = app.get(address, "/api/job")["job"]
        if job is not None and job["state"] not in ("running", "stopping"):
            if job["state"] != "done":
                raise DemoError(f"the scan ended {job['state']}: {job.get('error')}")
            return
        if time.monotonic() > deadline:
            raise DemoError(f"the scan took longer than {app.SCAN_S} s")
        time.sleep(0.5)


def library_id(address: str) -> int:
    [library] = app.get(address, "/api/libraries")["libraries"]
    return int(library["id"])


def check_library(address: str, m: Manifest) -> int:
    """Culler grouped the demo library as planned (Review Focus 2): nothing is recorded on a
    library that came out otherwise. Returns its id."""
    lid = library_id(address)
    prefix = f"/api/libraries/{lid}"
    found = verify.check(
        plan_library(m),
        app.pages(address, prefix + "/piles", "piles"),
        app.pages(address, prefix + "/copies", "sets"),
        app.pages(address, prefix + "/soft", "soft"),
    )
    if found:
        raise DemoError(
            "\n".join(["Culler grouped the demo library otherwise:", *found])
            + "\nRun `make_demo.py library` to see it, and swap the photos it names."
        )
    return lid


def _files(folder: Path) -> dict[str, int]:
    """Every file under `folder` (the holding area's folder left out) and its size."""
    found: dict[str, int] = {}
    for top, folders, names in os.walk(folder):
        folders[:] = [f for f in folders if f != ".culler-holding"]
        for name in names:
            path = Path(top, name)
            found[path.relative_to(folder).as_posix()] = path.stat().st_size
    return found


def _context(browser: Browser, address: str, **options: Any) -> BrowserContext:
    """A light tab's context of 1440 x 900 that refuses Empty."""
    context = browser.new_context(
        base_url=address,
        viewport={"width": WIDTH, "height": HEIGHT},
        color_scheme="light",
        **options,
    )
    context.set_default_timeout(SLOW_MS)
    guard_routes(context)
    return context


def _open(page: Page, screen: str) -> None:
    page.goto(f"/#/{screen}")
    page.locator("main h1").first.wait_for()
    _pictures_loaded(page)


def _pictures_loaded(page: Page) -> None:
    page.wait_for_function(
        """() => [...document.querySelectorAll("main img, dialog[open] img")].every(
             (img) => img.complete && img.naturalWidth > 0)""",
        timeout=SLOW_MS,
    )
    page.wait_for_timeout(300)  # the pictures drawn


def _toast(page: Page, text: str | re.Pattern[str]) -> None:
    from playwright.sync_api import expect

    expect(page.locator(".toast")).to_have_text(text, timeout=SLOW_MS)


def _set_aside_count(page: Page) -> int:
    from playwright.sync_api import expect

    card = page.locator("main .card").filter(has_text="Set aside, not moved")
    try:
        expect(card).to_contain_text(re.compile(r"\d+ photos? · "), timeout=10_000)
    except AssertionError:
        raise DemoError("the Holding area shows no photos set aside to move") from None
    found = re.search(r"(\d+) photos? · ", card.inner_text())
    if found is None:
        raise DemoError("the Holding area shows no photos set aside to move")
    return int(found[1])


# --- The clips ---------------------------------------------------------------------------------


def _clip_bursts(rec: Recorder) -> None:
    """Bursts: a burst with Our pick; Keep our pick, set the rest aside; the next pile."""
    page = rec.page
    _open(page, "bursts")
    meta = page.locator("main .pile-meta span").first
    from playwright.sync_api import expect

    expect(meta).to_have_text(re.compile(r"^Pile 1 of "))
    expect(page.locator("main .pile-photo .pill-pick")).to_have_text("Our pick")
    rec.show()
    rec.pause(400)
    rec.mark("bursts-start")
    rec.pause(1300)
    rec.click(page.get_by_role("button", name="Keep our pick, set the rest aside"))
    _toast(page, re.compile(r"^Kept \S+, set aside \d+ photos$"))
    expect(meta).to_have_text(re.compile(r"^Pile 2 of "))
    _pictures_loaded(page)
    rec.pause(1300)
    rec.mark("bursts-end")
    rec.pause(END_HOLD_MS)  # the video runs a little behind the marks


def _clip_compare(rec: Recorder) -> None:
    """Compare: a pile, Compare, 100%, one drag pans every panel."""
    page = rec.page
    from playwright.sync_api import expect

    _open(page, "bursts")
    expect(page.locator("main .pile-meta span").first).to_have_text(re.compile(r"^Pile 2 of "))
    rec.show()
    rec.pause(400)
    rec.mark("compare-start")
    rec.pause(200)
    rec.click(page.locator("main .pile-photo #compare"))
    viewer = page.locator("dialog.viewer")
    expect(viewer).to_be_visible()
    _pictures_loaded(page)
    rec.click(viewer.get_by_role("button", name="100%", exact=True))
    page.wait_for_function(
        """() => [...document.querySelectorAll("dialog.viewer .viewer-panel img")].every(
          (img) => /\\/full$/.test(img.getAttribute("src") ?? "") && img.complete
                   && img.naturalWidth > 0)""",
        timeout=SLOW_MS,
    )
    # Towards the top left of the photos: the bird's head, in the demo library's second pile.
    rec.drag(viewer.locator(".viewer-panel").first, 300, 200, 900)
    rec.pause(300)
    rec.mark("compare-end")
    rec.pause(END_HOLD_MS)  # the video runs a little behind the marks
    page.keyboard.press("Escape")
    expect(viewer).to_have_count(0)


def _soft_in_a_pile(page: Page) -> None:
    """On Soft, Next photo until the photo on screen is soft next to its pile."""
    from playwright.sync_api import expect

    reason = page.locator("main .pile-photo .reason")
    for _ in range(10):
        if "blurry, probably a miss" in reason.inner_text():
            return
        before = reason.inner_text()
        page.get_by_role("button", name="Next photo").click()
        expect(reason).not_to_have_text(before)
        _pictures_loaded(page)
    raise DemoError("Soft shows no photo that is blurry next to its pile")


def _clip_soft(rec: Recorder) -> None:
    """Soft: a soft photo in a pile, "Blurry, probably a miss", Set aside."""
    page = rec.page
    _open(page, "soft")
    _soft_in_a_pile(page)
    rec.show()
    rec.pause(400)
    rec.mark("soft-start")
    rec.pause(1400)
    rec.click(page.get_by_role("button", name="Set aside", exact=True))
    _toast(page, re.compile(r"^Set aside \S+$"))
    _pictures_loaded(page)
    rec.pause(1200)
    rec.mark("soft-end")
    rec.pause(END_HOLD_MS)  # the video runs a little behind the marks


def _clip_holding(rec: Recorder, library: Path) -> None:
    """Holding area: Move the set-aside photos there (type the count, confirm), then Put them
    back; every file is where it was."""
    page = rec.page
    from playwright.sync_api import expect

    _open(page, "holding")
    count = _set_aside_count(page)
    if count > 9:
        raise DemoError(f"{count} photos are set aside; the clip types one digit")
    app.assert_temp(library)  # photos move only inside the temp library
    before = _files(library)
    rec.show()
    rec.pause(400)
    rec.mark("holding-start")
    rec.pause(300)
    rec.click(page.get_by_role("button", name="Move them to the Holding area"))
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("input")).to_be_focused()
    rec.type(str(count))
    noun = "photo" if count == 1 else "photos"
    rec.click(dialog.get_by_role("button", name=f"Move {count} {noun}"))
    _toast(page, f"Moved {count} {noun} to the Holding area")
    _pictures_loaded(page)
    back = page.locator("main .batch-row").get_by_role("button", name="Put them back")
    expect(back).to_be_enabled()
    rec.click(back)
    _toast(page, f"Put back {count} {noun}")
    expect(page.locator("main .batch-row")).to_have_count(0)
    rec.pause(700)
    rec.mark("holding-end")
    rec.pause(END_HOLD_MS)  # the video runs a little behind the marks
    if _files(library) != before:
        raise DemoError("after Put them back, the demo library isn't as it was")


def record_clips(address: str, out: Path) -> dict[str, tuple[Path, float, float]]:
    """Record the four clips in one video of the `culler` at `address` (its demo library
    scanned and checked); returns each clip's video and its start and end in seconds."""
    from playwright.sync_api import sync_playwright

    library = Path(app.get(address, "/api/libraries")["libraries"][0]["root"])
    out.mkdir(parents=True, exist_ok=True)
    raw = out / "video"
    shutil.rmtree(raw, ignore_errors=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            context = _context(
                browser,
                address,
                record_video_dir=str(raw),
                record_video_size={"width": WIDTH, "height": HEIGHT},
            )
            context.add_init_script(path=str(POINTER))
            page = context.new_page()
            rec = Recorder(page)
            try:
                _clip_bursts(rec)
                _clip_compare(rec)
                _clip_soft(rec)
                _clip_holding(rec, library)
            finally:
                video = None if page.video is None else page.video.path()
                rec.mark("closed")
                context.close()  # writes the video
            check_guard(context)
        finally:
            browser.close()
    if video is None:
        raise DemoError("Playwright made no video")
    webm = out / "recording.webm"
    shutil.move(video, webm)
    shutil.rmtree(raw, ignore_errors=True)
    # The video starts a moment after the page does: it ends when the context closes, so the
    # difference between the two lengths is how far its clock is behind the marks.
    late = max(0.0, rec.marks["closed"] - encode.duration(webm))
    print(f"the video starts {late:.2f} s after the page")
    spans: dict[str, tuple[Path, float, float]] = {}
    for name in NAMES:
        start, end = rec.span(name)
        spans[name] = (webm, start - late, end - late)
    return spans


# --- The stills --------------------------------------------------------------------------------


def _still(page: Page, out: Path, name: str) -> Path:
    page.mouse.move(WIDTH - 2, HEIGHT - 2)  # no hover on what is shown
    page.wait_for_timeout(400)
    path = out / f"{name}.png"
    page.screenshot(path=str(path), animations="disabled")
    return path


def _mark(address: str, ids: list[int], mark: str) -> None:
    if ids:
        app.post(address, "/api/photos/mark", {"photo_ids": ids, "mark": mark})


def _move_from_screen(page: Page, library: Path) -> None:
    """Move what is set aside to the Holding area, from the screen (inside the temp library)."""
    from playwright.sync_api import expect

    _open(page, "holding")
    count = _set_aside_count(page)
    app.assert_temp(library)
    page.get_by_role("button", name="Move them to the Holding area").click()
    dialog = page.locator("dialog[open]")
    dialog.locator("input").fill(str(count))
    noun = "photo" if count == 1 else "photos"
    dialog.get_by_role("button", name=f"Move {count} {noun}").click()
    _toast(page, f"Moved {count} {noun} to the Holding area")
    expect(dialog).to_have_count(0)
    wait_for_job(page.url.split("/#", 1)[0])


def shoot_stills(address: str, out: Path, only: frozenset[str] | None = None) -> list[Path]:
    """The README's six stills (D18) from the `culler` at `address`, whose demo library is in
    the child's Pictures folder and not yet added: the folder picker first, then Use this
    folder, then the screens. Saved full size in `out`; `fit_still` scales them."""
    from playwright.sync_api import expect, sync_playwright

    out.mkdir(parents=True, exist_ok=True)
    shots: list[Path] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            context = _context(browser, address, device_scale_factor=STILL_SCALE)
            page = context.new_page()

            # Choose a folder, on first run, open at the demo library.
            page.goto("/#/home")
            page.locator("#choose").click()
            picker = page.get_by_role("dialog", name="Choose a folder")
            for name in ("Pictures", LIBRARY):
                picker.get_by_role("button", name=name, exact=True).click()
                expect(picker.locator(".picker-path")).to_have_text(re.compile(f"{name}$"))
                page.wait_for_timeout(550)  # two quick clicks on one spot count as one
            expect(picker.get_by_role("button", name="Backup", exact=True)).to_be_visible()
            shots.append(_still(page, out, "choose-folder"))
            if only == frozenset({"choose-folder"}):  # the rest isn't wanted
                context.close()
                check_guard(context)
                return shots
            picker.get_by_role("button", name="Use this folder").click()
            page.wait_for_timeout(1000)
            wait_for_job(address)
            lid = check_library(address, manifest.load())
            prefix = f"/api/libraries/{lid}"
            library = Path(app.get(address, "/api/libraries")["libraries"][0]["root"])

            _open(page, "bursts")
            shots.append(_still(page, out, "bursts"))

            _open(page, "soft")
            _soft_in_a_pile(page)
            shots.append(_still(page, out, "soft"))

            page.emulate_media(color_scheme="dark")
            _open(page, "copies")
            shots.append(_still(page, out, "copies-dark"))

            # Keepers: the six burst picks and Lisbon's photos on their own are kept.
            piles = app.pages(address, prefix + "/piles", "piles")
            bursts = [p for p in piles if p["kind"] == "burst"]
            photos = app.pages(address, prefix + "/photos", "photos")
            lisbon = [
                p["id"]
                for p in photos
                if p["folder"] == "2026-06 Lisbon"
                and p["pile_id"] is None
                and p["copy_set_id"] is None
            ]
            _mark(address, [p["pick_photo_id"] for p in bursts] + lisbon, "keep")
            _open(page, "keepers")
            shots.append(_still(page, out, "keepers-dark"))

            # Holding area: one batch moved already, more set aside, the Move dialog open.
            page.emulate_media(color_scheme="light")
            others = [
                [c["id"] for c in p["photos"] if c["id"] != p["pick_photo_id"]] for p in bursts
            ]
            _mark(address, [i for ids in others[:2] for i in ids], "set_aside")
            _move_from_screen(page, library)
            _mark(address, [i for ids in others[2:] for i in ids], "set_aside")
            page.reload()  # the screen is open already: draw it with the new marks
            page.locator("main h1").first.wait_for()
            _pictures_loaded(page)
            count = _set_aside_count(page)
            page.get_by_role("button", name="Move them to the Holding area").click()
            dialog = page.locator("dialog[open]")
            dialog.locator("input").fill(str(count))
            page.wait_for_timeout(300)
            shots.append(_still(page, out, "holding-area"))
            dialog.get_by_role("button", name="Cancel").click()
            expect(dialog).to_have_count(0)
            context.close()
            check_guard(context)
        finally:
            browser.close()
    return shots


def contact_sheet(paths: list[Path], out: Path, width: int = 600) -> Path:
    """The stills side by side, two to a row, each with its name: for review."""
    shots = []
    for p in paths:
        with Image.open(p) as img:
            shots.append(
                (p.stem, img.convert("RGB").resize((width, width * img.height // img.width)))
            )
    cols = 2
    rows = -(-len(shots) // cols)
    h = shots[0][1].height
    label, pad = 22, 10
    sheet = Image.new("RGB", (cols * (width + pad) + pad, rows * (h + label + pad) + pad), "white")
    draw = ImageDraw.Draw(sheet)
    for k, (name, shot) in enumerate(shots):
        x = pad + (k % cols) * (width + pad)
        y = pad + (k // cols) * (h + label + pad)
        draw.text((x, y + 4), name, fill="black")
        sheet.paste(shot, (x, y + label))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return out
