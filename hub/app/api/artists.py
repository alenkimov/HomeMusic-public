"""An artist's name, spellings and other projects (app/library/artists.py), as the pages change them."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Path, Query, UploadFile
from fastapi.responses import Response
from pydantic import Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.catalog import release_matches
from app.catalog.artist_page import artist_profile_url
from app.catalog.models import CATALOG_SERVICES, CatalogArtist
from app.catalog.schemas import ArtistSourceOut
from app.db import get_session
from app.events import bus
from app.jobs.queue import enqueue, notify
from app.library import artists, looks
from app.library.looks import profile_card
from app.models import Artist, ArtistRef, CatalogCache, TrackArtist, User
from app.schema import Schema
from app.services import svc
from app.tidy import kinds

router = APIRouter(prefix="/api/artists", tags=["artists"])


class ArtistNameOut(Schema):
    id: int | None = None  # None: the name of a namesake, which is not a spelling of theirs to change
    name: str
    source: str  # catalog / library / manual
    main: bool = False


class ArtistPickOut(Schema):
    id: int
    name: str


class ArtistFindOut(ArtistPickOut):
    picture_url: str | None = None
    sources: list[ArtistSourceOut] = []
    library_tracks: int = 0
    discography_releases: int = 0
    discography_tracks: int | None = None
    discography_partial: bool = False


class ArtistBriefOut(ArtistPickOut):
    """Another artist, as a page names them: the catalog's record that leads to their page, and a picture."""

    ref: str | None = None  # none: only the name leads to them
    nb_fans: int | None = None
    picture_url: str | None = None


class ArtistProjectOut(ArtistBriefOut):
    also: list[str] = []


class ArtistProposedNameOut(Schema):
    proposal_id: int  # decided as any proposal: POST /api/tidy/proposals/{id}/accept | reject
    name: str
    why: str
    by: Literal["rule", "ai"]


class ArtistCardOut(Schema):
    """An artist as the Hub knows them: the one name, the other spellings, the projects linked, and who looks like
    the same artist under another spelling. `rewriting`: the library is being written in the name just now."""

    id: int
    name: str
    names: list[ArtistNameOut] = []
    held_by: str | None = None  # a namesake: bare text of this name is taken for that artist
    profiles: list[str] = []  # the catalog's records of the artist
    projects: list[ArtistProjectOut] = []
    suggestions: list[ArtistBriefOut] = []
    proposed_name: ArtistProposedNameOut | None = None  # «Наведение порядка» proposes this name, not answered yet
    rewriting: bool = False


class ArtistProfileOut(Schema):
    ref: str
    service: str
    name: str
    picture_url: str | None = None
    followers: int | None = None
    url: str | None = None


class NameIn(Schema):
    name: str = Field(min_length=1, max_length=300)


class NameIdIn(Schema):
    name_id: int


class ArtistOtherIn(Schema):
    """Another artist: one the Hub knows (`other_id`), or a name (one nobody has yet becomes an artist)."""

    other_id: int | None = None
    name: str | None = Field(default=None, max_length=300)


async def _artist(s: AsyncSession, artist_id: int) -> Artist:
    a = await artists.by_id(s, artist_id)
    if a is None:
        raise HTTPException(404, "Исполнитель не найден")
    return a


async def _other(s: AsyncSession, body: ArtistOtherIn) -> Artist:
    if body.other_id:
        return await _artist(s, body.other_id)
    if body.name and body.name.strip():
        return await artists.who(s, body.name, None, "manual")
    raise HTTPException(400, "Не указан исполнитель")


async def _done(s: AsyncSession, user: User, a: Artist, *, rewrite: bool = False) -> dict[str, Any]:
    if rewrite:
        await enqueue(s, "artist_rewrite", {"artist_id": a.id, "user_id": user.id})
    out = await artists.card(s, a)
    await s.commit()
    if rewrite:
        notify()
    bus.publish(user.id, "library", {"kind": "changed", "album_id": None})
    return {**out, "rewriting": rewrite}


@router.get("/of", response_model=ArtistCardOut | None)
async def of(name: str | None = None, ref: str | None = None, user: User = Depends(current_user),
             s: AsyncSession = Depends(get_session, scope="function")):
    """The artist a page is of: by the catalog's own (`ref`) or by a name. None: neither was given."""
    a = await artists.who(s, name, ref, "catalog")
    if a is None:
        return None
    out = await artists.card(s, a)
    await s.commit()
    return out


