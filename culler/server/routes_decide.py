"""Deciding: marks, stars, Keep our pick, and preferences."""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from culler.catalog import marks, preferences
from culler.catalog.browse import NotFound
from culler.catalog.preferences import Preferences, Theme
from culler.server.context import ServerContext
from culler.server.errors import ApiError
from culler.server.routes_read import FLAGS, Id, Mark

PILE_CHANGED: Final = "This pile changed. Look at it again."
COPIES_CHANGED: Final = "These copies changed. Look at them again."
PICK_SET_ASIDE: Final = "You set our pick aside. Choose one to keep first."

PhotoId = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]  # what SQLite can hold


class NewMark(BaseModel):
    model_config = ConfigDict(extra="forbid")

    photo_ids: Annotated[list[PhotoId], Field(min_length=1, max_length=10_000)]
    mark: Mark


class NewRating(BaseModel):
    model_config = ConfigDict(extra="forbid")

    photo_ids: Annotated[list[PhotoId], Field(min_length=1, max_length=1_000)]
    rating: Annotated[int, Field(strict=True, ge=0, le=5)]  # stars; 0 for none


class SeenPile(BaseModel):
    """The pile as the user saw it. Its size has no limit, because a pile's doesn't either."""

    model_config = ConfigDict(extra="forbid")

    pick_photo_id: PhotoId
    photo_ids: Annotated[list[PhotoId], Field(min_length=1)]


class SeenCopies(BaseModel):
    """The copies as the user saw them, and the one they keep."""

    model_config = ConfigDict(extra="forbid")

    photo_id: PhotoId
    photo_ids: Annotated[list[PhotoId], Field(min_length=1)]


class NewPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme: Theme


def router(ctx: ServerContext) -> APIRouter:
    api = APIRouter(prefix="/api")

    @api.post("/photos/mark")
    def mark(body: NewMark) -> dict[str, int]:
        try:
            with ctx.jobs.marking():
                changed = marks.mark_photos(ctx.catalog, body.photo_ids, FLAGS[body.mark])
        except NotFound as exc:
            raise HTTPException(404) from exc
        return {"changed": changed}

    @api.post("/photos/rate")
    def rate(body: NewRating) -> dict[str, int]:
        try:
            with ctx.jobs.marking():
                changed = marks.rate_photos(ctx.catalog, body.photo_ids, body.rating)
        except NotFound as exc:
            raise HTTPException(404) from exc
        return {"changed": changed}

    @api.post("/piles/{pile_id}/keep-pick")
    def keep_pick(pile_id: Id, body: SeenPile) -> marks.KeepPickResult:
        try:
            with ctx.jobs.marking():
                return marks.keep_pick(ctx.catalog, pile_id, body.pick_photo_id, body.photo_ids)
        except marks.PileChanged as exc:
            raise ApiError(409, "pile_changed", PILE_CHANGED) from exc
        except marks.PickSetAside as exc:
            raise ApiError(409, "pick_set_aside", PICK_SET_ASIDE) from exc

    @api.post("/copy-sets/{set_id}/keep")
    def keep_copy(set_id: Id, body: SeenCopies) -> marks.KeepPickResult:
        try:
            with ctx.jobs.marking():
                return marks.keep_copy(ctx.catalog, set_id, body.photo_id, body.photo_ids)
        except marks.CopiesChanged as exc:
            raise ApiError(409, "copies_changed", COPIES_CHANGED) from exc

    @api.get("/preferences")
    def get_preferences() -> Preferences:
        return preferences.load(ctx.catalog)

    @api.put("/preferences")
    def put_preferences(body: NewPreferences) -> Preferences:
        prefs = Preferences(theme=body.theme)
        preferences.save(ctx.catalog, prefs)
        return prefs

    return api
