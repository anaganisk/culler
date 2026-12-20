"""A made-up Culler for the Holding area and its dialogs: libraries, plans, moves, batches, Put
them back, Empty and notices. Its answers, refusals too, are the server's own codes and words
(culler/server/routes_remove.py, routes_read.py, jobs.py, culler/safety/). Nothing here touches
a file."""

from __future__ import annotations

import copy
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Page, Route

from culler.catalog.browse import contents_of
from culler.paths import LibraryUnreachable
from culler.safety.holding import NOT_IN_BATCH
from culler.server import errors, jobs, routes_remove
from tests.browser.helpers import picture

Json = dict[str, Any]

# The server's refusals, as it sends them.
INVALID: Final = {"error": {"code": "invalid", "message": errors.INVALID}}
NOT_FOUND: Final = {"error": {"code": "not_found", "message": "Culler can't find that."}}
BUSY: Final = {"error": {"code": "busy", "message": jobs.BUSY}}
PLAN_GONE: Final = {"error": {"code": "plan_gone", "message": routes_remove.PLAN_GONE}}
BATCH_CHANGED: Final = {"error": {"code": "batch_changed", "message": routes_remove.BATCH_CHANGED}}
EXPIRED: Final = "This plan has expired. Make a new one."  # as culler/safety/move.py says it
WRONG_COUNT: Final = "Type {n} to confirm."  # the same
PLAN_TTL_S: Final = 15 * 60

TOP: Final = 2**63 - 1  # the largest id SQLite holds


def refused(message: str) -> Json:
    """A PlanError, as errors.py answers it (409)."""
    return {"error": {"code": "refused", "message": message}}