def _pick_album_counts(albums: list[dict], matches: dict) -> tuple[int | None, bool]:
    sizes = []
    for album in albums:
        count = album.get("nb_tracks")
        if count is None and isinstance(album.get("tracks"), list):
            count = len(album["tracks"])
        if count is None:
            group = matches.get(album.get("ref"), [])
            count = next((a.nb_tracks for a in group if a.nb_tracks is not None), None)
        if count is not None:
            sizes.append(count)
    return (sum(sizes) if sizes else None, len(sizes) < len(albums))


@router.get("/find", response_model=list[ArtistFindOut])
async def find(q: str = Query(min_length=1), user: User = Depends(current_user),
               s: AsyncSession = Depends(get_session, scope="function")):
    """Search spellings and describe those exact library artists using already saved catalog data."""
    hits = await artists.find(s, q)
    if not hits:
        return []
    ids = [hit["id"] for hit in hits]
    found = {a.id: a for a in await s.scalars(select(Artist).where(Artist.id.in_(ids)))}
    counts = dict((await s.execute(
        select(TrackArtist.artist_id, func.count(TrackArtist.track_id.distinct()))
        .where(TrackArtist.artist_id.in_(ids)).group_by(TrackArtist.artist_id))).all())
    records = defaultdict(dict)
    for row in await s.scalars(select(ArtistRef).where(ArtistRef.artist_id.in_(ids)).order_by(ArtistRef.tied_at, ArtistRef.ref)):
        records[row.artist_id][row.ref] = row.page_json or {}
    keys = {f"artistpage:{id_}": id_ for id_ in ids}
    pages = {keys[key]: data for key, data in (await s.execute(
        select(CatalogCache.key, CatalogCache.payload_json["page"]).where(CatalogCache.key.in_(keys)))).all()
        if data and set(data.get("profile_refs") or ()) == records[keys[key]].keys()}
    releases = {
        id_: pages[id_].get("albums") or [] if id_ in pages else
        max((profile.get("albums") or [] for profile in records[id_].values()), key=len, default=[])
        for id_ in ids
    }
    matches = await release_matches.groups_for(s, {
        a["ref"] for albums in releases.values() for a in albums if a.get("ref") and a.get("nb_tracks") is None
    })
    out = []
    for hit in hits:
        id_ = hit["id"]
        if (who := found.get(id_)) is None:
            continue
        page = pages.get(id_, {})
        saved_sources = {source.get("ref"): source for source in page.get("sources") or ()}
        cards = {}
        sources = []
        for ref, record in records[id_].items():
            saved = saved_sources.get(ref, {})
            try:
                card = CatalogArtist.model_validate(record.get("artist"))
            except ValidationError:
                card = None
            if card:
                cards[ref] = card
            url = artist_profile_url(ref)
            if url:
                src = ref.partition(":")[0]
                sources.append(ArtistSourceOut(service=CATALOG_SERVICES[src], ref=ref, url=url,
                    name=saved.get("name") or (card.name if card else who.name),
                    picture_url=saved.get("picture_url") or (card.picture_small_url or card.picture_url if card else None)))
        if raw := page.get("artist"):
            if raw.get("ref") in records[id_] and raw.get("ref") not in cards:
                try:
                    cards[raw["ref"]] = CatalogArtist.model_validate(raw)
                except ValidationError:
                    pass
        photo = await looks.photo(s, who, cached_profiles=cards)
        albums = releases[id_]
        discography, partial = _pick_album_counts(albums, matches)
        out.append(ArtistFindOut(**hit, picture_url=photo[1] if photo else None, sources=sources,
                                 library_tracks=counts.get(id_, 0), discography_releases=len(albums),
                                 discography_tracks=discography, discography_partial=partial or id_ not in pages))
    return out


@router.post("/{artist_id}/names", response_model=ArtistCardOut)
async def add_name(artist_id: int, body: NameIn, user: User = Depends(current_user),
                   s: AsyncSession = Depends(get_session, scope="function")):
    """One more spelling. 409 with the artist who has it already: the two may be joined (`/merge`)."""
    a = await _artist(s, artist_id)
    try:
        await artists.add_name(s, user.id, a, body.name)
    except artists.Taken as e:
        raise HTTPException(409, {"artist_id": e.artist_id, "name": e.name}) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return await _done(s, user, a)


@router.delete("/{artist_id}/names/{name_id}", response_model=ArtistCardOut)
async def drop_name(artist_id: int, name_id: int, user: User = Depends(current_user),
                    s: AsyncSession = Depends(get_session, scope="function")):
    a = await _artist(s, artist_id)
    try:
        await artists.drop_name(s, user.id, a, name_id)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return await _done(s, user, a)


