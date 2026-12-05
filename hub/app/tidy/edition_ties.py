"""A catalog's release tied to an album of the library as an edition of it (proposal «album_edition»): the
evidence that they are one release, the plan of what goes where, and doing it and taking it back."""

from __future__ import annotations

import re
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections, namesakes, registry, release_links
from app.catalog.identity import edition_pairs, edition_version, edition_weight
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.catalog.release_editions import merge_release_editions, part_release_editions
from app.library.artists import Reader, reader_of
from app.matching import versions
from app.matching.normalize import normalize_title
from app.models.accounts import User
from app.models.artists import ArtistRef
from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef
from app.models.tidy import TidyProposal
from app.tidy.edition_recheck import (
    ReleaseChanges,
    edition_key,
    speed_version,
    whole_tracklist,
)
from app.tidy.outcome import After, Changed, NeedsReview

EDITION_SUFFIX = re.compile(r"\s+\([^()]+\)$")


SAME_RECORDING_WEIGHT = 8  # `edition_weight` of one recording by its code (8) or reference (12); below: by name


def evidence(target: CatalogAlbum, source: CatalogAlbum, people: Reader | None = None) -> str | None:
    if target.ref == source.ref:
        return None
    left, right = whole_tracklist(target), whole_tracklist(source)
    if target.record_type == source.record_type == "album":
        if versions.expanded(target.title) or not versions.expanded(source.title):
            return None
        if normalize_title(target.title).text != normalize_title(versions.without_expanded(source.title)).text:
            return None
        if len(left) < 2 or len(right) < len(left):
            return None
        if len(edition_pairs(left, right, people)) == len(left):
            extra = len(right) - len(left)
            return f"Издание Deluxe · основных треков совпало {len(left)} · дополнительных треков {extra}"
        return None
    if target.record_type == source.record_type == "single" and len(left) == len(right) == 1:
        target_name, target_kind = speed_version(left[0].title)
        source_name, source_kind = speed_version(right[0].title)
        target_kind = target_kind or speed_version(target.title)[1]
        source_kind = source_kind or speed_version(source.title)[1]
        if (target_name and target_name == source_name and target_kind is None and source_kind in {"sped up", "slowed"}
                and not (left[0].explicit is not None and right[0].explicit is not None
                         and left[0].explicit != right[0].explicit)):
            return f"Синглы с одной песней · оригинал и {source_kind}"
    return None


def deluxe_confirmed(target: CatalogAlbum, source: CatalogAlbum, people: Reader | None = None) -> bool:
    """A Deluxe edition put with its album by itself: every track of the album has its one recording in the Deluxe,
    in the album's order, told from anything else there alike it — its pair is more alike than any other track of
    either: the same recording by its code where the rest is alike by name only, or the one named the same word for
    word where the rest is named otherwise («I Eat Boys», not «I Eat Boys (feat. dodie)» beside it); a song twice
    under one name is a person's to look at. The Deluxe's other tracks are its bonus tracks: the edition keeps them."""
    if not evidence(target, source, people) or not versions.expanded(source.title):
        return False
    left, right = whole_tracklist(target), whole_tracklist(source)
    pairs = edition_pairs(left, right, people)
    if len(pairs) != len(left):
        return False
    weights = [[edition_weight(a, b, people) for b in right] for a in left]
    def named(a: CatalogTrack, b: CatalogTrack) -> bool:
        return " ".join(a.title.casefold().split()) == " ".join(b.title.casefold().split())

    def told(i: int, j: int) -> bool:
        row = [k for k, w in enumerate(weights[i]) if k != j and w]
        column = [k for k, r in enumerate(weights) if k != i and r[j]]
        if not row and not column:  # alone alike it
            return True
        others = [weights[i][k] for k in row] + [weights[k][j] for k in column]
        if weights[i][j] >= SAME_RECORDING_WEIGHT and max(others) < SAME_RECORDING_WEIGHT:
            return True  # the same recording by its code or reference, the rest alike by name only
        # named the same word for word, the rest otherwise: «I Eat Boys», not «I Eat Boys (feat. dodie)» beside it
        return (named(left[i], right[j]) and not any(named(left[i], right[k]) for k in row)
                and not any(named(left[k], right[j]) for k in column))

    return all(told(i, j) for i, j in pairs)


