"""Check the demo library through Culler's real scan (Ruling D9).

`check` compares what Culler found (`/piles`, `/copies`, `/soft`) with the plan: exactly the 6
planned bursts, our pick on frame 0 in each, exactly the 4 soft photos, exactly the 3 copy
sets, and no other pile. Every problem names the photo (Pexels id and page). A burst problem
gets one retune (stronger separation between its frames); anything else stops at once.
"""

from __future__ import annotations

import shutil
import tempfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.demo import app
from scripts.demo.library import BACKUP, Planned, plan_library, write_library
from scripts.demo.manifest import Manifest

SUMMARY = (
    "{bursts} bursts, {soft} soft photos, {copies} copy sets, our pick is frame 0 in every burst"
)


@dataclass(frozen=True)
class Problem:
    source: int  # the Pexels photo it is about
    page: str
    text: str
    burst: bool  # about a planned burst: worth the one retune

    def __str__(self) -> str:
        return f"photo {self.source} ({self.page}): {self.text}"


class VerifyFailed(Exception):
    def __init__(self, found: Sequence[str]) -> None:
        super().__init__("\n".join(found))
        self.found = list(found)


def _rel(card: Any) -> str:
    folder = str(card.get("folder") or "")
    return f"{folder}/{card['name']}" if folder else str(card["name"])


def problems(plan: Sequence[Planned], piles: Any, copies: Any, soft: Any) -> list[Problem]:
    by_rel = {p.rel: p for p in plan}
    found: list[Problem] = []

    def about(rel: str) -> Planned | None:
        return by_rel.get(rel)

    def names(rels: Any) -> str:
        return ", ".join(sorted(rels)) or "none"

    def unplanned(rels: set[str], what: str) -> None:
        sources = {p.source: p for rel in rels if (p := about(rel)) is not None}
        if not sources:
            found.append(Problem(0, "not a demo photo", f"{what}: {names(rels)}", False))
        for p in sources.values():
            found.append(Problem(p.source, p.page, f"{what}: {names(rels)}", False))

    # Bursts: the frames and soft extra frame of each burst photo, as one burst pile.
    bursts: dict[int, list[Planned]] = {}
    for p in plan:
        if p.kind == "frame" or (p.kind == "soft" and p.index > 0):
            bursts.setdefault(p.source, []).append(p)
    piles_by_set = {frozenset(_rel(c) for c in pile["photos"]): pile for pile in piles}
    matched: set[frozenset[str]] = set()
    for source, shots in bursts.items():
        want = frozenset(p.rel for p in shots)
        first = min(shots, key=lambda p: p.index)
        pile = piles_by_set.get(want)
        if pile is None:
            seen = [
                names({_rel(c) for c in pl["photos"]})
                for pl in piles
                if want & {_rel(c) for c in pl["photos"]}
            ]
            near = "; ".join(seen) or "none"
            text = f"burst {names(want)} is not one burst pile (Culler's piles with them: {near})"
            found.append(Problem(source, first.page, text, True))
            continue
        matched.add(want)
        if pile["kind"] != "burst":
            found.append(
                Problem(source, first.page, f"burst {names(want)} is a {pile['kind']} pile", True)
            )
        pick = next((c for c in pile["photos"] if c["id"] == pile["pick_photo_id"]), None)
        pick_rel = None if pick is None else _rel(pick)
        if pick_rel != first.rel:
            text = f"our pick is {pick_rel}, not frame 0 {first.rel}"
            found.append(Problem(source, first.page, text, True))
    copy_sets = {
        frozenset({p.rel, f"{BACKUP}/{p.rel.rsplit('/', 1)[-1]}"})
        for p in plan
        if p.kind == "copy" and not p.rel.startswith(BACKUP + "/")
    }
    for rels, pile in piles_by_set.items():
        if rels in copy_sets and pile["kind"] == "lookalikes":
            continue  # Culler joins each copy set into a stack by design (DECISIONS 2026-12-16)
        if rels not in matched:
            unplanned(set(rels), f"an unplanned {pile['kind']} pile")

    # Soft photos: exactly the planned four.
    soft_seen = Counter(_rel(c) for c in soft)
    soft_want = {p.rel for p in plan if p.kind == "soft"}
    for rel in sorted(soft_want - set(soft_seen)):
        p = by_rel[rel]
        text = f"{rel} is planned as soft, but Culler doesn't call it soft"
        found.append(Problem(p.source, p.page, text, p.index > 0))
    for rel in sorted(set(soft_seen) - soft_want):
        unplanned({rel}, "Culler calls it soft, not planned")

    # Copy sets: each copy and its backup, nothing else.
    copy_want: dict[frozenset[str], Planned] = {}
    for p in plan:
        if p.kind == "copy" and not p.rel.startswith(BACKUP + "/"):
            copy_want[frozenset({p.rel, f"{BACKUP}/{p.rel.rsplit('/', 1)[-1]}"})] = p
    copy_seen = {frozenset(_rel(c) for c in s["photos"]) for s in copies}
    for rels, p in copy_want.items():
        if rels not in copy_seen:
            found.append(Problem(p.source, p.page, f"{names(rels)} is not one copy set", False))
    for rels in copy_seen - set(copy_want):
        unplanned(set(rels), "an unplanned copy set")
    return found