@router.post("/{artist_id}/main", response_model=ArtistCardOut)
async def set_main(artist_id: int, body: NameIdIn, user: User = Depends(current_user),
                   s: AsyncSession = Depends(get_session, scope="function")):
    """A spelling becomes the name: the library's tracks, albums and files are rewritten in it (a job)."""
    a = await _artist(s, artist_id)
    try:
        changed = await artists.set_main(s, user.id, a, body.name_id)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return await _done(s, user, a, rewrite=changed)


async def _answer(s: AsyncSession, user: User, a: Artist, other: Artist, how: str) -> bool:
    """«Наведение порядка» asks the same of the two (`kinds.answered`): the window's answer is its answer — written in
    its journal, taken back there — so the question is closed, not left to be asked again. «Это он» joins `other`
    into `a`, as the window does. False: no such question open (or no longer what it was): the caller does it."""
    p = await kinds.answered(s, a.id, other.id)
    if p is None:
        return False
    try:
        if how == "merge":
            p.subject_id, p.to_json = other.id, {**(p.to_json or {}), "into": a.id}
            await kinds.accept(s, user, p)
        elif how == "project":
            await kinds.project(s, user, p)
        else:
            await kinds.reject(s, user, p)
    except kinds.Changed:
        return False
    bus.broadcast("tidy", {"kind": "decided"})
    return True


@router.post("/{artist_id}/merge", response_model=ArtistCardOut)
async def merge(artist_id: int, body: ArtistOtherIn, user: User = Depends(current_user),
                s: AsyncSession = Depends(get_session, scope="function")):
    """The other artist is this one: their spellings come here, and the library is rewritten in this name."""
    a = await _artist(s, artist_id)
    other = await _other(s, body)
    if other.id == a.id:
        raise HTTPException(422, "Это тот же исполнитель")
    if not await _answer(s, user, a, other, "merge"):
        await artists.merge(s, user.id, a, other)
    return await _done(s, user, a, rewrite=True)


