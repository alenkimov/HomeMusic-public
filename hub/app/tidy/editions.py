"""Suggestions about related releases, based on the saved catalog."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import namesakes
from app.catalog.identity import same_recording
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.matching.normalize import clean_isrc, normalize_artist, normalize_title, version_kind
from app.models import ArtistCatalogRelease, ArtistRef, CatalogRelease, CatalogReleaseRef, TidyProposal, User

if TYPE_CHECKING:
    from app.tidy.kinds import After

DELUXE = re.compile(r"[\s\-–—([]+deluxe(?:\s+(?:edition|version))?[\s)\]]*$", re.I)
SPEED = re.compile(r"[\s\-–—([]+(sped\s*up|speed\s*up|slowed)(?:\s*[+&]\s*reverb)?[\s)\]]*$", re.I)


def _tracklist(album: CatalogAlbum) -> list[CatalogTrack]:
    tracks = album.tracks or []
    return tracks if tracks and (album.nb_tracks is None or album.nb_tracks == len(tracks)) else []


def _recording(a: CatalogTrack, b: CatalogTrack) -> bool:
    if a.ref == b.ref or same_recording(a, b):
        return True
    if clean_isrc(a.isrc) and clean_isrc(b.isrc):
        return False
    return bool(a.duration_s and b.duration_s and abs(a.duration_s - b.duration_s) <= 2
                and a.explicit == b.explicit and normalize_title(a.title).text == normalize_title(b.title).text
                and version_kind(normalize_title(a.title).version) == version_kind(normalize_title(b.title).version)
                and normalize_artist(a.artist).text == normalize_artist(b.artist).text)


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
        remaining = iter(right)
        if all(any(_recording(track, candidate) for candidate in remaining) for track in left):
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


async def _candidates(s: AsyncSession, artist_id: int, ids: set[int] | None = None) -> dict[int, CatalogAlbum]:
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
    albums = {}
    for profile, ident, snapshot in rows:
        if ident not in albums:
            album = CatalogAlbum.model_validate(snapshot)
            if album.artist_ref in profiles and album.ref not in namesakes.of(profile) and _tracklist(album):
                albums[ident] = album
    return albums


async def offer_for_artist(s: AsyncSession, artist_id: int) -> int:
    from app.tidy.kinds import offer

    albums = await _candidates(s, artist_id)
    originals: dict[tuple[str, str], list[tuple[int, CatalogAlbum]]] = {}
    for ident, album in albums.items():
        key = _edition_key(album)
        if key and not (DELUXE.search(album.title) or _version(album.title)[1]):
            originals.setdefault(key, []).append((ident, album))
    count = 0
    for ident, album in albums.items():
        matches = [(target_id, target, reason) for target_id, target in originals.get(_edition_key(album), [])
                   if ident != target_id and (reason := evidence(target, album))]
        if len(matches) == 1:
            target_id, target, reason = matches[0]
            count += await offer(s, kind="album_edition", subject_type="release", subject_id=ident,
                                 was={"artist_id": artist_id, "into": target_id}, to={"into": target_id},
                                 show={"source_edition": _part(album, ident), "target_edition": _part(target, target_id)},
                                 by="rule", sure=False, why=reason)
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
    albums = await _candidates(s, artist_id, {proposal.subject_id, target})
    if proposal.subject_id in albums and target in albums and evidence(albums[target], albums[proposal.subject_id]):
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
