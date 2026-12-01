"""Suggestions about related releases, based on the saved catalog."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections, namesakes, registry, release_links, release_matches
from app.catalog.identity import edition_pairs, edition_version
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.matching.normalize import normalize_title, version_kind
from app.models import ArtistCatalogRelease, ArtistRef, CatalogRelease, CatalogReleaseRef, TidyProposal, User

if TYPE_CHECKING:
    from app.tidy.kinds import After

DELUXE = re.compile(r"[\s\-–—([]+deluxe(?:\s+(?:edition|version))?[\s)\]]*$", re.I)
SPEED = re.compile(r"[\s\-–—([]+(sped\s*up|speed\s*up|slowed)(?:\s*[+&]\s*reverb)?[\s)\]]*$", re.I)
EDITION_SUFFIX = re.compile(r"\s+\([^()]+\)$")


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
            "cover": album.cover_small_url or album.cover_url, "tracks": len(_tracklist(album)),
            "date": album.release_date.isoformat() if album.release_date else None}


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


async def _attached_targets(s: AsyncSession, albums: dict[int, CatalogAlbum]) -> tuple[dict[int, CatalogAlbum], set[int]]:
    ids = {ident for ident, album in albums.items() if album.record_type == "album"}
    rows = (await s.scalars(select(CatalogRelease).where(
        (CatalogRelease.id.in_(ids) | CatalogRelease.edition_of_id.in_(ids)), CatalogRelease.album_json.is_not(None),
    ).order_by(CatalogRelease.id))).all() if ids else []
    children: dict[int, list[CatalogRelease]] = {}
    for row in rows:
        if row.edition_of_id in ids:
            children.setdefault(row.edition_of_id, []).append(row)
    roots = {row.id: row for row in rows if row.id in ids}
    fixed = await corrections.albums(s, [registry.edition_snapshot(row) for row in roots.values()])
    return {
        ident: (await registry.combined_edition(s, [row, *children[ident]], include_attached=False)
                if ident in children else snapshot)
        for (ident, row), snapshot in zip(roots.items(), fixed, strict=True)
    }, {ident for ident, group in children.items() if any(row.album_json.get("record_type") == "album" for row in group)}


def _studio_albums(albums: dict[int, CatalogAlbum]) -> dict[int, CatalogAlbum]:
    tracks = defaultdict(list)
    for ident, album in albums.items():
        if album.release_date:
            for track in album.tracks or []:
                tracks[normalize_title(track.title).text].append((ident, track))
    result = {}
    for ident, album in albums.items():
        copied = set()
        earlier_titles = set()
        name = normalize_title(EDITION_SUFFIX.sub("", album.title)).text
        if album.release_date:
            for track in album.tracks or []:
                for other, prior in tracks[normalize_title(track.title).text]:
                    previous = albums[other]
                    earlier = normalize_title(EDITION_SUFFIX.sub("", previous.title)).text
                    if (earlier != name and (album.release_date - previous.release_date).days >= 90
                            and release_links.recording_weight(prior, track)):
                        copied.add(track.ref)
                        earlier_titles.add(earlier)
        if len(earlier_titles) < 2 or len(copied) < max(4, len(album.tracks or []) // 2):
            result[ident] = album
    return result


def _attachment(single: CatalogAlbum, albums: dict[int, CatalogAlbum], grouped: set[int]) -> tuple[int, str] | None:
    candidates = {ident: pairs for ident, album in albums.items() if (pairs := release_links.matches(album, single))}
    if not candidates:
        return None
    titles = {ident: normalize_title(albums[ident].title).text for ident in candidates}
    for ident in list(candidates):
        shorter = normalize_title(EDITION_SUFFIX.sub("", DELUXE.sub("", albums[ident].title))).text
        if any(other != ident and titles[other] == shorter and (
            shorter != titles[ident] or (DELUXE.search(albums[ident].title) and not DELUXE.search(albums[other].title))
        ) for other in candidates):
            del candidates[ident]
    dates = {title: min((albums[i].release_date for i in candidates if titles[i] == title and albums[i].release_date),
                        default=None) for title in {titles[i] for i in candidates}}
    if len(dates) > 1 and all(dates.values()):
        earliest = min(dates.values())
        candidates = {i: pairs for i, pairs in candidates.items() if (dates[titles[i]] - earliest).days < 90}
    if len({titles[i] for i in candidates}) != 1:
        return None

    def rank(ident: int) -> tuple[int, bool]:
        return sum(pair.weight for pair in candidates[ident]), ident in grouped

    order = sorted(candidates, key=rank, reverse=True)
    if len(order) > 1 and rank(order[0]) == rank(order[1]):
        return None
    ident = order[0]
    pairs = candidates[ident]
    same = sum(pair.label is None for pair in pairs)
    extra = len(pairs) - same
    reason = "Релиз к альбому" if single.record_type == "ep" else "Сингл к альбому"
    return ident, f"{reason} · совпало {same} · новых версий {extra}"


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
    targets, grouped = (await _attached_targets(s, albums)
                        if any(a.record_type in release_links.SHORT_RELEASES for a in albums.values()) else ({}, set()))
    targets = _studio_albums(targets)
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
        attached = _attachment(album, targets, grouped) if album.record_type in release_links.SHORT_RELEASES else None
        if attached:
            target_id, reason = attached
            source = await s.get_one(CatalogRelease, ident)
            if not await release_links.match_editions(s, targets[target_id], await registry.editions(s, source)):
                attached = None
        matches = ([(target_id, albums[target_id], reason)] if attached else
                   [(target_id, target, reason) for target_id, target in originals.get(key, [])
                    if ident != target_id and (reason := next((why for a in records[target_id] for b in records[ident]
                                                              if (why := evidence(a, b))), None))])
        if len(matches) == 1:
            target_id, target, reason = matches[0]
            before = {"artist_id": artist_id, "into": target_id}
            if attached:
                before["attachment"] = True
            show = {"source_edition": _part(album, ident), "target_edition": _part(target, target_id),
                    "attachment": attached is not None, "edition_warning": _warning(album, editions.get(key, []))}
            if proposal := opened.pop((ident, target_id), None):
                proposal.show_json, proposal.why, proposal.was_json = show, reason, before
                continue
            count += await offer(s, kind="album_edition", subject_type="release", subject_id=ident,
                                 was=before, to={"into": target_id},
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
    if proposal.was_json.get("attachment") and records.get(target) and records.get(proposal.subject_id):
        root = await s.get_one(CatalogRelease, target)
        source = await s.get_one(CatalogRelease, proposal.subject_id)
        album = await registry.combined_edition(s, await registry.editions(s, root), include_attached=False)
        return proposal.was_json if await release_links.match_editions(s, album, await registry.editions(s, source)) else None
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
