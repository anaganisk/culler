"""Everything the screens show. Only adding a library writes, and only to the catalog."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, BinaryIO, Final, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi import Path as InPath
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, StrictStr
from starlette.types import Receive, Scope, Send

from culler import __version__
from culler.analyze.cache import cache_dir
from culler.analyze.decode import DecodeError
from culler.analyze.full import cached_full, full_path, full_source, open_checked
from culler.analyze.preview import CacheError, cached_preview, preview_path
from culler.catalog import browse
from culler.catalog.browse import PhotoCard, PhotoPage, PileKind
from culler.catalog.marks import KEEP, NONE, SET_ASIDE
from culler.paths import reachable
from culler.safety.holding import batches
from culler.safety.move import MOVE_LOCK
from culler.safety.notices import notices
from culler.server import folders
from culler.server.context import ServerContext
from culler.server.errors import ApiError
from culler.server.folders import FolderList
from culler.server.previews import PicturesBusy

log = logging.getLogger(__name__)

NO_PICTURE: Final = "Culler has no picture of this photo."
CACHE_FULL: Final = "Culler can't save pictures in its data folder. Check that the disk isn't full."

Mark = Literal["keep", "none", "set_aside"]
MARKS: Final[Mapping[int, Mark]] = {KEEP: "keep", NONE: "none", SET_ASIDE: "set_aside"}
FLAGS: Final[Mapping[str, int]] = {mark: flag for flag, mark in MARKS.items()}

_MAX_ID: Final = 2**63 - 1  # what SQLite can hold
Id = Annotated[int, InPath(ge=1, le=_MAX_ID)]
After = Annotated[int | None, Query(ge=1, le=_MAX_ID)]
PhotoLimit = Annotated[int, Query(ge=1, le=500)]
Month = Annotated[str | None, Query(pattern=r"^(\d{4}-(0[1-9]|1[0-2]))?$")]
PileLimit = Annotated[int, Query(ge=1, le=100)]
Stars = Annotated[int | None, Query(ge=0, le=5)]  # 0: none; 1 to 5: at least that many

Show = Literal["all", "keep", "set_aside", "none"]

_PICTURE_HEADERS: Final[Mapping[str, str]] = {"Cache-Control": "private, no-cache"}
_PIECE: Final = 64 * 1024  # a full-size picture is streamed in pieces of this many bytes

Json = dict[str, object]


class NewLibrary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: StrictStr


@contextmanager
def _found() -> Iterator[None]:
    """404 for an id the catalog doesn't know."""
    try:
        yield
    except browse.NotFound as exc:
        raise HTTPException(404) from exc


def photo_json(card: PhotoCard) -> Json:
    return {
        "id": card.id,
        "name": card.name,
        "folder": card.folder,
        "mark": MARKS[card.flag],
        "taken_at": card.taken_at,
        "camera": card.camera,
        "width": card.width,
        "height": card.height,
        "has_raw": card.has_raw,
        "has_thumb": card.thumb is not None,
        "pile_id": card.pile_id,
        "copy_set_id": card.copy_set_id,
        "error": card.error,
        "rating": card.rating,
    }


def _page_json(page: PhotoPage) -> Json:
    photos = [photo_json(p) for p in page.photos]
    return {"photos": photos, "next": page.next, "total": page.total}


def _cached(path: Path) -> Path:
    """The file, resolved, if it is in the cache folder: from nowhere else whatever the path
    says. Raises ApiError 404 if it isn't there."""
    try:
        real = path.resolve(strict=True)
        if real.is_relative_to(cache_dir().resolve()):
            return real
    except (OSError, RuntimeError, ValueError):  # gone, not a file, or no path at all
        pass
    raise ApiError(404, "no_picture", NO_PICTURE)


def _picture(path: Path) -> Response:
    """A JPEG from the cache folder."""
    try:
        data = _cached(path).read_bytes()
    except OSError as exc:  # gone since, or not a file
        raise ApiError(404, "no_picture", NO_PICTURE) from exc
    return Response(data, media_type="image/jpeg", headers=_PICTURE_HEADERS)


