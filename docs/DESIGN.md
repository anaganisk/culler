# Design: Friendly bento (approved 16 Dec 2026)

**Status: approved.** Direction F (light) and F2 (dark) from the design canvas (artboards "F. Friendly bento, light" and "F2. Friendly bento, dark").

Build exactly this. Anything not covered here follows the same system; if a screen needs a pattern that doesn't exist yet, propose it before building it (`docs/CONTRIBUTING.md` §3).

## 1. The idea in one line

Calm, friendly and plain-spoken, like a helpful colleague, but with no wasted space: every screen is a **bento grid of white rounded cards** that fills the window, with the photo always the biggest card.

## 2. Principles

1. **The photo is the hero.** It gets the largest card, sits on a neutral mat (`--photo-mat`), and nothing tinted ever touches it.
2. **Fill the screen.** No centred narrow columns, no big empty margins. Cards fill a 12-column grid edge to edge.
3. **Talk like a person.** Short, warm sentences that explain ("A hair softer", "Blurry, probably a miss"). Never jargon ("execute plan", "pHash distance").
4. **Two decision colours, one suggestion style.** Blue = keep. Orange = set aside. Culler's suggestion is the blue "Our pick" pill plus outline: a hint, not a decision.
5. **Reassure about safety, every time it matters.** "Nothing is deleted until you say so" sits next to every destructive action.
6. **Keyboard first.** Every action has a key, and the keys are shown in the top bar.

## 3. Tokens

The source of truth is `docs/design/tokens.css`. Summary:

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#f1f0ec` | `#1c1c1b` | Page behind the cards |
| `--card` | `#ffffff` | `#262625` | Card surface, top bar |
| `--ink` | `#1f1f1d` | `#f1f0ec` | Headings, primary text, active nav pill |
| `--ink-2` | `#3d3d3a` | `#d4d3ce` | Body text |
| `--muted` | `#6b6b66` | `#a3a29d` | Secondary text, captions |
| `--line` | `#e3e2dc` | `#353533` | Card borders |
| `--line-2` | `#d3d2cc` | `#4a4a47` | Button borders, dividers |
| `--keep` | `#2d69ff` | `#2d69ff` | Keep, "Our pick", primary button: fills, outlines and badges |
| `--keep-text` | `#2d69ff` | `#6f98ff` | Blue text, such as the caption "Our pick" |
| `--keep-ink` | `#ffffff` | `#ffffff` | Text on `--keep` |
| `--set-aside` | `#b4470a` | `#ff9d5c` | Set-aside text and marks |
| `--set-aside-fill` | `#ff7a1a` | `#ff7a1a` | Set-aside badges and fills |
| `--sun` | `#f2c94c` | `#f2c94c` | Logo dot and progress marker only (decorative) |
| `--photo-mat` | `#5a5a58` | `#5a5a58` | Behind any photo (neutral ~18% grey) |
| `--focus` | `#2d69ff` | `#8fb0ff` | Keyboard focus ring |

Light is the default for new users. Dark follows the OS setting and has a toggle. The photo mat is identical in both themes.

Contrast: all text pairs pass WCAG AA (4.5:1). `--set-aside` and `--keep-text` on `--card` pass in both themes. Keep and set-aside also differ in **shape and words** (pill vs text label, strikethrough on set-aside names), never colour alone.

## 4. Type

- **Family:** Nunito Sans (variable, weights 400–900), bundled with the app (no Google Fonts call at runtime). Fallback `system-ui`.
- **Scale (px / weight / line-height):**
  - Page title: 32 / 900 / 1.1, letter-spacing −0.02em
  - Card title: 15.5 / 900 / 1.3
  - Body: 14.5 / 400 / 1.5
  - Caption and meta: 13–13.5 / 400–700 / 1.35
  - Button: 14.5–16 / 700–800
- Numbers use `font-variant-numeric: tabular-nums`.
- Sentence case everywhere. No all-caps labels.

## 5. Shape, space, elevation

- Card radius **16 px**; photo inside a card **12 px**; thumbnails **9 px**; buttons and nav **pill (999 px)**.
- Cards: 1 px `--line` border, no shadow (flat). The only shadow is on floating things (dialogs, toasts).
- Grid gap **14 px**; page padding **16 px top, 22 px sides, 20 px bottom**; card padding **14–20 px**.
- Base unit 2 px; prefer 6 / 8 / 10 / 14 / 18 / 22.

## 6. Layout