def a_plan(
    count: int,
    *,
    first: int = 1,
    files_each: int = 2,
    total_bytes: int | None = None,
    blocked: list[Json] | None = None,
) -> Json:
    """A plan as POST /plan answers it, without its id (the world gives each one its own):
    `count` photos from id `first`, each a JPEG and a RAF."""
    total = total_bytes if total_bytes is not None else count * 26_000_000
    each = total // count if count else 0
    photos = [
        {
            "photo_id": photo_id,
            "name": f"DSCF{photo_id:04d}.JPG",
            "files": [
                {"rel_path": f"2024/Wedding/DSCF{photo_id:04d}.{ext}", "size": each // files_each}
                for ext in ("JPG", "RAF", "XMP", "MOV")[:files_each]
            ],
        }
        for photo_id in range(first, first + count)
    ]
    return {
        "photo_count": count,
        "file_count": count * files_each,
        "total_bytes": total,
        "photos": photos,
        "blocked": blocked or [],
    }


def blocked(photo_id: int, name: str | None, reason: str) -> Json:
    return {"photo_id": photo_id, "name": name, "reason": reason}


def held_photo(photo_id: int, *, size: int = 26_000_000, **changes: object) -> Json:
    """A photo in a batch, as GET /batches/{id}/photos has it (routes_read.photo_json), with the
    size of its held files in `bytes` (the world's own; not sent)."""
    return {
        "id": photo_id,
        "name": f"DSCF{photo_id:04d}.JPG",
        "folder": "2024/Wedding",
        "mark": "set_aside",
        "rating": 0,
        "taken_at": f"2024-06-01 07:{photo_id // 60 % 60:02d}:{photo_id % 60:02d}.250",
        "camera": "FUJIFILM X-T5",
        "width": 6240,
        "height": 4160,
        "has_raw": True,
        "has_thumb": True,
        "pile_id": None,
        "copy_set_id": None,
        "error": None,
        "bytes": size,
        **changes,
    }


def a_batch(batch_id: int, created_at: float, photos: list[Json], state: str = "held") -> Json:
    """A batch of the world: its photos are those it holds."""
    return {"id": batch_id, "created_at": created_at, "state": state, "photos": photos}


def a_job(job_id: int, kind: str, library_id: int | None, state: str = "running") -> Json:
    """A job as GET /api/job has it (jobs.JobStatus)."""
    return {
        "id": job_id,
        "kind": kind,
        "library_id": library_id,
        "state": state,
        "step": None,
        "done": 0,
        "total": 0,
        "stoppable": False,
        "result": None,
        "error": None,
        "unreachable": False,
    }


def _taken(photo: Json) -> tuple[str, int]:
    """Where a photo is in a batch's pages: when it was taken, then its id; no time, last."""
    return (photo["taken_at"] or "~", photo["id"])


def _strict_int(value: object) -> bool:
    return type(value) is int


def _photo_ids(body: object) -> bool:
    """As routes_remove.SomePhotos: exactly `photo_ids`, null or a list of photo ids."""
    if not isinstance(body, dict) or set(body) != {"photo_ids"}:
        return False
    ids = body["photo_ids"]
    return ids is None or (
        isinstance(ids, list)
        and len(ids) <= 100_000
        and all(_strict_int(i) and 1 <= i <= TOP for i in ids)
    )


class HoldWorld:
    """What the server says, until the test changes it. Each library comes with its batches
    (`a_batch`); `planned[library]` is the plan the next POST /plan makes (`a_plan`). Every POST
    body goes into `sent` as (path, body), before any check.

    A job that starts ends at once, unless `hold_jobs`: then it runs until `finish()`. A move
    fails as the server's does for a plan in `expired` or a wrong count; a move or a Put them
    back ends as `ending` says, if it is set; the photos in `skip` (id -> reason) stay where
    they are. Moving makes a batch; Put them back and Empty take the photos out of it, but
    those in `stay` (id -> reason); a photo asked to be put back that the batch doesn't hold
    isn't in it, as the server says (NOT_IN_BATCH). An Empty ends as `ending` says too, if it
    is set."""

    def __init__(self, page: Page, *libraries: tuple[Json, list[Json]]) -> None:
        self.page = page
        self.libraries = [copy.deepcopy(row) for row, _ in libraries]
        self.batches = {row["id"]: copy.deepcopy(batches) for row, batches in libraries}
        # Every photo each batch ever held, by id: a page may start after one put back since.
        self._ever: dict[int, dict[int, Json]] = {}
        for batches in self.batches.values():
            for batch in batches:
                self._remember(batch)
        self.notices: dict[int, list[Json]] = {row["id"]: [] for row, _ in libraries}
        self.planned: dict[int, Json] = {}
        self.plans: dict[str, Json] = {}  # by id, as answered, with "library_id" and "used"
        self.expired: set[str] = set()
        self.skip: dict[int, str] = {}
        self.stay: dict[int, str] = {}
        self.job: Json | None = None
        self.hold_jobs = False
        self.ending: Json | None = None  # what the next move or put back ends with, if set
        self.sent: list[tuple[str, Any]] = []  # the body as sent, JSON or not
        self._ending: Json | None = None  # what the running job ends with
        self._ids = 0  # jobs
        self._plan_ids = 0  # plans: never one used before, even after `plans` is cleared
        self._now = datetime(2024, 12, 18, 15, 42).timestamp()
        page.clock.set_fixed_time(datetime(2024, 12, 18, 16, 0))  # 2024 is this year
        page.route("**/api/libraries", self._libraries)
        page.route("**/api/job", lambda route: route.fulfill(json={"job": self.job}))
        page.route(re.compile(r"/api/libraries/\d+/plan$"), self._plan)
        page.route(re.compile(r"/api/plans/[^/]+/confirm$"), self._confirm)
        page.route(re.compile(r"/api/libraries/\d+/holding$"), self._holding)
        page.route(re.compile(r"/api/libraries/\d+/notices$"), self._notices)
        page.route(re.compile(r"/api/batches/\d+/photos(\?|$)"), self._batch_photos)
        page.route(re.compile(r"/api/batches/\d+/put-back$"), self._put_back)
        page.route(re.compile(r"/api/batches/\d+/empty$"), self._empty)
        page.route(re.compile(r"/api/photos/\d+/thumb$"), self._thumb)
        # What the libraries are loaded with (libraries.js): no piles, copies or soft photos here.
        page.route(re.compile(r"/api/libraries/\d+/piles\?"), self._no_piles)
        page.route(re.compile(r"/api/libraries/\d+/copies\?"), self._no_copies)
        page.route(re.compile(r"/api/libraries/\d+/soft\?"), self._no_soft)

    # --- What the test asks ------------------------------------------------------------------

    def posted(self, kind: str) -> list[Json]:
        """The bodies sent to paths that end in `kind`, such as "confirm" or "plan"."""
        return [body for path, body in self.sent if path.endswith(f"/{kind}")]

    def finish(self) -> None:
        """The running job ends, as it was going to."""
        assert self.job is not None and self._ending is not None
        self.job = self._ending
        self._ending = None

    def library(self, library_id: int) -> Json:
        return next(row for row in self.libraries if row["id"] == library_id)

    def batch_row(self, batch: Json) -> Json:
        """A batch as GET /holding has it."""
        photos = batch["photos"]
        return {
            "id": batch["id"],
            "created_at": batch["created_at"],
            "state": batch["state"],
            "photo_count": len(photos),
            "total_bytes": sum(photo["bytes"] for photo in photos),
            "contents": contents_of(batch["id"], [photo["id"] for photo in photos]),
        }

    def _remember(self, batch: Json) -> None:
        ever = self._ever.setdefault(batch["id"], {})
        ever.update({photo["id"]: photo for photo in batch["photos"]})

    # --- Answers -------------------------------------------------------------------------------

    def _libraries(self, route: Route) -> None:
        rows = []
        for row in self.libraries:
            held = sum(len(batch["photos"]) for batch in self.batches[row["id"]])
            rows.append({**row, "held": held})
        route.fulfill(json={"libraries": rows})

    def _record(self, route: Route) -> Json | None:
        """The body, recorded; None (answered 422, as the server) if it isn't a JSON object."""
        path = urlparse(route.request.url).path
        try:
            body = route.request.post_data_json
        except ValueError:
            body = None
        self.sent.append((path, body))
        if not isinstance(body, dict):
            route.fulfill(status=422, json=INVALID)
            return None
        return body

    def _library_id(self, route: Route) -> int | None:
        library_id = int(urlparse(route.request.url).path.split("/")[3])
        if library_id not in self.batches:
            route.fulfill(status=404, json=NOT_FOUND)
            return None
        return library_id

    def _batch(self, route: Route) -> tuple[int, Json] | None:
        """The batch's library and the batch, or None after a 404 as the server's."""
        batch_id = int(urlparse(route.request.url).path.split("/")[3])
        for library_id, batches in self.batches.items():
            for batch in batches:
                if batch["id"] == batch_id:
                    return library_id, batch
        route.fulfill(status=404, json=NOT_FOUND)
        return None

    def _unreachable(self, route: Route, library_id: int) -> bool:
        """Refuses (409) if the library's drive isn't there, as `needs_drive`."""
        row = self.library(library_id)
        if row.get("reachable", True):
            return False
        message = str(LibraryUnreachable(Path(row["root"])))
        route.fulfill(status=409, json={"error": {"code": "unreachable", "message": message}})
        return True

    def _running(self) -> bool:
        return self.job is not None and self.job["state"] in ("running", "stopping")

    def _start(self, route: Route, kind: str, library_id: int, ending: Json) -> None:
        """Answers 202 with the job that starts, which ends as `ending` says (state, result,
        error)."""
        self._ids += 1
        started = a_job(self._ids, kind, library_id)
        route.fulfill(status=202, json=started)
        finished = {**started, **ending}
        if self.hold_jobs:
            self.job, self._ending = started, finished
        else:
            self.job = finished

    def _plan(self, route: Route) -> None:
        body = self._record(route)
        if body is None:
            return
        if not _photo_ids(body):
            route.fulfill(status=422, json=INVALID)
            return
        library_id = self._library_id(route)
        if library_id is None or self._unreachable(route, library_id):
            return
        if self._running():
            route.fulfill(status=409, json=BUSY)
            return
        made = copy.deepcopy(self.planned.get(library_id, a_plan(0)))
        self._plan_ids += 1
        plan_id = f"{self._plan_ids:032x}"
        answer = {"id": plan_id, **made, "expires_at": self._now + PLAN_TTL_S}
        answer = {key: answer[key] for key in PLAN_KEYS}
        self.plans[plan_id] = {**copy.deepcopy(answer), "library_id": library_id, "used": False}
        route.fulfill(json=answer)

    def _confirm(self, route: Route) -> None:
        body = self._record(route)
        if body is None:
            return
        if set(body) != {"typed_count"} or not _strict_int(body["typed_count"]):
            route.fulfill(status=422, json=INVALID)
            return
        plan_id = urlparse(route.request.url).path.split("/")[3]
        plan = self.plans.get(plan_id)
        if plan is None:
            route.fulfill(status=404, json=PLAN_GONE)
            return
        if plan["used"]:
            route.fulfill(status=409, json=refused(routes_remove.PLAN_USED))
            return
        if plan["photo_count"] == 0:
            route.fulfill(status=409, json=refused(routes_remove.NOTHING_TO_MOVE))
            return
        library_id = plan["library_id"]
        if self._unreachable(route, library_id):
            return
        if self._running():
            route.fulfill(status=409, json=BUSY)
            return
        if self.ending is not None:
            ending, self.ending = self.ending, None
        elif plan_id in self.expired:
            ending = {"state": "failed", "error": EXPIRED}
        elif body["typed_count"] != plan["photo_count"]:
            ending = {"state": "failed", "error": WRONG_COUNT.format(n=plan["photo_count"])}
        else:
            ending = {"state": "done", "result": self._move(plan)}
        self._start(route, "move", library_id, ending)

    def _move(self, plan: Json) -> Json:
        plan["used"] = True
        moving = [p for p in plan["photos"] if p["photo_id"] not in self.skip]
        skipped = [
            blocked(p["photo_id"], p["name"], self.skip[p["photo_id"]])
            for p in plan["photos"]
            if p["photo_id"] in self.skip
        ]
        if not moving:
            return {"batch_id": None, "moved": [], "skipped": skipped}
        batches = self.batches[plan["library_id"]]
        batch_id = max((b["id"] for bs in self.batches.values() for b in bs), default=0) + 1
        photos = [
            held_photo(p["photo_id"], name=p["name"], size=sum(f["size"] for f in p["files"]))
            for p in moving
        ]
        self._now += 60
        batches.insert(0, a_batch(batch_id, self._now, photos))
        self._remember(batches[0])
        # As the server counts them: set-aside photos still in place, no longer these.
        row = self.library(plan["library_id"])
        row["set_aside"] = max(0, row["set_aside"] - len(photos))
        row["set_aside_bytes"] = max(0, row["set_aside_bytes"] - sum(p["bytes"] for p in photos))
        moved = [p["photo_id"] for p in moving]
        return {"batch_id": batch_id, "moved": moved, "skipped": skipped}

    def _holding(self, route: Route) -> None:
        library_id = self._library_id(route)
        if library_id is None:
            return
        rows = [self.batch_row(b) for b in self.batches[library_id] if b["photos"]]
        rows.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
        route.fulfill(json={"batches": rows})

    def _notices(self, route: Route) -> None:
        library_id = self._library_id(route)
        if library_id is None:
            return
        # As the server: while a removal runs, or an update moves photos (its "recover" step).
        job = self.job if self._running() else None
        busy = job is not None and (job["kind"] in jobs.REMOVALS or job["step"] == jobs.RECOVER)
        notices = [] if busy else copy.deepcopy(self.notices[library_id])
        route.fulfill(json={"busy": busy, "notices": notices})

    def _batch_photos(self, route: Route) -> None:
        asked = {k: v[0] for k, v in parse_qs(urlparse(route.request.url).query).items()}
        after, limit = asked.get("after", "1"), asked.get("limit", "200")
        if not (after.isdigit() and 1 <= int(after) <= TOP and limit.isdigit()):
            route.fulfill(status=422, json=INVALID)
            return
        if not 1 <= int(limit) <= 500:
            route.fulfill(status=422, json=INVALID)
            return
        found = self._batch(route)
        if found is None:
            return
        _, batch = found
        # As the server: in the order taken, then by id; photos without a time last.
        photos = sorted(batch["photos"], key=_taken)
        if "after" in asked:
            ever = self._ever.get(batch["id"], {})
            current = {photo["id"]: photo for photo in batch["photos"]}
            cursor = current.get(int(asked["after"])) or ever.get(int(asked["after"]))
            if cursor is None:  # never in this batch
                route.fulfill(status=404, json=NOT_FOUND)
                return
            chosen = [photo for photo in photos if _taken(photo) > _taken(cursor)]
        else:
            chosen = photos
        page = chosen[: int(limit)]
        route.fulfill(
            json={
                "photos": [{k: v for k, v in p.items() if k != "bytes"} for p in page],
                "next": page[-1]["id"] if len(chosen) > len(page) else None,
                "total": len(photos),
                "contents": self.batch_row(batch)["contents"],
            }
        )

    def _put_back(self, route: Route) -> None:
        body = self._record(route)
        if body is None:
            return
        if not _photo_ids(body):
            route.fulfill(status=422, json=INVALID)
            return
        found = self._batch(route)
        if found is None:
            return
        library_id, batch = found
        if self._unreachable(route, library_id):
            return
        if self._running():
            route.fulfill(status=409, json=BUSY)
            return
        if self.ending is not None:
            ending, self.ending = self.ending, None
            self._start(route, "put_back", library_id, ending)
            return
        held = {photo["id"]: photo for photo in batch["photos"]}
        asked = body["photo_ids"]
        wanted = list(held) if asked is None else list(dict.fromkeys(asked))
        restored = [pid for pid in wanted if pid in held and pid not in self.stay]
        # As put_back says it: a photo asked for that the batch doesn't hold (put back or
        # emptied meanwhile) isn't in it; one that is held stays for its reason in `stay`.
        ever = self._ever.get(batch["id"], {})
        not_restored = [
            blocked(pid, held[pid]["name"], self.stay[pid])
            if pid in held
            else blocked(pid, ever[pid]["name"] if pid in ever else None, NOT_IN_BATCH)
            for pid in wanted
            if pid not in held or pid in self.stay
        ]
        batch["photos"] = [p for p in batch["photos"] if p["id"] not in restored]
        result = {"restored": restored, "not_restored": not_restored}
        self._start(route, "put_back", library_id, {"state": "done", "result": result})

    def _empty(self, route: Route) -> None:
        body = self._record(route)
        if body is None:
            return
        good = (
            set(body) <= {"typed", "photo_count", "contents", "permanent"}
            and {"typed", "photo_count", "contents"} <= set(body)
            and isinstance(body["typed"], str)
            and _strict_int(body["photo_count"])
            and isinstance(body["contents"], str)
            and isinstance(body.get("permanent", False), bool)
        )
        if not good:
            route.fulfill(status=422, json=INVALID)
            return
        found = self._batch(route)
        if found is None:
            return
        library_id, batch = found
        if body["typed"] != "empty":
            route.fulfill(status=409, json=refused(routes_remove.TYPE_EMPTY))
            return
        if self._unreachable(route, library_id):
            return
        if self._running():
            route.fulfill(status=409, json=BUSY)
            return
        row = self.batch_row(batch)
        if (row["photo_count"], row["contents"]) != (body["photo_count"], body["contents"]):
            route.fulfill(status=409, json=BATCH_CHANGED)
            return
        if self.ending is not None:
            ending, self.ending = self.ending, None
            self._start(route, "empty", library_id, ending)
            return
        emptied = [p["id"] for p in batch["photos"] if p["id"] not in self.stay]
        refusals = [
            blocked(p["id"], p["name"], self.stay[p["id"]])
            for p in sorted(batch["photos"], key=lambda photo: photo["id"])
            if p["id"] in self.stay
        ]
        batch["photos"] = [p for p in batch["photos"] if p["id"] not in emptied]
        result = {"emptied": emptied, "refused": refusals}
        self._start(route, "empty", library_id, {"state": "done", "result": result})

    def _no_piles(self, route: Route) -> None:
        if self._library_id(route) is not None:
            route.fulfill(json={"piles": [], "next": None, "total": 0, "left": 0})

    def _no_copies(self, route: Route) -> None:
        if self._library_id(route) is not None:
            answer: Json = {"sets": [], "next": None, "total": 0, "left": 0, "bytes_back": 0}
            route.fulfill(json=answer)

    def _no_soft(self, route: Route) -> None:
        if self._library_id(route) is not None:
            route.fulfill(json={"soft": [], "next": None, "total": 0, "left": 0})

    def _thumb(self, route: Route) -> None:
        photo = int(route.request.url.split("/")[-2])
        route.fulfill(body=picture(photo), content_type="image/jpeg")


# The keys of a plan, in the server's order.
PLAN_KEYS: Final = (
    "id",
    "photo_count",
    "file_count",
    "total_bytes",
    "expires_at",
    "photos",
    "blocked",
)