class _Streamed(StreamingResponse):
    """An open JPEG, sent in pieces as it is read, and closed when the answer ends or the
    client goes away."""

    def __init__(self, file: BinaryIO) -> None:
        self._file = file
        pieces = iter(lambda: file.read(_PIECE), b"")
        super().__init__(pieces, media_type="image/jpeg", headers=_PICTURE_HEADERS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._file.close()


def _streamed(path: Path) -> Response:
    """A full-size picture from the cache folder, streamed."""
    try:
        return _Streamed(_cached(path).open("rb"))
    except OSError as exc:  # gone since (trimmed), or not a file
        raise ApiError(404, "no_picture", NO_PICTURE) from exc


def router(ctx: ServerContext) -> APIRouter:
    api = APIRouter(prefix="/api")
    catalog = ctx.catalog

    @api.get("/status")
    def status() -> Json:
        return {"version": __version__, "run": ctx.run, "job": ctx.jobs.current()}

    @api.get("/libraries")
    def libraries() -> Json:
        return {
            "libraries": [
                {
                    **asdict(row),
                    "name": Path(row.root).name or row.root,  # a whole drive has no name
                    "reachable": reachable(Path(row.root)),
                }
                for row in browse.libraries(catalog.conn)
            ]
        }

    @api.post("/libraries")
    def add_library(body: NewLibrary) -> JSONResponse:
        library_id, new = folders.add(catalog, body.path)
        return JSONResponse({"id": library_id}, 201 if new else 200)

    @api.get("/folders")
    def list_folders(path: str | None = None) -> FolderList:
        return folders.list_folders(path)

    @api.get("/drives")
    def drives() -> dict[str, list[folders.Drive]]:
        return {"drives": folders.list_drives()}

    @api.get("/libraries/{library_id}/photos")
    def photos(
        library_id: Id,
        show: Show = "all",
        month: Month = None,
        camera: Annotated[str | None, Query()] = None,
        stars: Stars = None,
        after: After = None,
        limit: PhotoLimit = 200,
    ) -> Json:
        with _found():
            browse.check_library(catalog.conn, library_id)
            return _page_json(
                browse.photos_page(
                    catalog.conn,
                    library_id,
                    flag=FLAGS.get(show),
                    month=month,
                    camera=camera,
                    rating_at_least=stars or None,
                    no_stars=stars == 0,
                    after=after,
                    limit=limit,
                )
            )

    @api.get("/libraries/{library_id}/photo-filters")
    def photo_filters(library_id: Id, show: Show = "all") -> Json:
        with _found():
            browse.check_library(catalog.conn, library_id)
            found = browse.photo_filters(catalog.conn, library_id, flag=FLAGS.get(show))
        return {
            "months": [{"month": m, "count": n} for m, n in found.months],
            "no_time": found.no_time,
            "cameras": [{"camera": c, "count": n} for c, n in found.cameras],
            "no_camera": found.no_camera,
            "ratings": [{"rating": r, "count": n} for r, n in found.ratings],
        }

    @api.get("/photos/{photo_id}")
    def photo(photo_id: Id) -> Json:
        with _found():
            found = browse.photo(catalog.conn, photo_id)
        return {
            **photo_json(found.photo),
            "files": [
                {"rel_path": f.rel_path, "role": f.role, "size": f.size} for f in found.files
            ],
            "sharpness": found.sharpness,
            "highlights": found.highlights,
            "shadows": found.shadows,
            "noise": found.noise,
            "sharp_tiles": found.sharp_tiles,
        }

    @api.get("/photos/{photo_id}/thumb")
    def thumb(photo_id: Id) -> Response:
        with _found():
            rel = browse.thumb(catalog.conn, photo_id)
        if rel is None:
            raise ApiError(404, "no_picture", NO_PICTURE)
        return _picture(cache_dir().joinpath(*rel.split("/")))

    @api.get("/photos/{photo_id}/preview")
    def preview(photo_id: Id) -> Response:
        with _found():
            browse.is_held(catalog.conn, photo_id)  # only to know that the photo is there
        try:
            path = cached_preview(catalog, photo_id)
            if path is None:
                with ctx.previews.turn():  # looks at the file again: it may have waited
                    path = preview_path(catalog, photo_id)
        except KeyError as exc:  # held, gone, or not safe to open
            raise ApiError(404, "no_picture", NO_PICTURE) from exc
        except DecodeError as exc:
            raise ApiError(422, "unreadable", str(exc)) from exc
        except PicturesBusy as exc:
            raise ApiError(503, "busy_pictures", str(exc)) from exc
        except CacheError as exc:
            log.warning("Can't save a preview: %s", exc)
            raise ApiError(503, "cache_full", CACHE_FULL) from exc
        return _picture(path)

    @api.get("/photos/{photo_id}/full")
    def full(photo_id: Id) -> Response:
        """The photo at full size: a JPEG passed on as it is, anything else made once."""
        with _found():
            browse.is_held(catalog.conn, photo_id)  # only to know that the photo is there
        try:
            original = full_source(catalog, photo_id)
            if original is not None:
                # Opened again, and streamed only if it is still the file checked (KeyError).
                return _Streamed(open_checked(original))
            path = cached_full(catalog, photo_id)
            if path is None:
                with ctx.previews.turn():  # looks at the file again: it may have waited
                    path = full_path(catalog, photo_id)
        except KeyError as exc:  # held, gone, replaced, or not safe to open
            raise ApiError(404, "no_picture", NO_PICTURE) from exc
        except DecodeError as exc:
            raise ApiError(422, "unreadable", str(exc)) from exc
        except PicturesBusy as exc:
            raise ApiError(503, "busy_pictures", str(exc)) from exc
        except CacheError as exc:
            log.warning("Can't save a full-size picture: %s", exc)
            raise ApiError(503, "cache_full", CACHE_FULL) from exc
        return _streamed(path)

    @api.get("/libraries/{library_id}/piles")
    def piles(
        library_id: Id,
        kind: PileKind | None = None,
        after: After = None,
        limit: PileLimit = 20,
        left_only: bool = False,
    ) -> Json:
        with _found():
            browse.check_library(catalog.conn, library_id)
        page = browse.piles_page(
            catalog.conn, library_id, kind=kind, after=after, limit=limit, left_only=left_only
        )
        return {
            "piles": [
                {
                    "id": pile.id,
                    "kind": pile.kind,
                    "pick_photo_id": pile.pick_photo_id,
                    "left": pile.left,
                    "place": pile.place,
                    "photos": [
                        {
                            **photo_json(m.photo),
                            "score": m.score,
                            "sharpness": m.measures.sharpness,
                            "highlights": m.measures.highlights,
                            "shadows": m.measures.shadows,
                            "note": m.note.note,
                            "line": m.note.line,
                        }
                        for m in pile.photos
                    ],
                }
                for pile in page.piles
            ],
            "next": page.next,
            "total": page.total,
            "left": page.left,
        }

    @api.get("/libraries/{library_id}/copies")
    def copies(
        library_id: Id, after: After = None, limit: PileLimit = 20, left_only: bool = False
    ) -> Json:
        with _found():
            browse.check_library(catalog.conn, library_id)
        page = browse.copies_page(
            catalog.conn, library_id, after=after, limit=limit, left_only=left_only
        )
        return {
            "sets": [
                {
                    "id": copy_set.id,
                    "keeper_photo_id": copy_set.keeper_photo_id,
                    "place": copy_set.place,
                    "left": copy_set.left,
                    "why": copy_set.why,
                    "photos": [{**photo_json(m.photo), "bytes": m.bytes} for m in copy_set.photos],
                }
                for copy_set in page.sets
            ],
            "next": page.next,
            "total": page.total,
            "left": page.left,
            "bytes_back": page.bytes_back,
        }

    @api.get("/libraries/{library_id}/soft")
    def soft(
        library_id: Id, after: After = None, limit: PileLimit = 20, left_only: bool = False
    ) -> Json:
        with _found():
            browse.check_library(catalog.conn, library_id)
        page = browse.soft_page(
            catalog.conn, library_id, after=after, limit=limit, left_only=left_only
        )
        return {
            "soft": [
                {
                    **photo_json(s.photo),
                    "place": s.place,
                    "left": s.left,
                    "why": s.why,
                    "line": s.line,
                    "pile_kind": s.pile_kind,
                    "sharpest": None if s.sharpest is None else photo_json(s.sharpest),
                }
                for s in page.photos
            ],
            "next": page.next,
            "total": page.total,
            "left": page.left,
        }

    @api.get("/libraries/{library_id}/holding")
    def holding(library_id: Id) -> Json:
        with _found():
            browse.check_library(catalog.conn, library_id)
        with browse.one_moment(catalog.conn):
            rows = batches(catalog, library_id)
            held = browse.held_photos(catalog.conn, [batch.id for batch in rows])
        return {
            "batches": [
                {
                    "id": batch.id,
                    "created_at": batch.created_at,
                    "state": batch.state,
                    "photo_count": batch.photo_count,
                    "total_bytes": batch.total_bytes,
                    "contents": browse.contents_of(batch.id, held[batch.id]),
                }
                for batch in rows
            ]
        }

    @api.get("/batches/{batch_id}/photos")
    def batch_photos(batch_id: Id, after: After = None, limit: PhotoLimit = 200) -> Json:
        with _found():
            page = browse.batch_photos_page(catalog.conn, batch_id, after=after, limit=limit)
        return {**_page_json(page), "contents": page.contents}

    @api.get("/libraries/{library_id}/notices")
    def library_notices(library_id: Id) -> Json:
        with _found():
            browse.check_library(catalog.conn, library_id)
        # `notices` waits for the move lock, which a removal keeps until it is done. So look
        # for a removal first, and again for as long as someone else has the lock.
        while not ctx.jobs.removal_running():
            if MOVE_LOCK.acquire(timeout=0.1):
                try:
                    found = notices(catalog, library_id)
                finally:
                    MOVE_LOCK.release()
                return {"busy": False, "notices": [asdict(n) for n in found]}
        return {"busy": True, "notices": []}

    return api
