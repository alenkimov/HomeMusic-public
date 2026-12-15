"""Proposals about artists: two artists who are one, a catalog's empty page tied to an artist, one
person under two names with their music."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app import artist_pages
from app.library import access, acoustic, artists, track_joins
from app.models.accounts import User
from app.models.artists import Artist, ArtistApart, ArtistLink, ArtistRef
from app.models.base import utcnow
from app.models.tidy import TidyProposal
from app.tidy import twins
from app.tidy.outcome import After, Changed


async def artist_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    """Two artists still apart — not joined, nor said to be two projects of one person or two people (the window
    of the artist answers the same question: «Это он», «Его проект», «Это другой»)."""

    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    if other is None or into is None or other.merged_into_id is not None or into.merged_into_id is not None:
        return None
    low, high = sorted((other.id, into.id))
    for model in (ArtistLink, ArtistApart):
        if await s.get(model, (low, high)) is not None:
            return None
    return {"apart": True}


async def artist_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    was = await artists.merge(s, user.id, into, other)
    after.rewrite.add(into.id)
    return was


async def artist_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    if (p.undo_json or {}).get("project"):  # «Это его проект»: the two are not projects of one person any more
        if other is None or into is None:
            raise Changed("Одного из исполнителей уже нет")
        await artists.link(s, user.id, into, other, on=False)
        return
    if other is None or into is None or other.merged_into_id != into.id:
        raise Changed("Исполнителей с тех пор разъединили или объединили с другими")
    try:
        await artists.unmerge(s, user.id, into, other, p.undo_json or {})
    except ValueError as e:
        raise Changed(str(e)) from e
    after.rewrite |= {into.id, other.id}


async def profile_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    """The record is still the artist's."""

    row = await s.get(ArtistRef, p.was_json["tied"])
    return {"tied": row.ref} if row is not None and row.artist_id == p.subject_id else None


async def profile_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    """Untie the empty page: it is no longer the artist's, nor asked for with their page."""

    row = await s.get(ArtistRef, p.was_json["tied"])
    was = {"artist_id": row.artist_id, "tied_at": row.tied_at.isoformat(), "page": row.page_json}
    await s.delete(row)
    await s.execute(update(Artist).where(Artist.id == p.subject_id).values(editions_dirty=True))
    await s.flush()
    await artist_pages.drop(p.subject_id)
    return was


async def profile_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    ref, undo = p.was_json["tied"], p.undo_json or {}
    if await s.get(ArtistRef, ref) is not None:
        raise Changed("Эту страницу каталога с тех пор привязали к исполнителю")
    if await s.get(Artist, p.subject_id) is None:
        raise Changed("Исполнителя уже нет")
    s.add(ArtistRef(ref=ref, artist_id=p.subject_id, page_json=undo.get("page"),
                    tied_at=datetime.fromisoformat(undo["tied_at"]) if undo.get("tied_at") else utcnow()))
    await s.execute(update(Artist).where(Artist.id == p.subject_id).values(editions_dirty=True))
    await s.flush()
    await artist_pages.drop(p.subject_id)


async def _twin_steps(s: AsyncSession, p: TidyProposal) -> dict[str, Any]:
    return await twins.plan(s, p.subject_id, p.to_json["into"], await acoustic.main_file_pairs())


async def twin_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    """The case joined (`twins.apply`), what the listener did not leave out: the artist, the albums, the tracks."""

    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    steps = await _twin_steps(s, p)
    for step in steps["tracks"]:
        if f"track:{step['gone']}" not in skip and not (await access.keeping(s, user, step["gone"]))[0]:
            raise PermissionError("Один из файлов хранит кто-то ещё: объединить может только администратор")
    undo = await twins.apply(s, user.id, other, into, steps, skip)
    after.rewrite.add(into.id)
    after.scan = bool(undo["albums"] or undo["tracks"])
    after.playlists = {i for step in undo["tracks"] for i in step["joined"]["merged"]["playlists"]}
    return undo


async def twin_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    undo = p.undo_json or {}
    if other is None or into is None:
        raise Changed("Одного из исполнителей уже нет")
    if undo.get("project"):  # «Его проект»: not one person, two projects of one — apart again

        await artists.link(s, user.id, into, other, on=False)
        return
    if undo.get("artist") is not None and other.merged_into_id != into.id:
        raise Changed("Исполнителей с тех пор разъединили или объединили с другими")
    try:
        after.playlists = await twins.revert(s, user.id, other, into, undo)
    except (track_joins.Parted, ValueError) as e:
        raise Changed(str(e)) from e
    after.rewrite |= {into.id, other.id}
    after.scan = bool(undo.get("albums") or undo.get("tracks"))