def speed_confirmed(target: CatalogAlbum, source: CatalogAlbum, people: Reader | None = None) -> bool:
    """A single of a song sped up or slowed down, put with the single of the song by itself: the catalog names its
    one track the same song of the same artists, and nothing but the speed tells them apart (`evidence`) — the
    track's own name says so: one named as the original («Song» in «Song Sped Up») may be the original itself."""
    return bool((why := evidence(target, source, people)) and why.startswith("Синглы с одной песней")
                and speed_version(whole_tracklist(source)[0].title)[1] in {"sped up", "slowed"})


def confirmed_tie(show: dict) -> bool:
    return (show["confirmed_attachment"] or show.get("confirmed_edition", False)) and not show.get("manual_review", False)


def _part(album: CatalogAlbum, ident: int) -> dict:
    return {"id": ident, "title": album.title, "artist": album.artist, "source": album.source,
            "cover": album.cover_small_url or album.cover_url, "tracks": len(whole_tracklist(album)),
            "date": album.release_date.isoformat() if album.release_date else None}


async def artist_records(s: AsyncSession, artist_id: int, ids: set[int] | None = None, *, raw: bool = False,
                   include_attached: bool = False) -> dict[int, list[CatalogAlbum]]:
    profiles = set(await s.scalars(select(ArtistRef.ref).where(ArtistRef.artist_id == artist_id)))
    query = (
        select(ArtistCatalogRelease.profile_ref, CatalogRelease.id, CatalogReleaseRef.album_json)
        .join(CatalogReleaseRef, CatalogReleaseRef.ref == ArtistCatalogRelease.release_ref)
        .join(CatalogRelease, CatalogRelease.id == CatalogReleaseRef.release_id)
        .where(ArtistCatalogRelease.profile_ref.in_(profiles),
               CatalogRelease.merged_into_id.is_(None), CatalogReleaseRef.album_json.is_not(None))
        .order_by(CatalogRelease.id, CatalogReleaseRef.ref)
    )
    if not include_attached:
        query = query.where(CatalogRelease.edition_of_id.is_(None))
    rows = await s.execute(query if ids is None else query.where(CatalogRelease.id.in_(ids)))
    albums: dict[int, list[CatalogAlbum]] = {}
    seen = set()
    for profile, ident, snapshot in rows:
        album = CatalogAlbum.model_validate(snapshot)
        # the artist's: theirs first, or one of the artists of the whole release (a joint single a catalog files
        # under the other one) — as their discography shows it; not a compilation with one track of theirs
        if (album.ref not in seen and ({album.artist_ref, *(album.artist_refs or [])} & profiles)
                and album.ref not in namesakes.of(profile) and whole_tracklist(album)):
            albums.setdefault(ident, []).append(album)
            seen.add(album.ref)
    if raw:
        return albums
    fixed = iter(await corrections.albums(s, (album for copies in albums.values() for album in copies)))
    return {ident: [next(fixed) for _ in copies] for ident, copies in albums.items()}


def _warning(album: CatalogAlbum, siblings: list[CatalogAlbum], target: CatalogAlbum, people: Reader | None = None) -> str | None:
    """What makes the release doubtful: another release of the same name — the same version of it, not «(Slowed)»
    beside the original, nor the release it is put with — whose catalog labels a track's version otherwise, or
    dates it otherwise."""
    name = normalize_title(album.title)
    for other in siblings:
        theirs = normalize_title(other.title)
        if (other.ref in (album.ref, target.ref) or name.text != theirs.text
                or (name.version or "").casefold() != (theirs.version or "").casefold()
                or len(whole_tracklist(album)) != len(whole_tracklist(other))):
            continue
        for track, peer in zip(whole_tracklist(album), whole_tracklist(other), strict=True):
            if (edition_version(track) and edition_version(track) != edition_version(peer)
                    and normalize_title(track.title).text == normalize_title(peer.title).text):
                return f"В похожем издании иначе подписана версия трека «{track.title}»"
        year_a = album.release_date.year if album.release_date else album.year
        year_b = other.release_date.year if other.release_date else other.year
        if year_a and year_b and year_a < year_b and len(edition_pairs(whole_tracklist(album), whole_tracklist(other), people)) == len(whole_tracklist(album)):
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
    fixed = await corrections.albums(s, [release_links.edition_snapshot(row) for row in roots.values()])
    albums = {
        ident: (await registry.combined_edition(s, [row, *children[ident]], include_attached=False)
                if ident in children else snapshot)
        for (ident, row), snapshot in zip(roots.items(), fixed, strict=True)
    }
    return await registry.with_copy_codes(s, albums), {
        ident for ident, group in children.items() if any(row.album_json.get("record_type") == "album" for row in group)}


