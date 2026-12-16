"""Download the real RAW samples in tests/data/raw_samples.json (raw.pixls.us, CC0).

    uv run python scripts/fetch_raw_samples.py              # download, check sha256
    uv run python scripts/fetch_raw_samples.py --record     # also decode and write results
    uv run python scripts/fetch_raw_samples.py --write-doc  # only regenerate docs/RAW_SUPPORT.md

Files go to the git-ignored .cache/raw-samples/<ext>/<sha256[:12]>-<file>. They are never
committed. Without --record a sha256 mismatch fails loudly. One download at a time, with a
generic User-Agent and a short pause between files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from culler.analyze.decode import ANALYSIS_EDGE, DecodeError, decode
from culler.analyze.rawmeta import read_raw_metadata
from culler.scan.pairing import role_of

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "tests" / "data" / "raw_samples.json"
CACHE = ROOT / ".cache" / "raw-samples"
DOC = ROOT / "docs" / "RAW_SUPPORT.md"
USER_AGENT = "raw-sample-fetcher/1.0 (python-urllib)"
PAUSE = 0.2  # seconds between downloads
TRIES = 4
_CHUNK = 1 << 20

Sample = dict[str, Any]
# Decoded.source -> the manifest's `expect`
EXPECT = {"embedded": "preview", "demosaic": "demosaic", "image": "image"}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(_CHUNK):
            h.update(block)
    return h.hexdigest()


def sample_path(sample: Sample, index: int, cache: Path = CACHE) -> Path:
    """Where a sample lives: named by its sha256 once recorded, by its index before that."""
    sha = sample.get("sha256")
    prefix = sha[:12] if isinstance(sha, str) else f"new{index:02d}"
    return cache / str(sample["ext"]) / f"{prefix}-{sample['file']}"


def _download(url: str, dest: Path) -> None:
    part = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, TRIES + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as resp, part.open("wb") as out:
                while block := resp.read(_CHUNK):
                    out.write(block)
            part.replace(dest)
            return
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404, 410) or attempt == TRIES:
                part.unlink(missing_ok=True)
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == TRIES:
                part.unlink(missing_ok=True)
                raise
        time.sleep(2**attempt)  # 2, 4, 8 s


def fetch(samples: list[Sample], *, record: bool) -> list[str]:
    """Download what's missing. Returns the problems found (empty when all is well)."""
    problems = []
    for index, sample in enumerate(samples):
        dest = sample_path(sample, index)
        want = sample.get("sha256")
        if dest.exists() and (want is None or sha256_of(dest) == want):
            continue
        print(f"downloading {sample['url']}", flush=True)
        try:
            _download(sample["url"], dest)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            problems.append(f"{sample['url']}: {exc}")
            continue
        finally:
            time.sleep(PAUSE)
        if want is not None and sha256_of(dest) != want and not record:
            problems.append(f"{dest.name}: sha256 mismatch (expected {want})")
    return problems


def record_one(path: Path) -> dict[str, Any]:
    """Decode a sample the way the app would and report what happened."""
    role = role_of(path.name) or "raw"
    result: dict[str, Any] = {"error": None}
    try:
        decoded = decode(path, role, ANALYSIS_EDGE)
    except DecodeError as exc:
        print(f"  unsupported: {exc}", flush=True)
        result.update(expect="unsupported", preview_edge=None, error=str(exc))
    else:
        result.update(expect=EXPECT[decoded.source], preview_edge=max(decoded.image.size))
    result["camera_found"] = read_raw_metadata(path).camera is not None
    return result


def record(samples: list[Sample]) -> None:
    for index, sample in enumerate(samples):
        path = sample_path(sample, index)
        sha = sha256_of(path)
        sample["sha256"] = sha
        final = sample_path(sample, index)
        if final != path:
            path.replace(final)
        print(f"{sample['ext']:>4} {sample['maker']} {sample['model']}", flush=True)
        sample.update(record_one(final))
        if sample["error"] is None:
            del sample["error"]


# --- docs/RAW_SUPPORT.md -----------------------------------------------------------------------

_LABEL = {
    "preview": "Embedded preview",
    "demosaic": "Demosaic",
    "image": "Read as an ordinary image",
    "unsupported": "Not supported",
}


def render_doc(manifest: dict[str, Any]) -> str:
    samples = sorted(manifest["samples"], key=lambda s: (s["ext"], s["maker"], s["model"]))
    lines = [
        "# RAW support",
        "",
        "<!-- Generated by `uv run python scripts/fetch_raw_samples.py --write-doc` from",
        "     tests/data/raw_samples.json. Don't edit by hand. -->",
        "",
        "Culler previews RAW files through LibRaw (via rawpy). Each row below is a real sample",
        "from [raw.pixls.us](https://raw.pixls.us/) (CC0) that the `raw_samples` tests decode",
        "on macOS, Windows and Linux in CI. A format or camera not listed here may still work:",
        "LibRaw reads many more cameras than we test.",
        "",
        "- **Embedded preview**: the camera stored a large enough preview image (640 px or more)",
        "  in the file. Culler shows it straight away, so these photos are about as fast as JPEGs.",
        "- **Demosaic**: there is no usable preview inside the file, so Culler develops the RAW",
        "  data itself. The first look at these photos is slower; after that it is cached.",
        "- **Capture time and camera from header**: read straight from the file. Where that is",
        '  "No", Culler uses the embedded preview\'s details if it has some. Those can lack',
        "  sub-second times, so fast bursts may be grouped less precisely; a file with neither",
        "  shows no capture time or camera and never joins a burst.",
        "- **Not supported**: LibRaw (the RAW library Culler uses) can't read the file. Culler",
        "  still lists it and can find exact copies of it, but can't show or measure it.",
        "",
        "| Maker | Model | Extension | Preview | Capture time and camera from header | Notes |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for s in samples:
        label = _LABEL.get(str(s.get("expect")), "Not tested yet")
        meta = "Yes" if s.get("camera_found") else "No"
        note = s.get("note") or (f"LibRaw: {s['error']}" if s.get("error") else "")
        row = [s["maker"], s["model"], f".{s['ext']}", label, meta, note]
        lines.append("| " + " | ".join(row) + " |")
    lines += [
        "",
        "## Recognised, not tested",
        "",
        "Culler recognises these extensions as RAW and hands them to LibRaw, but the public",
        "samples are too large to download in CI, so they have no row above:",
        "",
    ]
    lines += [f"- .{ext}" for ext in manifest.get("not_sampled_too_large", [])]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--record", action="store_true", help="decode and write results")
    parser.add_argument("--write-doc", action="store_true", help="only regenerate the doc")
    args = parser.parse_args(argv)

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if not args.write_doc:
        problems = fetch(manifest["samples"], record=args.record)
        if problems:
            print("\n".join(["problems:", *problems]), file=sys.stderr)
            return 1
        if args.record:
            record(manifest["samples"])
            text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
            MANIFEST.write_text(text, encoding="utf-8")
    if args.record or args.write_doc:
        DOC.write_text(render_doc(manifest), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
