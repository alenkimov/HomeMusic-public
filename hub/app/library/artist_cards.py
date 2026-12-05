"""An artist as the pages show them: a catalog's artists under their names here, and the card of an artist's
page — names, records, projects, who looks like the same artist."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library.artists import addresses, holder, key, linked_ids, profiles, reader, suggestions
from app.models import (
    Artist,
    ArtistLook,
    ArtistName,
    TidyProposal,
)


async def shown(s: AsyncSession, found_: list[Any], *, exact: bool = False) -> list[Any]:
    """A catalog's artists (each with a `ref` and a `name`) as they are here: under their names, and once each —
    the several records a catalog keeps of one artist are one card, that of the record with the most followers,
    at the artist's one address (`addresses`): the same artist is the same `ref` wherever they are shown."""
    if not found_:
        return found_
    at_ = await addresses(s, [a.ref for a in found_])
    r = await reader(s, [a.name for a in found_], [a.ref for a in found_])
    from app.library import looks

    hits = [r.tied.get(a.ref) if exact else r.artist(a.name, a.ref) for a in found_]
    # only a photo someone chose is shown here, and only an artist with a look has one: both read at once
    looked = {x.artist_id: x for x in await s.scalars(select(ArtistLook).where(
        ArtistLook.artist_id.in_({hit[0] for hit in hits if hit is not None}), ArtistLook.photo_choice.is_not(None)))}
    photos: dict[int, tuple[str, str] | None] = {
        who_.id: await looks.photo(s, who_, looked[who_.id], chosen_only=True)
        for who_ in await s.scalars(select(Artist).where(Artist.id.in_(looked)))}
    out: list[Any] = []
    at: dict[int, int] = {}
    for a, hit in zip(found_, hits, strict=True):
        if hit is None:
            out.append(a)
            continue
        card_ = a.model_copy(update={"name": hit[1], "hub_artist_id": hit[0]})
        if (addr := at_.get(a.ref, a.ref)) != a.ref:
            card_ = card_.model_copy(update={"ref": addr, **({"id": addr.partition(":")[2]} if hasattr(a, "id") else {})})
        if photo_ := photos.get(hit[0]):
            card_ = card_.model_copy(update={"picture_url": photo_[0], "picture_small_url": photo_[1]})
        if hit[0] not in at:
            at[hit[0]] = len(out)
            out.append(card_)
        elif (getattr(a, "nb_fans", None) or 0) > (getattr(out[at[hit[0]]], "nb_fans", None) or 0):
            out[at[hit[0]]] = card_
    return out


async def _catalog(ref: str | None) -> Any | None:
    """The catalog's own card of a record (kept by the catalog's client); None: no such record, or the catalog is away."""
    from app.library.looks import profile_card

    return await profile_card(ref)


async def _picture(s: AsyncSession, artist: Artist, ref: str | None) -> str | None:
    """A small picture of the artist: the one chosen for them (app/library/looks.py), else the catalog's, else the
    cover of an album of theirs here."""
    from app.library import looks

    chosen = await looks.photo(s, artist, chosen_only=True)
    if chosen:
        return chosen[1]
    a = await _catalog(ref)
    if a is not None and (a.picture_small_url or a.picture_url):
        return a.picture_small_url or a.picture_url
    result = await looks.photo(s, artist)
    return result[1] if result else None


async def _brief(s: AsyncSession, a: Artist) -> dict[str, Any]:
    refs = await profiles(s, a.id)
    cat = await _catalog(refs[0]) if refs else None
    return {"id": a.id, "name": a.name, "ref": refs[0] if refs else None, "nb_fans": getattr(cat, "nb_fans", None),
            "picture_url": await _picture(s, a, refs[0] if refs else None)}


async def card(s: AsyncSession, artist: Artist) -> dict[str, Any]:
    """What an artist's page says of who they are: the name and the spellings, the catalog's records, the other
    projects, and who looks like the same artist."""
    rows = (await s.execute(select(ArtistName).where(ArtistName.artist_id == artist.id).order_by(ArtistName.id))).scalars().all()
    main = key(artist.name)
    names_ = [{"id": r.id, "name": r.name, "source": r.source, "main": r.key == main} for r in sorted(rows, key=lambda r: r.key != main)]
    held_by = None
    if not any(n["main"] for n in names_):  # a namesake of whoever holds the spelling: the name is theirs all the same
        other = await holder(s, artist.name)
        held_by = other.name if other is not None else None
        names_.insert(0, {"id": None, "name": artist.name, "source": "catalog", "main": True})
    projects = list((await s.execute(select(Artist).where(Artist.id.in_(await linked_ids(s, artist.id))).order_by(Artist.name))).scalars())
    also: dict[int, list[str]] = {}
    for artist_id, name in await s.execute(select(ArtistName.artist_id, ArtistName.name)
                                           .where(ArtistName.artist_id.in_([p.id for p in projects])).order_by(ArtistName.id)):
        also.setdefault(artist_id, []).append(name)
    out_projects = [{**await _brief(s, p), "also": [n for n in also.get(p.id, []) if key(n) != key(p.name)]} for p in projects]
    return {
        "id": artist.id, "name": artist.name, "names": names_, "held_by": held_by,
        "profiles": await profiles(s, artist.id), "projects": out_projects,
        "suggestions": [await _brief(s, a) for a in await suggestions(s, artist)],
        "proposed_name": await proposed_name(s, artist.id),
    }


async def proposed_name(s: AsyncSession, artist_id: int) -> dict[str, Any] | None:
    """The name «Наведение порядка» proposes for the artist and nobody has answered yet («PERMSKY KRAY» →
    «ПЕРМСКИЙ КРАЙ»): the page shows it where the names are, to be taken or turned down there."""

    p = (await s.execute(select(TidyProposal).where(
        TidyProposal.kind == "cyrillic", TidyProposal.subject_type == "artist", TidyProposal.subject_id == artist_id,
        TidyProposal.state == "open", TidyProposal.user_id.is_(None)).order_by(TidyProposal.id.desc()).limit(1))).scalar_one_or_none()
    if p is None or not (name := str(p.to_json.get("name") or "")):
        return None
    return {"proposal_id": p.id, "name": name, "why": p.why or "", "by": p.by}