def check(plan: Sequence[Planned], piles: Any, copies: Any, soft: Any) -> list[str]:
    """Everything that differs from the plan, each naming the photo (empty when all is well)."""
    return [str(p) for p in problems(plan, piles, copies, soft)]


def _scan(plan: Sequence[Planned], base: Path) -> tuple[Path, list[Problem], str]:
    """Write the plan into `base`/Photos, scan it with a real culler, compare."""
    app.assert_temp(base)
    root = base / "Photos"
    write_library(plan, root)
    with app.running_culler(base / "work") as address:
        library_id = app.scan(address, root)
        prefix = f"/api/libraries/{library_id}"
        piles = app.pages(address, prefix + "/piles", "piles")
        copies = app.pages(address, prefix + "/copies", "sets")
        soft = app.pages(address, prefix + "/soft", "soft")
    found = problems(plan, piles, copies, soft)
    kinds = Counter(p["kind"] for p in piles)
    summary = (
        f"Culler found {kinds['burst']} burst piles, {kinds['lookalikes']} lookalike piles, "
        f"{len(soft)} soft photos, {len(copies)} copy sets"
    )
    return root, found, summary


def build_and_verify(m: Manifest, *, keep: bool) -> Path | None:
    """Build the demo library in a fresh temp folder and check it through the real scan, with
    one retune for a burst that doesn't come out as planned. Returns the library's path when
    `keep`, else removes everything and returns None. Raises VerifyFailed with the problems."""
    plan = plan_library(m)
    stronger: frozenset[int] = frozenset()
    for attempt in (1, 2):
        base = Path(tempfile.mkdtemp(prefix="culler-demo-"))
        app.assert_temp(base)
        try:
            root, found, summary = _scan(plan, base)
        except BaseException:
            shutil.rmtree(base, ignore_errors=True)
            raise
        print(summary, flush=True)
        retune = {p.source for p in found if p.burst} - stronger
        if found and attempt == 1 and retune and all(p.burst for p in found):
            print("retuning burst(s) once: " + ", ".join(map(str, sorted(retune))), flush=True)
            shutil.rmtree(base, ignore_errors=True)
            stronger = frozenset(retune)
            plan = plan_library(m, stronger=stronger)
            continue
        if found:
            lines = [str(p) for p in found]
            if attempt == 2:
                lines.append("Even with stronger separation: swap these photos in the manifest.")
            if not keep:
                shutil.rmtree(base, ignore_errors=True)
            else:
                lines.append(f"kept: {root}")
            raise VerifyFailed(lines)
        bursts = sum(1 for p in plan if p.kind == "frame" and p.index == 0)
        soft = sum(1 for p in plan if p.kind == "soft")
        copies = sum(1 for p in plan if p.rel.startswith(BACKUP + "/"))
        print(SUMMARY.format(bursts=bursts, soft=soft, copies=copies), flush=True)
        if stronger:
            print("stronger separation used for: " + ", ".join(map(str, sorted(stronger))))
        if keep:
            return root
        shutil.rmtree(base, ignore_errors=True)
        return None
    raise AssertionError("unreachable")