@router.post("/{artist_id}/projects", response_model=ArtistCardOut)
async def add_project(artist_id: int, body: ArtistOtherIn, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    a = await _artist(s, artist_id)
    other = await _other(s, body)
    try:
        if not await _answer(s, user, a, other, "project"):
            await artists.link(s, user.id, a, other)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return await _done(s, user, a)


@router.delete("/{artist_id}/projects/{other_id}", response_model=ArtistCardOut)
async def drop_project(artist_id: int, other_id: int, user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")):
    a = await _artist(s, artist_id)
    await artists.link(s, user.id, a, await _artist(s, other_id), on=False)
    return await _done(s, user, a)


@router.post("/{artist_id}/apart", response_model=ArtistCardOut)
async def apart(artist_id: int, body: ArtistOtherIn, user: User = Depends(current_user),
                s: AsyncSession = Depends(get_session, scope="function")):
    """«Это другой»: not offered to be joined with this one again."""
    a = await _artist(s, artist_id)
    other = await _other(s, body)
    if not await _answer(s, user, a, other, "apart"):
        await artists.apart(s, a, other)
    return await _done(s, user, a)


async def _profile_card(ref: str) -> CatalogArtist | None:
    try:
        async with asyncio.timeout(5):
            if ref.startswith(("ym:", "hm:")):
                return (await svc.artist_page(ref)).artist
            return await profile_card(ref)
    except Exception:
        return None


@router.get("/{artist_id}/profiles", response_model=list[ArtistProfileOut])
async def linked_profiles(artist_id: int, user: User = Depends(current_user),
                          s: AsyncSession = Depends(get_session, scope="function")):
    a = await _artist(s, artist_id)
    refs = await artists.profiles(s, a.id)
    await s.commit()
    cards = await asyncio.gather(*(_profile_card(ref) for ref in refs))
    out = []
    for ref, card in zip(refs, cards, strict=True):
        source = ref.partition(":")[0]
        out.append(ArtistProfileOut(
            ref=ref, service=CATALOG_SERVICES.get(source, "catalog"), name=card.name if card else a.name,
            picture_url=(card.picture_small_url or card.picture_url) if card else None,
            followers=card.nb_fans if card else None, url=artist_profile_url(ref),
        ))
    return out


@router.delete("/{artist_id}/profiles/{ref}", response_model=ArtistCardOut)
async def drop_profile(artist_id: int, ref: str = Path(min_length=3, max_length=64), user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")):
    a = await _artist(s, artist_id)
    if ref not in await artists.profiles(s, a.id):
        raise HTTPException(404, "Профиль уже отвязан или принадлежит другому исполнителю")
    await s.commit()
    card = await _profile_card(ref)
    if not await artists.detach_profile(s, user.id, a, ref, (card.name.strip() if card else "") or a.name):
        raise HTTPException(409, "Привязка профиля уже изменилась")
    await s.commit()
    return await _done(s, user, a)


# --- how an artist looks (app/library/looks.py) ------------------------------------------------------------------


class ArtistLookOptionOut(Schema):
    choice: str  # what to send back to choose it
    label: str
    note: str = ""
    url: str  # the picture


class ArtistLooksOut(Schema):
    """The photos and the wide pictures an artist may be shown with, and which is chosen (None: as by itself — the
    photo of the catalog's record the page is of, the wide picture the Hub finds)."""

    id: int
    name: str
    photo: str | None = None
    banner: str | None = None
    photos: list[ArtistLookOptionOut] = []
    banners: list[ArtistLookOptionOut] = []


class ChoiceIn(Schema):
    choice: str | None = Field(default=None, max_length=320)


async def _looks(s: AsyncSession, user: User, a: Artist) -> dict[str, Any]:
    from app.library import looks

    out = await looks.options(s, a)
    await s.commit()
    bus.publish(user.id, "library", {"kind": "changed", "album_id": None})
    return out


@router.get("/{artist_id}/looks", response_model=ArtistLooksOut)
async def get_looks(artist_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    from app.library import looks

    return await looks.options(s, await _artist(s, artist_id))


@router.put("/{artist_id}/photo", response_model=ArtistLooksOut)
async def put_photo(artist_id: int, body: ChoiceIn, user: User = Depends(current_user),
                    s: AsyncSession = Depends(get_session, scope="function")):
    from app.library import looks

    a = await _artist(s, artist_id)
    try:
        await looks.choose_photo(s, user.id, a, body.choice)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return await _looks(s, user, a)


@router.post("/{artist_id}/photo", response_model=ArtistLooksOut)
async def upload_photo(artist_id: int, file: UploadFile = File(...), user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")):
    from app.library import looks

    a = await _artist(s, artist_id)
    try:
        await looks.choose_photo(s, user.id, a, "own", await file.read())
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return await _looks(s, user, a)


@router.put("/{artist_id}/banner", response_model=ArtistLooksOut)
async def put_banner(artist_id: int, body: ChoiceIn, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")):
    from app.library import looks

    a = await _artist(s, artist_id)
    try:
        await looks.choose_banner(s, user.id, a, body.choice)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except Exception as e:  # the place the wide pictures come from did not answer
        raise HTTPException(502, f"Не удалось получить обложку: {e}") from e
    return await _looks(s, user, a)


@router.post("/{artist_id}/banner", response_model=ArtistLooksOut)
async def upload_banner(artist_id: int, file: UploadFile = File(...), user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    from app.library import looks

    a = await _artist(s, artist_id)
    try:
        await looks.choose_banner(s, user.id, a, "own", await file.read())
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return await _looks(s, user, a)


def _picture(image: bytes | None) -> Response:
    if not image:
        raise HTTPException(404, "Картинки нет")
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.get("/{artist_id}/photo", response_class=Response)
async def photo(artist_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    from sqlalchemy import select

    from app.models import ArtistLook

    return _picture((await s.execute(select(ArtistLook.photo_image).where(ArtistLook.artist_id == artist_id))).scalar_one_or_none())


@router.get("/{artist_id}/banner", response_class=Response)
async def banner(artist_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    from sqlalchemy import select

    from app.models import ArtistLook

    return _picture((await s.execute(select(ArtistLook.banner_image).where(ArtistLook.artist_id == artist_id))).scalar_one_or_none())


@router.get("/{artist_id}/banner-found", response_class=Response)
async def banner_found(artist_id: int, name: str, user: User = Depends(current_user),
                       s: AsyncSession = Depends(get_session, scope="function")):
    """The wide picture found for the artist asked by this spelling of theirs — what the window offers. 404: none."""
    from app.library import looks

    a = await _artist(s, artist_id)
    try:
        image = await looks.found_banner(s, a, name)
    except Exception as e:
        raise HTTPException(502, f"Не удалось получить обложку: {e}") from e
    if not image:
        raise HTTPException(404, "По этому имени обложка не нашлась")
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

