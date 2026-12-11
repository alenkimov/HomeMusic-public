"""Tags of tracks (app/tags.py): the list of them, a track's tags, putting them on and taking them off."""

from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import tags
from app.api.schemas.common import OkOut
from app.auth import current_user
from app.db import get_session
from app.made import Made
from app.models.accounts import User
from app.models.tags import TagGroup, TagMark, TagSelection
from app.schema import Schema

router = APIRouter(prefix="/api/tags", tags=["tags"])


class TagOut(Schema):
    id: int
    group: TagGroup
    name: str
    code: str | None = None  # of a language («ja»), «instrumental»
    emoji: str | None = None  # optional icon: user-chosen (own) or country flag (lang)
    count: int = 0  # library tracks that have it


class TagGroupOut(Schema):
    id: TagGroup
    title: str
    tags: list[TagOut]


class TagsOut(Schema):
    groups: list[TagGroupOut]  # written as `tags.catalog` makes them
    map: dict[int, list[int]]  # track (the Hub's id) -> its tags


class TagCreateIn(Schema):
    name: str = Field(min_length=1, max_length=64)
    emoji: str | None = Field(default=None, max_length=16)


class TagAssignIn(Schema):
    track_ids: list[int] = Field(min_length=1, max_length=50_000)  # all of «Любимое» picked, as many as it has
    add: list[int] = Field(default_factory=list, max_length=100)
    remove: list[int] = Field(default_factory=list, max_length=100)


# the answers for each user, by the version of what they are made of (`tags.version`, `tags.sources_version`): asked
# whenever a page opens and by every open page each time a track joins the library; unchanged, not made again
_made: Made[bytes] = Made()
_sources_made: Made[bytes] = Made()


def _etag(kind: str, version: str) -> str:
    return f'W/"{kind}-{hashlib.blake2b(version.encode(), digest_size=12).hexdigest()}"'


def _unchanged(request: Request | None, tag: str) -> bool:
    return request is not None and tag in [x.strip() for x in request.headers.get("if-none-match", "").split(",")]


async def _out(s: AsyncSession, user: User, request: Request | None = None) -> Response:
    """`TagsOut`, written once per version of the user's tags; asked again with that version (`If-None-Match`): 304."""
    version = await tags.version(s, user.id)
    tag = _etag("tags", version)
    headers = {"etag": tag, "cache-control": "no-cache, private"}
    if _unchanged(request, tag):
        return Response(status_code=304, headers=headers)

    async def make() -> bytes:
        groups = json.dumps((await tags.catalog(s, user.id))["groups"], ensure_ascii=False, separators=(",", ":"))
        return f'{{"groups":{groups},"map":{await tags.map_json(s, user.id)}}}'.encode()

    return Response(await _made.get(user.id, version, make), media_type="application/json", headers=headers)


@router.get("", response_model=TagsOut)
async def all_tags(request: Request, user: User = Depends(current_user),
                   s: AsyncSession = Depends(get_session, scope="function")):
    """The user's tags by group and the tags of every library track: the page filters its lists by them itself."""
    return await _out(s, user, request)


