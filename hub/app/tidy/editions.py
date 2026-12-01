"""Suggestions about related releases, based on the saved catalog."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections, namesakes, release_matches
from app.catalog.identity import edition_pairs, edition_version
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.matching.normalize import normalize_title, version_kind
from app.models import ArtistCatalogRelease, ArtistRef, CatalogRelease, CatalogReleaseRef, TidyProposal, User

if TYPE_CHECKING:
    from app.tidy.kinds import After

DELUXE = re.compile(r"[\s\-–—([]+deluxe(?:\s+(?:edition|version))?[\s)\]]*$", re.I)
SPEED = re.compile(r"[\s\-–—([]+(sped\s*up|speed\s*up|slowed)(?:\s*[+&]\s*reverb)?[\s)\]]*$", re.I)


def _tracklist(album: CatalogAlbum) -> list[CatalogTrack]:
    tracks = album.tracks or []
    return tracks if tracks and (album.nb_tracks is None or album.nb_tracks == len(tracks)) else []


def _version(title: str) -> tuple[str, str | None]:
    if match := SPEED.search(title):
        return normalize_title(title[:match.start()]).text, version_kind(match[1])
    normal = normalize_title(title)
    return normal.text, version_kind(normal.version)


def evidence(target: CatalogAlbum, source: CatalogAlbum) -> str | None:
    if target.ref == source.ref:
        return None
    left, right = _tracklist(target), _tracklist(source)
    if target.record_type == source.record_type == "album":
        if DELUXE.search(target.title) or not DELUXE.search(source.title):
            return None
        if normalize_title(target.title).text != normalize_title(DELUXE.sub("", source.title)).text:
            return None
        if len(left) < 2 or len(right) < len(left):
            return None
        if len(edition_pairs(left, right)) == len(left):
            extra = len(right) - len(left)
            return f"Издание Deluxe · основных треков совпало {len(left)} · дополнительных треков {extra}"
        return None
    if target.record_type == source.record_type == "single" and len(left) == len(right) == 1:
        target_name, target_kind = _version(left[0].title)
        source_name, source_kind = _version(right[0].title)
        target_kind = target_kind or _version(target.title)[1]
        source_kind = source_kind or _version(source.title)[1]
        if (target_name and target_name == source_name and target_kind is None and source_kind in {"sped up", "slowed"}
                and not (left[0].explicit is not None and right[0].explicit is not None
                         and left[0].explicit != right[0].explicit)):
            return f"Синглы с одной песней · оригинал и {source_kind}"
    return None


def _part(album: CatalogAlbum, ident: int) -> dict:
    return {"id": ident, "title": album.title, "artist": album.artist, "source": album.source,
            "cover": album.cover_small_url or album.cover_url, "tracks": len(_tracklist(album))}


async def _records(s: AsyncSession, artist_id: int, ids: set[int] | None = None, *, raw: bool = False) -> dict[int, list[CatalogAlbum]]:
    profiles = set(await s.scalars(select(ArtistRef.ref).where(ArtistRef.artist_id == artist_id)))
    query = (
        select(ArtistCatalogRelease.profile_ref, CatalogRelease.id, CatalogReleaseRef.album_json)
        .join(CatalogReleaseRef, CatalogReleaseRef.ref == ArtistCatalogRelease.release_ref)
        .join(CatalogRelease, CatalogRelease.id == CatalogReleaseRef.release_id)
        .where(ArtistCatalogRelease.profile_ref.in_(profiles), CatalogRelease.edition_of_id.is_(None),
               CatalogRelease.merged_into_id.is_(None), CatalogReleaseRef.album_json.is_not(None))
        .order_by(CatalogRelease.id, CatalogReleaseRef.ref)
    )
    rows = await s.execute(query if ids is None else query.where(CatalogRelease.id.in_(ids)))
    albums: dict[int, list[CatalogAlbum]] = {}
    seen = set()
    for profile, ident, snapshot in rows:
        album = CatalogAlbum.model_validate(snapshot)
        if (album.ref not in seen and album.artist_ref in profiles and album.ref not in namesakes.of(profile)
                and _tracklist(album)):
            albums.setdefault(ident, []).append(album)
            seen.add(album.ref)
    if raw:
        return albums
    fixed = iter(await corrections.albums(s, (album for copies in albums.values() for album in copies)))
    return {ident: [next(fixed) for _ in copies] for ident, copies in albums.items()}


def _warning(album: CatalogAlbum, siblings: list[CatalogAlbum]) -> str | None:
    for other in siblings:
        if (album.ref == other.ref or normalize_title(album.title).text != normalize_title(other.title).text
                or len(_tracklist(album)) != len(_tracklist(other))):
            continue
        for track, peer in zip(_tracklist(album), _tracklist(other), strict=True):
            if (edition_version(track) and edition_version(track) != edition_version(peer)
                    and normalize_title(track.title).text == normalize_title(peer.title).text):
                return f"В похожем издании иначе подписана версия трека «{track.title}»"
        year_a = album.release_date.year if album.release_date else album.year
        year_b = other.release_date.year if other.release_date else other.year
        if year_a and year_b and year_a < year_b and len(edition_pairs(_tracklist(album), _tracklist(other))) == len(_tracklist(album)):
            return f"Каталоги указывают разные годы выпуска · {year_a} и {year_b}"
    return None


async def offer_for_artist(s: AsyncSession, artist_id: int, *, fetch_covers: bool = False) -> int:
    from app.tidy.kinds import offer

    if fetch_covers:
        from app import listen

        raw = await _records(s, artist_id, raw=True)
        changed = await corrections.reconcile(s, [a for copies in raw.values() for a in copies])
        await s.commit()
        for ref in changed:
            await listen.forget(ref)
    records = await _records(s, artist_id)
    if await release_matches.consolidate(s, records, fetch_covers=fetch_covers):
        records = await _records(s, artist_id)
    albums = {ident: copies[0] for ident, copies in records.items()}
    originals: dict[tuple[str, str], list[tuple[int, CatalogAlbum]]] = {}
    editions: dict[tuple[str, str], list[CatalogAlbum]] = {}
    for ident, album in albums.items():
        key = _edition_key(album)
        if not key:
            continue
        editions.setdefault(key, []).append(album)
        if not (DELUXE.search(album.title) or _version(album.title)[1]):
            originals.setdefault(key, []).append((ident, album))
    opened = {(p.subject_id, p.to_json["into"]): p for p in await s.scalars(select(TidyProposal).where(
        TidyProposal.kind == "album_edition", TidyProposal.state == "open",
        TidyProposal.was_json["artist_id"].as_integer() == artist_id,
    ))}
    count = 0
    for ident, album in albums.items():
        key = _edition_key(album)
        matches = [(target_id, target, reason) for target_id, target in originals.get(key, [])
                   if ident != target_id and (reason := next((why for a in records[target_id] for b in records[ident]
                                                            if (why := evidence(a, b))), None))]
        if len(matches) == 1:
            target_id, target, reason = matches[0]
            show = {"source_edition": _part(album, ident), "target_edition": _part(target, target_id),
                    "edition_warning": _warning(album, editions.get(key, []))}
            if proposal := opened.pop((ident, target_id), None):
                proposal.show_json, proposal.why = show, reason
                continue
            count += await offer(s, kind="album_edition", subject_type="release", subject_id=ident,
                                 was={"artist_id": artist_id, "into": target_id}, to={"into": target_id},
                                 show=show, by="rule", sure=False, why=reason)
    for proposal in opened.values():
        await s.delete(proposal)
    return count


def _edition_key(album: CatalogAlbum) -> tuple[str, str] | None:
    if album.record_type == "album":
        return "album", normalize_title(DELUXE.sub("", album.title)).text
    if album.record_type == "single" and len(tracks := _tracklist(album)) == 1:
        return "single", _version(tracks[0].title)[0]
    return None


async def scan(s: AsyncSession, artist_ids: Iterable[int] | None = None) -> int:
    if artist_ids is None:
        artist_ids = list(await s.scalars(select(ArtistRef.artist_id).join(
            ArtistCatalogRelease, ArtistCatalogRelease.profile_ref == ArtistRef.ref,
        ).distinct()))
    return sum([await offer_for_artist(s, ident) for ident in artist_ids])


async def now(s: AsyncSession, proposal: TidyProposal) -> dict | None:
    artist_id, target = proposal.was_json["artist_id"], proposal.to_json["into"]
    records = await _records(s, artist_id, {proposal.subject_id, target})
    if any(evidence(a, b) for a in records.get(target, []) for b in records.get(proposal.subject_id, [])):
        return proposal.was_json
    return None


async def apply(s: AsyncSession, user: User, proposal: TidyProposal, after: After, skip: frozenset[str]) -> dict:
    from app.api.catalog import merge_release_editions
    from app.tidy.kinds import Changed

    target, undo = await merge_release_editions(s, user, proposal.to_json["into"], proposal.subject_id)
    if not undo:
        raise Changed("Эти издания уже объединены")
    after.scan = "library" in undo
    return {**undo, "release_id": target}


async def revert(s: AsyncSession, user: User, proposal: TidyProposal, after: After) -> None:
    from app.api.catalog import part_release_editions

    after.scan = await part_release_editions(s, user, proposal.undo_json)