### Top bar (every screen)
Height ~56 px, `--card` with bottom border. Left: logo (ink dot with a sun crescent, "Culler" 19/900). Middle: nav pills (Home, Bursts, Copies, Soft, Keepers, Holding area, Every photo; Every photo added in 6c-1, sketch L, approved 18 Dec 2026, address `#/photos`); the active pill is filled `--ink` with the remaining count ("58 left"; on Every photo the photos of the library shown, "52,310 photos"). Below 1400 px the pills sit closer (6 × 8 padding) and the active pill shows its name only, the count staying in its accessible name, so the bar stays one row with seven pills. Right: shortcut hints for the current screen, then a small "Keys" pill that lists every key of the screen (as built in 6e, sketch AD; §2 rule 6's full set doesn't fit one row beside seven pills). As measured in 6e (K15): below 1280 px every screen shows only the "Keys" pill (no line fits one row beside it from 900 px); from 1280 px Bursts and Soft show the short line (their long one doesn't fit beside "Keys"), Copies, Every photo and Keepers the long one.

### Bento grid
12 columns, `repeat(12, minmax(0,1fr))`, auto rows, 14 px gap, fills the window height. Reference layout (Bursts, ≥1280 px wide):

```
┌──────────────────────────────┬──────────────────────┐
│                              │ Title card     (5)   │
│  Photo card          (7×3)   ├──────────────────────┤
│  "Our pick" pill on photo    │ The shots      (5)   │
│  reason line + Show sharp    ├──────────────────────┤
│  areas                       │ Decide         (5)   │
├────────────┬────────┬────────┴───────────┬──────────┤
│ Progress(4)│So far(3)│ About this shot (3) │Up next(2)│
└────────────┴────────┴────────────────────┴──────────┘
```

Breakpoints:
- **≥1280 px:** as above.
- **900–1279 px:** photo spans 12 (full width), the right column cards sit in a row of 3 beneath it, the bottom row wraps to 2×2.
- **<900 px (tablet):** single column; the decision card sticks to the bottom of the viewport.

## 7. Components

- **Card:** `--card`, 1 px `--line`, radius 16. Optional title (15.5/900) top-left.
- **Photo card:** photo on `--photo-mat`, radius 12, fills the card. The "Our pick" pill top-left inside the photo. Under it: one reason line (bold file name + muted sentence) and a secondary pill button ("Show sharp areas", which toggles the sharpness boxes).
- **Shot thumbnail:** 3:2, radius 9, caption below (bold short name + muted or coloured note). Suggested: 3 px `--keep` outline, offset 2 px, caption "Our pick" in `--keep-text`. Set aside: 55% opacity, name struck through, caption in `--set-aside`. Kept by user: solid `--keep` check badge top-right.
- **Primary button:** pill, `--keep` fill, white text, 16/800, full card width ("Keep our pick, set the rest aside").
- **Secondary button:** pill, `--card` fill, 1 px `--line-2` border, 700 weight. A set-aside button uses `--set-aside` text.
- **Reassurance line:** 13 px `--muted`, centred, under destructive or batch actions.
- **Nav pill:** 6×13 padding, 700 weight; active = `--ink` fill, `--card` text.
- **Progress hill:** a hand-drawn bell curve in `--ink` with a `--sun` dot at the current position, a dotted midline, and a heading ("Over the hill") plus a muted line ("73% done. Mostly quick calls from here."). Before 50%: "Still climbing".
- **Stat list:** two columns, label in `--ink-2`, value bold, tabular numbers.
- **Up next:** 2 square thumbnails of the next pile + muted caption.
- **Sharp areas overlay** (on demand): the frame is split into a 6×4 grid; the 3 sharpest tiles get a 3 px `--keep` box. No numbers by default; numbers show on hover.
- **Dialog:** `--card`, radius 16, shadow `0 24px 60px -20px rgba(0,0,0,.45)`, max 560 px wide. Title 22/900, body 14.5, buttons right-aligned.
- **Toast:** `--ink` pill bottom-centre, `--card` text, 2.5 s, says what happened using the button's own verb ("Kept 2042", "Set aside 3 photos").

## 8. Screens (same grid, same components)

| Screen | Photo card shows | Right column | Bottom row |
|---|---|---|---|
| **Home** | Summary hero: biggest wins ("1,240 copies, 310 soft, 212 bursts") as three large cards instead of a photo | Libraries, Add a folder | Progress, space you'll get back, Finding lookalikes (the model, where it runs) |
| **Every photo** | Contact grid of thumbnails filling the 7 columns (paged) | Selected photo details | Filters (date, camera, rating) |
| **Bursts** | Suggested frame | Title, the shots, Decide | Progress, So far, About this shot, Up next |
| **Copies** | The copy Culler keeps | List of the identical copies with folders; "Keep this copy" | Space you'll get back, Up next |
| **Soft** | Photo with sharp-areas overlay on | Why it looks soft; Keep anyway / Set aside | Progress, Up next |
| **Keepers** | Contact grid | Ratings and labels, XMP status | Export to Lightroom note |
| **Holding area** | Contact grid of set-aside photos (dimmed) | Batch list with "Put them back" and "Send to Trash" | Safety explainer |
| **Full screen / compare** | 1–4 photos side by side on `--photo-mat`, synced zoom at 100% | Slim info strip | none |
| **First run** | Big "Choose a folder" card | What happens next, 3 short lines | Privacy and safety promises |

### Analysing (approved 17 Dec 2026)

What Home shows while Culler looks through a library.

```
┌───────────────────────────────┬─────────────────────┐
│ Looking through Wedding copy  │ What happens next   │
│ 1,240 of 2,000 files          │ 3 short lines       │
│ ▓▓▓▓▓▓▓▓▓▓▓░░░░░░░            ├─────────────────────┤
│ [ Stop ]                      │ Nothing is deleted  │
│ You can stop and go on later. │ until you say so    │
└───────────────────────────────┴─────────────────────┘
```

- The heading by step: "Finishing an earlier move", "Finding your photos", "Looking through {folder}", "Comparing copies", "Looking for lookalikes", "Putting piles together".
- While copies are compared, files whose start and end are alike are read in full: "{n} of {total} files that may be copies", with the bar. Never a full bar that stands still.
- While lookalikes are looked for (the embed step, after comparing), the line is "{done} of {total} photos", with the bar.
- It says "files", not "photos": a RAW+JPEG photo is two files to look at.
- The bar is a real `<progress>`, `--ink` on `--line`. It is empty and still while nobody knows how far it is.
- A new step is announced, a new number isn't. Pressing Stop is: "Stopping. Culler finishes what it has started first."
- The reassurance card (bottom right, sketch AM) is headed "Nothing is deleted until you say so", with a plain `<p>` under it (body text, `--ink-2`): "What you set aside goes to the Holding area first." The "Looking for lookalikes" heading is unchanged and shows only when that step has work; with the model off the step is skipped silently (Home's card explains).

### Home (as built in Phase 6a, with U12 to U14, and the Soft card of 19 Dec 2026)

The Soft card, the 2 × 2 hero and the photos under the text (sketch Y, approved 19 Dec 2026) had their screenshots approved by the user on 19 Dec 2026.

- Four large cards (Copies, Bursts, Lookalikes, Soft), two by two from 900 px (Copies, Bursts / Lookalikes, Soft; rows of equal height), one column below 900 px, their content at the top so the titles of a row line up: the number, one line, and "Go through them", a link to their screen, when the number is shown and above 0; "None found." (muted, not a link) when it is a final 0; nothing more under "Not known yet". At 1440 × 900 Home doesn't scroll with four photos on every card and the longest lines.
- Soft: every soft photo of the sorted libraries, decided or not (`soft`), as Copies and Bursts count every set and pile; the nav pill says what is left. "photo that looks soft" / "photos that look soft", ", so far" as the others; the link (`go-soft`) goes to `#/soft`. No "Blurry".
- Each card shows up to four small photos (U14): our pick of each of the first piles, the copy Culler keeps of each of the first sets, or the first soft photos themselves, from the sorted libraries in order. Shot thumbnails as in §7 (3:2, radius 9, on `--photo-mat`, the whole picture, nothing over it), with the file name as alt text, loaded lazily. They stand in one row under the text at every width (this replaces U14's "at the right of the text from 1280 px"). A photo without a thumbnail, or whose thumbnail can't be had, is left out and the others close up. Not links.
- Only the numbers of a library whose piles and copies are final ("sorted", U12) are counted. None final: "Not known yet. Culler hasn't finished looking." Some: the number ends in ", so far". "No photos here" only when every library is final, has no photos, and Culler could open every folder.
- Libraries: per library its name, "{n} photos" or "No photos found", then a line each, only when above zero (U13): "{n} photos Culler can't open", "{n} folders Culler isn't allowed to open", "{n} iPhone photos (HEIC) need an add-on Culler doesn't have yet". Then where it stands: "Not looked at yet", "{n} files still to look at", or "Not finished yet". Trouble, in bold: "Can't reach its drive" whenever the drive isn't there; the last update's own words for any other failure, until any other job runs (only the last job is known, see the known limit in `docs/DECISIONS.md`). The button: "Look now" (never looked at), "Go on" (not finished), "Look again".
- The bottom row (sketch AE) is three cards of 4 columns each from 1280 px: Over the hill (Progress), Space you'll get back, Finding lookalikes. From 900 to 1279 px the first two are half width and Finding lookalikes is full width; one column below 900 px. See "Finding lookalikes" below.
- A move cut short that Culler couldn't finish as it started: one bold line above the libraries, also announced: "Culler couldn't finish a move that was cut short. It tries again the next time Culler starts or looks through that folder."

### Finding lookalikes (Phase 7e, sketches AE to AL approved 20 Dec 2026)

The Home card for the model that runs on this computer, from `GET /api/ai`. Title "Finding lookalikes" (the owner approved it), and the body says "the model". Never "AI", "embeddings" or "neural network" (§9). It is one element, filled again on each answer, so a button isn't swapped under a finger. A new state is announced, a new byte count isn't. Buttons are `btn btn-small` (Stop: `btn`); muted lines are `.note`, bold ones `.note.trouble`.

- **Off, no model yet (AF).** "A model that runs on this computer helps Culler find lookalikes better." Muted: "A one-time download of {size}." Button "Get the model".
- **Off, a partial file from an earlier run.** Muted: "{done} of {total} is downloaded already." (as "41.2 of 88.5 MB"; both units when they differ, "850 KB of 88.5 MB").
- **Off, the add-on missing.** "A model could help Culler find lookalikes better, but the add-on it needs isn't installed." Muted: "culler doctor says how to add it." No button.
- **Damaged file.** Bold: "The model file is damaged, so Culler doesn't use it: {error}." Buttons "Get it again" and "Remove the model".
- **Consent dialog (AG, §7 Dialog).** Title "Download the lookalike model?". "Culler downloads one file, once. After that it works without the internet again." Then a stat list: File "{name}, {size}", From "{source}", Licence "{licence} ({licence_note})", all from the server, never the page. "It runs only on this computer. Your photos never leave it." Muted: "Already have the file? In a terminal: culler model install FILE". Buttons "Cancel" and "Download {size}" (primary). Nothing is sent unless "Download" is pressed.
- **Downloading (AH).** "Downloading the model", a `<progress aria-label="Download">` (empty and still while the total isn't known), muted "{done} of {total}", the button "Stop" (off from the press until the download has ended), muted "You can use Culler meanwhile."
- **Stopped or failed in this run (AI).** The server's own words come first: plain when they start with "Stopped.", bold otherwise. The button "Download again" sends at once, with no dialog (the user said yes to this file a moment ago and the card still shows its size and source); it is off until an answer shows the download. Muted: "{size} from {source's first part}." (as "88.5 MB from Hugging Face."). A download from the off state, also after Culler restarts with a partial file, opens the consent dialog.
- **Ready (AJ).** "On. Runs on {device}." Muted: "Culler uses it each time it looks through a library." Not run yet: "On. Culler starts using it the next time it looks through a library." Button "Remove the model". A problem is one bold line above it, by the last update: "At the last update Culler couldn't run the model. culler doctor says why." / "At the last update the model stopped unexpectedly. Culler tries again next time." / "At the last update something went wrong with the model. Culler tries again next time."
- **Ready, fell back (AK).** "On. Runs on the processor (CPU)." Muted: "{from} stopped working on {day}, so Culler uses the processor instead. It is slower." When another accelerator took over: "{from} stopped working on {day}, so Culler uses {it} instead." with no "It is slower." The day is as `dayName` has it ("Sunday, 20 Dec"), with the year when it isn't this one.
- **Remove (AL, §7 Dialog).** Title "Remove the lookalike model?". "Culler finds lookalikes without it from the next update. Your photos, marks and piles stay as they are. You can download it again any time." Buttons "Cancel" and "Remove the model" (set-aside look). Then the toast "Removed the model. {size} freed." A refusal is a toast in the server's words. While Culler is busy with a job, "Remove the model" is off, with the muted line "Culler is busy with something else. You can go on when it's done." (also under a damaged file). Download stays possible.
- **Ready, the add-on missing** (a new install of Culler without it; the model isn't used). "The model is here, but the add-on it needs isn't installed, so Culler doesn't use it." Muted: "culler doctor says how to add it." Button "Remove the model", off while Culler is busy, with the busy line, as in Ready. As built, not in the approved sketches; the owner approved it at the screenshot gate on 21 Dec 2026.
- **The first answer fails.** "Culler couldn't check the model just now." until an answer comes; Culler is asked once more by itself, 2 s later. As built, not in the approved sketches; the owner approved it at the screenshot gate on 21 Dec 2026.
- **R8: the download goes on whatever the screen.** Leaving Home, a reload or a second tab doesn't stop it; the card shows its progress, or "On.", when it is drawn again. Nothing is sent twice.
- **Device names (question 10), from the server's short names.** "Core ML", "CUDA", "DirectML", "OpenVINO", "MIGraphX", and "the processor (CPU)". Any other name is shown as it is.

### Bursts (as built in Phase 6b, sketches A to E approved 18 Dec 2026)

The reference layout in §6, one pile at a time. Bursts and lookalikes are one list.

- **Which piles (B3, B5).** The sorted libraries (U12) in the order they were added, and in each its piles of both kinds in the order grouping made them. "Pile {n} of {total}" counts across all of them, decided or not. The screen opens at the first pile with something left. Next pile goes to the next one with something left, round to the first. "Go through them again" goes through every pile, decided or not, until the screen is left.
- **Title card (sketch A).** "Pile 155 of 212" and the day top right, the title ("Burst of 3 at 7:42am", "4 lookalikes"), one line ("Three shots in just over a second. Keep a favourite and set the others aside."), then small pills "Back" (the pile shown before, in this visit; `aria-disabled` with none) and "Next pile".
- **The shots (sketch B).** 3 a row, 2 from 900 to 1279 px (approved by the user on 18 Dec 2026); the card scrolls in itself when a pile has more. The shot on show has a 3 px `--ink` bar under the picture and `aria-pressed="true"`; our pick keeps its blue outline. Each thumbnail is one button whose name is the alt text ("DSCF2042, our pick"); the picture inside has an empty alt. The bold short name is the digits at the end of the name when every name in the pile has the same text before them, else the name. Captions (B4): "Our pick", "Just as sharp", "A hair softer", "Softer", "Sharpest", "Blurry, probably a miss", "Bright parts lost", "Dark parts lost", "Culler couldn't open it".
- **The big photo (B6, sketch C).** The thumbnail at once, the preview when it is there; while Culler is busy with pictures it asks again every second, ten times at most. A file that can't be read: the reason line says why instead. "Our pick" top left when the photo is our pick; top right, once decided, "Kept" with a check (`--keep`) or "Set aside" (`--set-aside-fill`, dark text). The big photo is never dimmed.
- **Reason line (B4).** Bold file name, then why: "is the sharpest of the three, with no blown highlights.", "is a hair softer than the sharpest.", and so on.
- **Show sharp areas (B9).** A 6 × 4 grid over the picture itself, never the mat; the 3 sharpest tiles have a 3 px `--keep` box, two side by side share one edge. A tile's score shows only under the pointer, as a share of the sharpest ("86%"). The button keeps its label, has `aria-pressed` and a check when on, and stays as set across shots and piles while the screen is open. Without scores: greyed, and the reason line adds "Culler has no sharp areas for this photo."
- **Decide (B5, B10, B11).** "Keep our pick, set the rest aside" (A) marks the pile and the next one slides in. "Keep this one" (P) and "Set this one aside" (X) mark the shot on show, then show the next one without a mark; the pile stays. Toasts: "Kept DSCF2042", "Set aside DSCF2041", "Kept DSCF2042, set aside 2 photos". A pile changed meanwhile: the toast says so and the pile loads again. Marks only: nothing moves until the Holding area exists.
- **Bottom row.** Over the hill (both kinds of pile), So far (Kept, Set aside, Space back), About this shot (B7: camera, "Taken at 7:42:13am", "6,240 × 4,160 pixels", "RAW + JPEG, 48 MB"), Up next (two shots of the next pile and "Burst of 4, morning", or "Nothing after this one.").
- **Keys (B8; 6e added U, 1–5, Space, C and the arrows, see Keys below).** P, X, A and S, shown in the top bar only with a pile on screen: "Shortcuts: **P** keep, **X** set aside, **A** keep our pick, **S** sharp areas" from 1280 px, and below it the shorter "**P** keep · **X** set aside · **A** our pick · **S** sharp", so the top bar stays one row (approved by the user on 18 Dec 2026); as measured in 6e (K15) the long line doesn't fit beside "Keys", so the short one shows from 1280 px and below 900 px, and from 900 to 1279 px only the "Keys" pill. From 900 to 1279 px the bar's gaps are 6 px. A held key, a key with Ctrl, Cmd or Alt, a key typed in a field or pressed under a dialog does nothing.
- **States (sketch D).** "Not known yet" (Culler hasn't finished sorting, and no sorted library has a pile), "No bursts or lookalikes", "Every pile is decided" with "Kept {n}, set aside {n}. Nothing is deleted until you say so." and "Go through them again".
- **Home (sketch E).** The Bursts and Lookalikes cards say "Go through them", a link to this screen, when their number is shown and above 0.

### Copies (as built in Phase 6c-1, sketches F, G and K approved 18 Dec 2026)

Bursts' grid (C12): the copy on show `span-7 rows-3`; title, the copies and Decide `span-5` on the right; Space you'll get back (`span-7`) and Up next (`span-5`) below. At 1440 × 900 with three copies the page doesn't scroll; 900 to 1279 px and below 900 px as Bursts (the decide card sticks to the bottom below 900).

- **Which sets (C4).** As Bursts: the sorted libraries in the order they were added, their copy sets in id order, "{n} of {total}" across them. The screen opens at the first set with a copy without a mark; Next set goes to the next one left and wraps; Back as in Bursts; "Go through them again" walks every set until the screen is left. Each request asks for two sets.
- **Title card (sketch F).** "12 of 1,240" and the day of our pick, the title "Three copies of DSCF2042", the line "The same photo, byte for byte, in three places. Keep one and set the others aside.", then Back and Next set.
- **The copies (sketch G).** One row per copy, our pick first, each a button (`aria-pressed` on the copy on show, the 3 px `--ink` bar at its left). Line 1 the folder in bold (the library's name for its top folder), line 2 the file name and size in `--muted`, line 3 the caption: "Our pick" in `--keep-text`, "Kept" with a check, or "Set aside" in `--set-aside` with folder and name struck through. The words of a row set aside are not dimmed (55% would bring them under 4.5:1; ruling of 18 Dec 2026). A long list scrolls inside its card. A row's name starts with what it shows (C11): "2024/Wedding, DSCF2042.JPG, 24 MB, Set aside".
- **The copy on show.** As Bursts' big photo (thumbnail, then preview, never dimmed): "Our pick" top left on our pick, "Kept" or "Set aside" top right once decided. Reason line: bold file name, then why our pick (C3): "is our pick: it has its RAW file with it.", "… it has an edits file (XMP) beside it.", "… it is the oldest copy.", "is our pick. The copies are all the same."; another copy: "is the same photo as {our pick's name} in {its folder}."
- **Decide (C7).** "Keep this copy, set the others aside" (A) keeps the copy on show, sets the others without a mark aside, and the next set slides in. "Keep this one" (P) and "Set this one aside" (X) mark the copy on show and move to the next copy without a mark; the set stays. Toasts: "Kept the copy in 2024/Wedding, set aside 2 copies", "Set aside 2 copies", "Kept the copy in 2024/Wedding", "Set aside the copy in 2024/Wedding". A set changed meanwhile: "These copies changed. Look at them again." and the same place loads again. Marks only: nothing moves on disk.
- **Bottom row (sketch F).** Space you'll get back: "From these copies" (every copy but the one on show), "From every copy", "Set aside so far". Up next: our pick of the next set and "2 copies, in 2023/Trip", or "Nothing after this one."
- **Keys (6e added U, Space and the arrows, see Keys below).** P, X and A, shown only with a set on screen: "Shortcuts: **P** keep, **X** set aside, **A** keep this copy" from 1280 px, "**P** keep · **X** set aside · **A** this copy" below 900 px (from 900 to 1279 px only the "Keys" pill, K15). The nav pill: "Copies 58 left".
- **States (sketch K).** "Not known yet", "No copies" ("Culler found no photos you have more than once."), "Every copy is decided" ("Kept {n}, set aside {n}. Nothing is deleted until you say so." and "Go through them again"). Home's Copies card says "Go through them", a link here, when its number is shown and above 0.

### Every photo (as built in Phase 6c-1, sketches H, I, J and L approved 18 Dec 2026)

The grid `span-7 rows-3` (at most 75% of the window high, scrolling inside), the selected photo `span-5 rows-3`, the filters `span-12` below. From 900 to 1279 px the grid and the selected photo are full width; below 900 px one column.

- **Pages (C8, C9).** One library at a time (the first, or the one chosen in Filters), 120 photos a page in the order they were taken (then by id; photos without a time last). "Photos 121–240 of 52,310", "Previous page" and "Next page". The screen never holds more than one page; thumbnails load lazily. A changed filter goes to page 1 and announces "{n} photos". A library looked through again loads the same page again.
- **Tiles (sketch H).** The picture on its mat (3:2, radius 9), the name under it; a photo kept has the check, one set aside is at 55% and struck through (§7). The selected tile has the `--ink` bar under its picture and `aria-pressed`. A tile's name is its name, then its mark (C11).
- **Selected photo (sketch I).** The picture (never dimmed) with the mark pill, the bold file name, its folder (the library's name for its top folder), the B7 lines, then the Stars row with "Clear mark" (6e, sketch AC), "Keep" (P) and "Set aside" (X) and "Nothing is deleted until you say so.". A mark changes the tile in place; the page keeps its photos until the user changes page or filter. With none: "Choose a photo to see it here."
- **Filters (sketch J).** Native selects with a label above: Library (only with more than one), When ("Any time", "June 2024 (312)", …, "No date (4)"), Camera ("Any camera", "FUJIFILM X-T5 (900)", …, "Camera not known (12)"), Stars (6e, sketch AC: "Any stars", "5 stars (12)", "4 stars or more (40)", … "1 star or more (…)", "No stars (…)") and Show ("Everything", "Kept", "Set aside", "No mark yet"). Stars is §8's rating filter. Nothing to show: "No photos match these filters." with the filters as chosen; an empty library: "No photos found."
- **Keys (6e added U, 1–5, Space and the arrows, see Keys below).** P and X, only with a photo selected: "Shortcuts: **P** keep, **X** set aside" from 1280 px, "**P** keep · **X** set aside" below 900 px (from 900 to 1279 px only the "Keys" pill, K15). Keys typed in a select are the select's.

### Holding area (as built in Phase 6c-2 with 6f, sketches M to S approved 18 Dec 2026; screenshots approved by the user 18 Dec 2026)

Where set-aside photos are moved, looked at, put back and sent to the Trash: the three steps of `docs/SAFETY.md` on one screen. The grid `span-7 rows-2` (sketch M had rows-3), on its right "Set aside, not moved" and "In the Holding area" (`span-5` each), below them "How the Holding area works" (`span-12`, or `span-7` beside "Needs a look"). From 1280 px with batches the page fits the window and the batch list fills its card; from 900 to 1279 px the grid is full width and the two cards sit side by side under it; below 900 px one column.

- **One library at a time (H1).** The first, or the one chosen in a "Library" select in the set-aside card, shown only with more than one. Nav pill "Holding area {n} photos" (the photos held in the library shown). No keys on this screen.
- **Batches (H2, sketch M).** Newest first, each a button with its title "Wed 18 Dec, 3:42pm" (the year only when not this year) and "312 photos · 4.1 GB"; the batch shown has `aria-pressed` and the 3 px `--ink` bar at its left. Under each title "Put them back" and "Send to Trash" (small pills, Send to Trash in `--set-aside` text). The list scrolls inside its card. No batch-list card without batches.
- **The grid (H3).** "Batch of {title}" and the library's name, then Every photo's pages (120 a page, "Photos 1–120 of 312", Previous page and Next page). Pictures at 55%, names at full strength and not struck (every tile here is set aside). A tile chosen has the `--ink` bar under its picture; under the pager "{name} [Put this one back]". Without batches: "The Holding area is empty" and "Photos you set aside come here when you move them. Nothing is deleted until you say so."
- **Set aside, not moved (H5, sketch Q).** "48 photos · 1.2 GB" and "Move them to the Holding area" (full card width, `--set-aside` text), then "Nothing is deleted until you say so.". While the plan is made the button says "Checking 48 photos…". With none: "Nothing is set aside yet." and the link "Go through bursts". While any job runs every button that moves files is off and the card says "Culler is busy with something else. Wait for it to finish.".
- **Move dialog (H6, sketch N).** "Move 312 photos to the Holding area?", what moves ("312 photos, 624 files, 4.1 GB, from Wedding copy. They go to a folder named .culler-holding inside it. …"), "Culler won't move 3 photos:" with the reasons in bold, each with at most 5 names and "and {n} more", then "Type 312 to move them" (digits only; commas and spaces typed are ignored) and Cancel, "Move 312 photos". With nothing to move: "Culler can't move these photos", the reasons and Close. A failure keeps the dialog with the words in bold right above the buttons.
- **Send to Trash dialog (H11, sketch O).** "Send 312 photos to the Trash?", "312 photos, 4.1 GB, moved on {title}. They go to your computer's Trash (the Recycle Bin on Windows), where you can still get them back until you empty it.", an unticked "Delete them permanently instead", 'Type "empty" to send them to the Trash', Cancel and "Send to Trash". Ticked: "Delete 312 photos permanently?", "They won't go to the Trash. This can't be undone.", 'Type "empty" to delete them permanently', "Delete permanently". One photo: "it" for "them".
- **What didn't happen (H9, sketch P).** A dialog with Close only, after a job whose result lists photos: "Moved 309 photos" / "3 photos stayed where they were:", "Put back 10 photos" / "2 photos are still in the Holding area:", "Sent 300 photos to the Trash" / the same line; nothing done at all: "Culler didn't move any photos", "Culler didn't put any photos back", "Culler didn't send any photos to the Trash" ("… delete any photos" when permanent). Reasons grouped and capped as in the Move dialog; a photo Culler no longer knows is "A photo Culler no longer knows".
- **Toasts (H8).** "Moved 48 photos to the Holding area", "Put back 312 photos" ("Put back DSCF2042" for one by name), "Sent 312 photos to the Trash", "Deleted 312 photos permanently"; each also said in the live region.
- **Needs a look (H13, sketch R).** Each notice's words, one paragraph each, in the server's order; the card only with notices.
- **Decided states (sketch S).** Bursts' and Copies' decided states have "Go to the Holding area" after "Go through them again" when a sorted library has photos set aside. Home's "move cut short" line links "Holding area" here.

### Soft (as built in Phase 6c-3, sketches T to V approved 18 Dec 2026; screenshots approved 19 Dec 2026)

One soft photo at a time, with its sharp areas on. Bursts' grid: the photo `span-7 rows-3`; title, Why it looks soft and Decide `span-5` on the right; Over the hill (`span-7`) and Up next (`span-5`) below. At 1440 × 900 the page doesn't scroll; 900 to 1279 px and below 900 px as Bursts (the decide card sticks to the bottom below 900).

- **Which photos (S1, S5).** A photo is soft when, in a pile, it is what Bursts captions "Blurry, probably a miss" (never our pick), or, on its own, it has little sharp detail anywhere without having lost its bright or dark parts. The sorted libraries in the order added, each one's soft photos in id order, "12 of 310" across them, decided or not. The screen opens at the first without a mark; Next photo goes to the next one left and wraps; Back as in Bursts; "Go through them again" walks every one until the screen is left. Each request asks for two.
- **Title card (sketch T).** "12 of 310" and the day ("Saturday, 1 Jun") top right, the title "Soft next to the rest of its burst", "Soft next to its lookalikes" or "Soft all over", the line "Have a look, then keep it anyway or set it aside.", then Back and Next photo.
- **The photo.** As Bursts' big photo (thumbnail, then preview, never dimmed); no "Our pick" pill, "Kept" or "Set aside" top right once decided. Reason line: bold name, then "is blurry, probably a miss." or "has little sharp detail anywhere.". Show sharp areas as Bursts (B9), on when the screen opens; S and the button toggle it while the screen is open.
- **Why it looks soft (sketch U).** In a pile: the sharpest's thumbnail (alt "{stem}, the sharpest", not a button) and "{stem}, the sharpest of its burst, has far more sharp detail. This one is probably a miss." ("of its lookalikes" for lookalikes); alone: "Culler found little sharp detail anywhere in it. A clear sky, fog, a dark scene or a blur you meant can look like this too.". With sharp areas on and shown: "The boxes show its sharpest parts." in `--muted`.
- **Decide (S8).** No primary button: "Keep anyway" (P) and "Set aside" (X, set-aside text), then "Nothing is deleted until you say so.". Either marks the photo on show, toasts "Kept DSCF2041" / "Set aside DSCF2041", and the next one slides in. Marks only.
- **Bottom row.** Over the hill counting soft photos: heading "Still climbing" and "{p}% done. {n} soft photos to go." ("40% done. 1,240 soft photos to go.") while under half are decided, then "Over the hill" and "{p}% done. Mostly quick calls from here.", and "{p}% done. Every soft photo is decided." once none are left; Up next: the next soft photo's thumbnail and "DSCF3002, in 2024/Trip", or "Nothing after this one.".
- **Keys and nav (6e added U, 1–5, Space, C and the arrows, see Keys below).** "**P** keep · **X** set aside · **S** sharp" from 1280 px and below 900 px (as measured in 6e, K15, the long "Shortcuts: **P** keep anyway, **X** set aside, **S** sharp areas" doesn't fit beside "Keys", and from 900 to 1279 px only the "Keys" pill shows), only with a photo on screen. Nav pill "Soft 58 left".
- **States (sketch V).** "Not known yet", "No soft photos" ("Culler found no photos that look soft." and Go to Home), "Every soft photo is decided" ("310 soft photos decided. Nothing is deleted until you say so.", Go through them again, and Go to the Holding area when a sorted library has photos set aside).

### Keepers (as built in Phase 6c-3, sketches W and X approved 18 Dec 2026; screenshots approved 19 Dec 2026)

Every photo's grid fixed to the kept photos of one library. The grid `span-7 rows-3`, the selected photo `span-5 rows-3`; below, Filters (`span-7`) beside "Using Lightroom or another editor?" (`span-5`) from 1280 px, all full width below.

- **Pages (S9).** As Every photo (C8, C9): one library at a time, 120 a page in the order taken, "Photos 1–120 of 312", Previous page and Next page. Heading "Keepers" and the library's name. Each tile has the check; a photo set aside here turns 55% and struck through in place and stays until the page or a filter changes.
- **Selected photo.** As Every photo (sketch I): the picture with its mark pill, name, folder, the B7 lines, Keep (P) and Set aside (X), "Nothing is deleted until you say so.".
- **Filters.** Library (only with more than one), When, Camera and Stars (6e), their counts of kept photos only; no Show select. Nothing to show: "No photos match these filters.".
- **The note (sketch X).** "Using Lightroom or another editor?" and "Culler keeps your marks in its own catalog for now. Lightroom, Capture One and darktable can't see them until Culler writes XMP files, which comes in a later version.". §8's "Ratings and labels, XMP status": stars and the Stars filter came with 6e; labels, XMP status and "Export to Lightroom note" wait for Phase 8.
- **None kept.** "No photos kept yet." (muted, as Every photo's empty words), "Photos you keep on Bursts, Copies, Soft or Every photo come here." and the link "Go through bursts".
- **Keys and nav.** P and X as Every photo. Nav pill "Keepers 312 photos" (the kept photos of the library shown).

### Full screen and compare (as built in Phase 6d, sketches Z, AA and AB approved 19 Dec 2026; screenshots approved 19 Dec 2026)

- Opened by a "Full screen" pill in each big photo's reason row (Bursts, Copies, Soft) and in Every photo's and Keepers' selected card, or by a mouse click on a screen's big picture; "Compare" after it on Bursts (two or more shots) and on Soft (a photo in a pile). A modal that fills the window: "Full screen" with one photo, "Compare {n} photos" with more. Escape or Close closes it and the focus goes back to the button that opened it.
- From 1280 px the panels take 10 of 12 columns and a slim strip 2; below 1280 px the strip is one row under the panels, with the short help "Esc or Space closes." instead of the long one ("Esc or Space closes. Drag, scroll or use the arrow keys to look around at 100%.", 6e K19). In Compare the help is followed by "Close to decide.", on a line of its own in the slim strip. The strip is `--card` with a 1 px `--line` on the photos' side and scrolls inside itself if it must; the panels never scroll.
- Panels edge to edge on `--photo-mat`, no radius or padding (§5's 12 px is for a photo inside a card), parted by a 2 px `--card` line: 2 or 3 side by side (one column below 900 px), 4 as 2 × 2. "Our pick" top left, the mark top right, a small `--card` pill with the photo's short name bottom left (hidden from screen readers: the strip says it).
- §8's table says "synced zoom at 100%": the viewer opens at Fit and goes to 100% (one photo pixel per screen pixel, drawn again when the window moves to a screen with another pixel ratio) with "100%" (a toggle with a check, as Show sharp areas) or a click on the point to look at; a click at 100% goes back to Fit. At 100% every panel shows the same place of its photo, and a drag, scroll or the arrow keys (Shift for a bigger step) move them all.
- The strip: [Close], where it is and the screen's title, [100%], then one line per photo (the file's full name without its extension in bold, the screen's caption and mark, "6,240 × 4,160 pixels"), "Loading full size…" while the full picture comes, "Full size isn't available. {why}" if it can't, "Culler has no picture of this photo." when there is none to show, and on Bursts with more shots than panels "Photos to compare" (thumbnail toggles, 2 a row, in one row of `--w-thumb-small` thumbnails below 1280 px; up to 4 at a time).
- Look only in 6d. 6e (K13): in Full screen (one photo) P, X, U and 1–5 run the screen's own functions on the photo shown, and at Fit ← → move as on the screen; the viewer then shows the screen's photo on show, or closes when there is none. In Compare those keys do nothing ("Close to decide."). Space closes the viewer, C closes Compare; A and S do nothing. Nothing is moved from the viewer.

### Keys (as built in Phase 6e, sketches AC and AD approved 19 Dec 2026)

No key moves, sends to the Trash, deletes, empties or puts back. Each key calls the function its button calls and sends the same request. A held key runs once, except the arrows; a key with Ctrl, Cmd or Alt (Shift is allowed), typed in a field, or pressed while a dialog other than the viewer is open does nothing. Keys are matched by `event.key`, and by `event.code` when that isn't a Latin letter or digit (a Cyrillic or Greek layout, AZERTY's digits).

| Screen | Keys |
|---|---|
| Bursts | P, X, U, 1–5, A, S, Space, C, ← → |
| Copies | P, X, U, A, Space, ← → |
| Soft | P (keep anyway), X, U, 1–5, S, Space, C, ← → |
| Every photo, Keepers | P, X, U, 1–5, Space (with a photo selected), ← → ↑ ↓ |
| Holding area, Home | none |
| Full screen | P, X, U, 1–5, ← → (at Fit: move; at 100%: look around), ↑ ↓ (at 100%), Space, Esc |
| Compare | the arrows at 100%, Space, C, Esc |

- **U** clears the mark of the photo on show, which stays on show; with no mark nothing is sent or said. **1–5** give that many stars, the same number again none; the photo stays on show. **Space** opens Full screen as the "Full screen" pill does, wherever the focus is but a field: it never presses the focused button (Enter does). **C** opens Compare where the "Compare" pill is. **The arrows**: Bursts the shot before or after, Copies the copy, Soft Back and Next photo, Every photo and Keepers through the grid by one and by a row as laid out; no wrapping round and no page turn. The photo moved to shows its thumbnail at once and asks for its preview once the arrows rest (200 ms).
- **The Stars row (sketch AC).** Under Keep and Set aside in Bursts' and Soft's Decide card, above them in Every photo's and Keepers' selected card: "Stars" (`--fs-caption`, `--muted`), five star buttons in a group named "Stars" (filled `--ink` up to the rating, outlined `--line-2` beyond; "1 star" to "5 stars"; the one equal to the rating pressed; each `--size-star`, 40 px), and "Clear mark" at the right, a small pill 40 px tall, off with no mark. Copies has "Clear mark" alone, right-aligned: its copies are the same bytes, so no stars. As built (final review of 6e): that row leaves Copies' list too short for three copies at 1440 × 900, and "Clear mark" beside "Keep this one" and "Set this one aside" would not fit one row at 1024 (the two already wrap there), so the row stays and the list scrolls inside its card, its scrollbar always drawn (`--gap-6` wide, `--line-2` thumb; Chromium and Safari, Firefox keeps its own). Stars are catalog only (XMP is Phase 8) and never on a photo; a tile says them in its name ("DSCF2042, kept, 4 stars"), the viewer's strip line adds "4 stars".
- **Hints and the Keys dialog (sketch AD).** The hints add "**U** clear" and "**1–5** stars" after X (as measured, §6's top bar). "Keys" opens "Keys on {screen}": a two-column list of the screen's keys only (keys bold in `--fs-meta`, words in `--fs-body`), then "In Full screen: the same keys, and Esc or Space to close." and Close, which has the focus. The words: P "Keep the shot on show" (Copies "Keep the copy on show", Soft "Keep the photo on show anyway", Every photo and Keepers "Keep the selected photo"), X "Set it aside", U "Clear its mark", 1–5 "Stars. The same number again clears them", A "Keep our pick, set the rest aside" (Copies "Keep this copy, set the others aside"), S "Show sharp areas", Space "Full screen", C "Compare", ← → "The shot before or after" (Copies "The copy before or after", Soft "The photo before or after"), ← → ↑ ↓ "Move through the photos".
- **Announcements.** A mark, stars or Clear mark: their toast, in the viewer's live region while it is open (the toast shows inside the viewer, centred at the foot of the photos' area: above the strip below 1280 px, never over the strip or its help line). A move by arrow whose focus stayed put: "{alt}. {i} of {n}." ("DSCF2043. 2 of 3."); with the focus on the old photo's button it moves to the new one, which says itself. In Full screen a new photo after P or X is said by its alt text. A key with nothing to do says nothing.

### Choosing a folder (approved 17 Dec 2026, "One list")

A dialog, because a web page can't open the computer's own folder window and get the real path back.

```
Choose a folder
[ Home ] [ Drives ]
/Users/you/Pictures      [ Up ]
┌─────────────────────────────┐
│ 2023                        │
│ 2024                        │
│ Wedding copy                │
└─────────────────────────────┘
Culler only looks. It never changes your photos here.
          [ Cancel ] [ Use this folder ]
```

- Each folder is a row and a real button, with a `›` at the end in `--muted` (not read out) and `--bg` under the pointer. Clicking it opens the folder. There is no box to type a path in.
- "Drives" lists the disks by name (U15): on a Mac the main disk (by its name under `/Volumes`, else "Main disk") and the disks under `/Volumes`; on Linux "Main disk" (`/`) and what is mounted under `/media`, `/run/media/{user}` and `/mnt`; on Windows the drive letters. With one, it opens at once. If they can't be listed: "Culler can't list the drives of this computer. Try again.", and the folder on screen stays.
- If a folder is refused, the dialog stays open and the reason stands right above the buttons.

## 9. Words

| Say | Not |
|---|---|
| Keep | Pick, accept, approve |
| Set aside | Reject, delete, trash (until the final step) |
| Our pick | AI suggestion, recommended, best |
| Pile (on the Bursts screen), burst, lookalikes | Stack, cluster, group |
| Copies | Exact duplicates, dupes |
| Soft | Blurry (fine in captions), low focus score |
| Holding area | Quarantine, staging |
| Send to Trash | Delete permanently (only when it really is permanent) |
| Put them back | Restore, undo |
| Clear mark (the mark only: stars stay) | — |
| Lookalike model, the model | AI, neural network, embeddings |

Captions are short and human: "A hair softer", "Blurry, probably a miss", "Sharpest of the three". Numbers support the words, never replace them.

Keyboard: `P` keep, `X` set aside, `U` clear, `1`–`5` stars, `A` keep our pick, `Space` full screen, `C` compare, `S` show sharp areas, arrows to move.

The words of the keys (6e, K19): the button "Clear mark" and its toast "Cleared the mark on DSCF2042"; stars are "Stars", "1 star", "4 stars", toasts "4 stars for DSCF2042", "1 star for DSCF2042", "No stars for DSCF2042"; the Stars filter "Any stars", "5 stars", "4 stars or more", "1 star or more", "No stars"; "Keys", "Keys on Bursts", "In Full screen: the same keys, and Esc or Space to close."; Compare's "Close to decide."; hints "**U** clear", "**1–5** stars".

## 10. Motion

- Only in answer to an action: a keep or set-aside mark animates in over 150 ms; cards re-flow with a 200 ms ease-out when a pile is done; the next pile slides in from the right (240 ms).
- No idle animation. `prefers-reduced-motion`: all transitions off.

## 11. Accessibility

- Real `<button>`, `<a>`, `<input>` + `<label>` only. Visible 2 px `--focus` ring, offset 2 px.
- Every photo has alt text (file name and state, e.g. "DSCF2042, our pick").
- Hit targets ≥ 40 px tall for buttons in the decision card.
- Screen-reader live region announces each decision and progress change.

## 12. Never

- A tinted or coloured background behind a photo.
- A third decision colour, or the suggestion styled like a decision.
- Centred narrow layouts with empty side margins.
- Gradient decoration, drop shadows on cards, emoji in the UI.
- Fonts loaded from the internet at runtime.
