"""Proposals about names (a track's, an album's, an artist's): what the subject is now, doing it, taking it back."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.profiles import apart_in_a_catalog
from app.library import artists, edits
from app.models.accounts import User
from app.models.artists import AlbumArtist, Artist, ArtistName, TrackArtist
from app.models.library import Album, Track
from app.models.tidy import TidyProposal
from app.tidy.outcome import After, Changed


async def _named(s: AsyncSession, subject_type: str, subject_id: int) -> Track | Album | Artist | None:
    model = {"track": Track, "album": Album, "artist": Artist}[subject_type]
    obj = await s.get(model, subject_id)
    if isinstance(obj, Artist) and obj.merged_into_id is not None:
        return None
    return obj


def _name_of(obj: Track | Album | Artist) -> str:
    return obj.name if isinstance(obj, Artist) else obj.title


async def name_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    obj = await _named(s, p.subject_type, p.subject_id)
    return {"name": _name_of(obj)} if obj is not None else None


async def _rename(s: AsyncSession, user: User, subject_type: str, obj: Any, name: str, after: After,
                  *, dropping: int | None = None, joined: dict[str, Any] | None = None) -> int | None:
    """Give the subject the name, as the form of its names does. An artist's new name is one of their spellings
    (made, if it is not: returned, so that a take-back forgets it), their music is then written in it.

    A name another artist holds is theirs — unless they are only a catalog's record of no music of their own here
    («Игорь Скляр» of Deezer beside «Igor Sklyar» of Spotify, both one person, the look-through never comparing a
    record with no music): such a record joins this artist (`joined` is told what a take-back parts)."""

    if subject_type == "track":
        await edits.update_track(s, user, obj, title=name)
        after.scan = True
        return None
    if subject_type == "album":
        await edits.update_album(s, user, obj, title=name)
        after.scan = True
        return None
    row = (await s.execute(select(ArtistName).where(ArtistName.key == artists.key(name)))).scalar_one_or_none()
    added = None
    if row is None:
        row = await artists.add_name(s, user.id, obj, name)
        added = row.id
    elif row.artist_id != obj.id:
        holder = await s.get(Artist, row.artist_id)
        if holder is None or await artist_has_music(s, holder.id) or joined is None:
            raise Changed(f"«{name}» — имя другого исполнителя, у которого своя музыка. Если это один человек, "
                          "объедините их на странице исполнителя: «⋯» → «Имена» → добавить имя → «Это он»")

        if await apart_in_a_catalog(s, [(obj.id, holder.id)]):
            raise Changed(f"«{name}» — другой профиль того же каталога: возможно, тёзка. Решите на странице исполнителя")
        joined.update({"artist_id": holder.id, "undo": await artists.merge(s, user.id, obj, holder)})
    await artists.set_main(s, user.id, obj, row.id)
    if dropping:
        await artists.drop_name(s, user.id, obj, dropping)
    after.rewrite.add(obj.id)
    return added


async def artist_has_music(s: AsyncSession, artist_id: int) -> bool:
    return bool(await s.scalar(select(TrackArtist.track_id).where(TrackArtist.artist_id == artist_id).limit(1))
                or await s.scalar(select(AlbumArtist.album_id).where(AlbumArtist.artist_id == artist_id).limit(1)))


async def name_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    obj = await _named(s, p.subject_type, p.subject_id)
    joined: dict[str, Any] = {}
    added = await _rename(s, user, p.subject_type, obj, p.to_json["name"], after, joined=joined)
    return {"added_name": added, **({"joined": joined} if joined else {})}


async def name_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    obj = await _named(s, p.subject_type, p.subject_id)
    if obj is None or _name_of(obj) != p.to_json["name"]:
        raise Changed("Название с тех пор изменили")
    undo = p.undo_json or {}
    holder = None
    if joined := undo.get("joined"):
        holder = await s.get(Artist, joined["artist_id"])
        if holder is None or holder.merged_into_id != obj.id:
            raise Changed("Исполнителей с тех пор разъединили или объединили с другими")
    await _rename(s, user, p.subject_type, obj, p.was_json["name"], after, dropping=undo.get("added_name"))
    if holder is not None:  # the record of no music that came with the name goes back to its own, with its name
        await artists.unmerge(s, user.id, obj, holder, joined["undo"])
        after.rewrite.add(holder.id)