@router.get("/genre-sources", response_model=dict[int, dict[int, list[str]]])
async def genre_sources(request: Request, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    """Where each genre of each library track comes from (track -> tag -> sources): asked only by what shows it — the
    genre column, the tags window, the tags page — and apart from the tags, as it is the larger and costlier part."""
    version = await tags.sources_version(s, user.id)
    tag = _etag("genre-sources", version)
    headers = {"etag": tag, "cache-control": "no-cache, private"}
    if _unchanged(request, tag):
        return Response(status_code=304, headers=headers)

    async def make() -> bytes:
        return (await tags.genre_sources_json(s, user.id)).encode()

    return Response(await _sources_made.get(user.id, version, make), media_type="application/json", headers=headers)


@router.post("", response_model=TagOut)
async def create(body: TagCreateIn, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")):
    """A tag of the user's own (an existing one of that name is given back)."""
    name = " ".join(body.name.split())
    if not name:
        raise HTTPException(400, "Введите название тега")
    try:
        tag = await tags.get_or_create(s, "own", name, user_id=user.id, emoji=body.emoji)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    await s.commit()
    return TagOut(id=tag.id, group=tag.group, name=tag.name, code=tag.code, emoji=tag.emoji)


@router.post("/assign", response_model=TagsOut)
async def assign(body: TagAssignIn, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")):
    """Put the user's own personal tags onto tracks and take them off, several tracks at once."""
    if await tags.has_auto_tag(s, {*body.add, *body.remove}):
        raise HTTPException(403, "Автоматические теги задаются Хабом — изменять можно только свои теги")
    await tags.assign_tracks(s, user.id, await tags.known_tracks(s, body.track_ids), body.add, body.remove)
    await s.commit()
    return await _out(s, user)


class TagMergeIn(Schema):
    into: int


@router.put("/{tag_id}", response_model=TagsOut)
async def rename(tag_id: int, body: TagCreateIn, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")):
    """Another name or emoji for a tag of one's own."""
    try:
        if "emoji" in body.model_fields_set:
            await tags.rename(s, user.id, tag_id, body.name, emoji=body.emoji)
        else:
            await tags.rename(s, user.id, tag_id, body.name)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    await s.commit()
    return await _out(s, user)


@router.post("/{tag_id}/merge", response_model=TagsOut)
async def merge(tag_id: int, body: TagMergeIn, user: User = Depends(current_user),
                s: AsyncSession = Depends(get_session, scope="function")):
    """Two tags of one's own become one: this one's tracks get `into`, and it is gone."""
    try:
        await tags.merge(s, user.id, tag_id, body.into)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    await s.commit()
    return await _out(s, user)


@router.delete("/{tag_id}", response_model=TagsOut)
async def delete(tag_id: int, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")):
    """A tag of one's own is gone from every track."""
    try:
        await tags.remove(s, user.id, tag_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    await s.commit()
    return await _out(s, user)


# --- «Подборки по тегам»: saved filters --------------------------------------------------------------------


class SelectionIn(Schema):
    name: str = Field(min_length=1, max_length=128)
    scope: str = Field(pattern=r"^(liked|library|playlist:.{1,64})$")
    filter: dict[str, TagMark]  # tag id / "untagged" -> its mark


class SelectionOut(SelectionIn):
    id: int


def _selection(row: TagSelection) -> SelectionOut:
    return SelectionOut(id=row.id, name=row.name, scope=row.scope, filter=dict(row.filter_json or {}))


def _filter(value: dict[str, TagMark]) -> dict[str, TagMark]:
    out = {k: v for k, v in value.items() if k == "untagged" or k.isdigit()}
    if not out:
        raise HTTPException(400, "В подборке должен быть хотя бы один тег")
    return out


async def _own_selection(s: AsyncSession, user: User, selection_id: int) -> TagSelection:
    row = await s.get(TagSelection, selection_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Подборка не найдена")
    return row


@router.get("/selections/all", response_model=list[SelectionOut])
async def selections(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    return [_selection(r) for r in await tags.selections(s, user.id)]


@router.post("/selections", response_model=SelectionOut)
async def create_selection(body: SelectionIn, user: User = Depends(current_user),
                           s: AsyncSession = Depends(get_session, scope="function")):
    row = TagSelection(user_id=user.id, name=" ".join(body.name.split()), scope=body.scope, filter_json=_filter(body.filter))
    s.add(row)
    await s.commit()
    return _selection(row)


@router.put("/selections/{selection_id}", response_model=SelectionOut)
async def save_selection(selection_id: int, body: SelectionIn, user: User = Depends(current_user),
                         s: AsyncSession = Depends(get_session, scope="function")):
    row = await _own_selection(s, user, selection_id)
    row.name, row.scope, row.filter_json = " ".join(body.name.split()), body.scope, _filter(body.filter)
    await s.commit()
    return _selection(row)


@router.delete("/selections/{selection_id}")
async def delete_selection(selection_id: int, user: User = Depends(current_user),
                           s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    await s.delete(await _own_selection(s, user, selection_id))
    await s.commit()
    return OkOut()