def _studio_albums(albums: dict[int, CatalogAlbum], candidates: set[int], people: Reader | None = None) -> dict[int, CatalogAlbum]:
    tracks = defaultdict(list)
    for ident, album in albums.items():
        if album.release_date:
            for track in album.tracks or []:
                tracks[normalize_title(track.title).text].append((ident, track))
    result = {}
    for ident, album in albums.items():
        if ident not in candidates:
            continue
        copied = set()
        earlier_titles = set()
        name = normalize_title(EDITION_SUFFIX.sub("", album.title)).text
        if album.release_date:
            for track in album.tracks or []:
                for other, prior in tracks[normalize_title(track.title).text]:
                    previous = albums[other]
                    earlier = normalize_title(EDITION_SUFFIX.sub("", previous.title)).text
                    if (earlier != name and (album.release_date - previous.release_date).days >= 90
                            and release_links.recording_weight(prior, track, people)):
                        copied.add(track.ref)
                        earlier_titles.add(earlier)
        if len(earlier_titles) < 2 or len(copied) < max(4, len(album.tracks or []) // 2):
            result[ident] = album
    return result


def _attachment(single: CatalogAlbum, albums: dict[int, CatalogAlbum], grouped: set[int],
                people: Reader | None = None) -> tuple[int, str] | None:
    candidates = {ident: pairs for ident, album in albums.items() if (pairs := release_links.matches(album, single, people))}
    if not candidates:
        return None
    titles = {ident: normalize_title(albums[ident].title).text for ident in candidates}
    for ident in list(candidates):
        shorter = normalize_title(EDITION_SUFFIX.sub("", versions.without_expanded(albums[ident].title))).text
        if any(other != ident and titles[other] == shorter and (
            shorter != titles[ident] or (versions.expanded(albums[ident].title) and not versions.expanded(albums[other].title))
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


async def plan(s: AsyncSession, records: dict[int, list[CatalogAlbum]], *, affected: set[int] | None = None,
               changes: ReleaseChanges | None = None, allow_attachments: bool = True,
               ) -> tuple[set[int] | None, list[tuple[int, int, str, dict]]]:
    albums = {ident: copies[0] for ident, copies in records.items()}
    keys = {ident: set().union(*(release_links.recording_keys(album) for album in copies)) for ident, copies in records.items()}
    subjects = affected
    if affected is not None and changes is not None:
        current = changes.model_copy(deep=True)
        for ident in affected:
            for album in records.get(ident, []):
                current.include(album)
        related = current.album_recordings | {key for ident, album in albums.items() if album.record_type == "album"
                                              and keys[ident] & current.album_recordings for key in keys[ident]}
        subjects = affected | {ident for ident, album in albums.items()
                               if edition_key(album) in current.edition_keys or (
                                   album.record_type in release_links.SHORT_RELEASES and keys[ident] & related)}
    candidates = [(ident, album) for ident, album in albums.items() if subjects is None or ident in subjects]
    wanted = {key for ident, album in candidates if album.record_type in release_links.SHORT_RELEASES for key in keys[ident]}
    targets, grouped = await _attached_targets(s, albums) if wanted and allow_attachments else ({}, set())
    target_keys = {ident: release_links.recording_keys(album) for ident, album in targets.items()}
    # who is who on all of them, as the Hub knows: one artist under every name and catalog record of theirs
    people = await reader_of(s, [*(a for copies in records.values() for a in copies), *targets.values()])
    targets = _studio_albums(targets, {ident for ident, keys in target_keys.items() if keys & wanted}, people)
    originals: dict[tuple[str, str], list[tuple[int, CatalogAlbum]]] = {}
    editions: dict[tuple[str, str], list[CatalogAlbum]] = {}
    for ident, album in albums.items():
        key = edition_key(album)
        if not key:
            continue
        editions.setdefault(key, []).append(album)
        if not (versions.expanded(album.title) or speed_version(album.title)[1]):
            originals.setdefault(key, []).append((ident, album))
    proposals = []
    for ident, album in candidates:
        key = edition_key(album)
        proof = release_links.AttachmentEvidence()
        attached = (_attachment(album, {i: target for i, target in targets.items() if target_keys[i] & keys[ident]}, grouped, people)
                    if album.record_type in release_links.SHORT_RELEASES else None)
        if attached:
            target_id, reason = attached
            source = await s.get_one(CatalogRelease, ident)
            children = await registry.editions(s, source)
            target = targets[target_id]
            pairs = await release_links.match_editions(s, target, children)
            if not pairs:
                attached = None
            else:
                proof = await release_links.attachment_evidence(s, target, children, pairs)
        matches = ([(target_id, albums[target_id], reason)] if attached else
                   [(target_id, target, reason) for target_id, target in originals.get(key, [])
                    if ident != target_id and (reason := next((why for a in records[target_id] for b in records[ident]
                                                              if (why := evidence(a, b, people))), None))])
        if len(matches) == 1:
            target_id, target, reason = matches[0]
            warning = _warning(album, editions.get(key, []), target, people)
            show = {"source_edition": _part(album, ident), "target_edition": _part(target, target_id),
                    "attachment": attached is not None, "edition_warning": warning,
                    "confirmed_attachment": proof.confirmed and not warning,
                    "confirmed_edition": not attached and not warning and any(
                        deluxe_confirmed(a, b, people) or speed_confirmed(a, b, people) for a in records[target_id] for b in records[ident]),
                    "spotify_isrc_refs": sorted(proof.missing_spotify_refs) if not warning else []}
            proposals.append((ident, target_id, reason, show))
    return subjects, proposals


async def now(s: AsyncSession, proposal: TidyProposal) -> dict | None:
    artist_id, target = proposal.was_json["artist_id"], proposal.to_json["into"]
    records = await artist_records(s, artist_id, {proposal.subject_id, target})
    if proposal.was_json.get("attachment") and records.get(target) and records.get(proposal.subject_id):
        root = await s.get_one(CatalogRelease, target)
        source = await s.get_one(CatalogRelease, proposal.subject_id)
        album = await registry.combined_edition(s, await registry.editions(s, root), include_attached=False)
        return proposal.was_json if await release_links.match_editions(s, album, await registry.editions(s, source)) else None
    people = await reader_of(s, [a for copies in records.values() for a in copies])
    if any(evidence(a, b, people) for a in records.get(target, []) for b in records.get(proposal.subject_id, [])):
        return proposal.was_json
    return None


async def still_confirmed(s: AsyncSession, proposal: TidyProposal) -> bool:
    if not proposal.sure or proposal.show_json.get("manual_review"):
        return False
    records = await artist_records(s, proposal.was_json["artist_id"])
    _, proposals = await plan(s, records, affected={proposal.subject_id})
    return any(target == proposal.to_json["into"] and confirmed_tie(show) for _, target, _, show in proposals)


async def apply(s: AsyncSession, user: User, proposal: TidyProposal, after: After, skip: frozenset[str], *,
                automatic: bool = False) -> dict:
    from fastapi import HTTPException

    try:
        target, undo = await merge_release_editions(s, user, proposal.to_json["into"], proposal.subject_id,
                                                   require_confirmed_attachment=automatic and bool(proposal.was_json.get("attachment")))
    except HTTPException as error:
        if automatic and error.status_code in (403, 404, 422):
            raise NeedsReview(str(error.detail)) from error
        raise
    if not undo:
        raise Changed("Эти издания уже объединены")
    after.scan = "library" in undo
    return {**undo, "release_id": target}


async def revert(s: AsyncSession, user: User, proposal: TidyProposal, after: After) -> None:
    after.scan = await part_release_editions(s, user, proposal.undo_json)
