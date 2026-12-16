"""One song, several recordings of it.

A track (`Track`) is a recording: the album cut, the older take with a guest, a remix, a live one. They are tracks
of their own — each in its album, with its artists, its length and its files — and nothing of one is written into
another. What ties them is the song they all are (`Song`): the tracks of one song are its versions (`SongTrack`),
each with a word for what it is («старая версия», «Deluxe», «remix»). A track that is nobody's version has no
song row: it is the song by itself.

Versions are one group: a track joined to any of them is a version of them all, and two songs whose tracks turn out
to be one song become one. One version of a song is the preferred one — what a list that shows the song once
shows, and what plays by itself. It is said by hand, for everyone here; until somebody says otherwise it is the
track the others were joined to. What a listener likes is their own matter, and is of a track, not of a song.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Integer, case, cast, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app import audit
from app.catalog import corrections
from app.library import song_search
from app.library.artwork import track_cover_url
from app.library.files import mains
from app.matching.normalize import isrc_conflicts, split_version
from app.models.catalog import CatalogCorrection, CatalogReleaseTrackLink
from app.models.library import Album, LibraryEvent, Song, SongTrack, Track, TrackApart, TrackCatalogRef, TrackFile
from app.providers.base import TrackQuery


async def _row(s: AsyncSession, track_id: int) -> SongTrack | None:
    return await s.get(SongTrack, track_id)


async def manually_separated(s: AsyncSession, track_ids: Iterable[int] | None = None) -> set[frozenset[int]]:
    split = LibraryEvent.diff_json["different_song_from"]
    query = select(LibraryEvent.entity_id, split[1]).where(
        LibraryEvent.entity_type == "track",
        LibraryEvent.diff_json.has_key("different_song_from"),
    )
    if track_ids is not None:
        query = query.where(LibraryEvent.entity_id.in_(track_ids))
    return {frozenset((track_id, other)) for track_id, previous in await s.execute(query) for other in previous}


async def _verified_members(s: AsyncSession, track_ids: Iterable[int]) -> dict[int, tuple[int, int]]:
    rows = (await s.execute(
        select(Track.id, SongTrack.track_id, SongTrack.song_id).select_from(Track)
        .join(CatalogCorrection, CatalogCorrection.audio_ref == Track.ref)
        .join(TrackCatalogRef, TrackCatalogRef.ref == CatalogCorrection.ref)
        .join(SongTrack, SongTrack.track_id == TrackCatalogRef.track_id)
        .where(Track.id.in_(track_ids), CatalogCorrection.field == "track_title", CatalogCorrection.active)
        .distinct()
    )).all()
    matched: dict[int, set[tuple[int, int]]] = {}
    for alias, member, song in rows:
        matched.setdefault(alias, set()).add((member, song))
    return {alias: next(iter(members)) for alias, members in matched.items() if len(members) == 1}


async def label_of(s: AsyncSession, track_id: int) -> str | None:
    label = await s.scalar(select(SongTrack.label).where(SongTrack.track_id == track_id))
    return label or await s.scalar(
        select(CatalogReleaseTrackLink.label).join(TrackCatalogRef, TrackCatalogRef.ref == CatalogReleaseTrackLink.track_ref)
        .where(TrackCatalogRef.track_id == track_id, CatalogReleaseTrackLink.relation == "version")
        .order_by(CatalogReleaseTrackLink.release_id).limit(1),
    )


async def label_index(s: AsyncSession) -> list[dict[str, Any]]:
    """Identify labeled recordings by their exact aliases, including files still known by an older song id."""
    labeled = SongTrack.label.is_not(None) & (SongTrack.label != "")
    rows = (await s.execute(
        select(SongTrack.track_id, SongTrack.label, Track.ref, TrackFile.nd_song_id)
        .join(Track, Track.id == SongTrack.track_id)
        .outerjoin(TrackFile, TrackFile.track_id == Track.id)
        .where(labeled)
    )).all()
    out: dict[int, dict[str, Any]] = {}
    for track_id, label, ref, nd in rows:
        entry = out.setdefault(track_id, {
            "track_id": track_id, "label": label, "ref": ref, "nd_song_ids": set(), "source_urls": [],
        })
        if nd:
            entry["nd_song_ids"].add(nd)
    if out:
        # A provider's URL only identifies a recording when all its saved copies belong to that recording.
        labeled_urls = select(TrackFile.source_url).join(SongTrack, SongTrack.track_id == TrackFile.track_id).where(labeled)
        urls = (await s.execute(
            select(TrackFile.source_url, func.min(TrackFile.track_id))
            .where(TrackFile.source_url.in_(labeled_urls))
            .group_by(TrackFile.source_url)
            .having(func.count(func.distinct(TrackFile.track_id)) == 1)
        )).all()
        for url, track_id in urls:
            out[track_id]["source_urls"].append(url)
    # the version the AI or a person told of a name's tail (`version_tail`) is what the track is, before a label
    told = (await s.execute(select(Track.id, Track.version, Track.ref, TrackFile.nd_song_id)
                            .outerjoin(TrackFile, TrackFile.track_id == Track.id)
                            .where(Track.version.is_not(None), Track.version != ""))).all()
    for track_id, version, ref, nd in told:
        entry = out.setdefault(track_id, {"track_id": track_id, "label": version, "ref": ref, "nd_song_ids": set(),
                                          "source_urls": []})
        entry["label"] = version
        if nd:
            entry["nd_song_ids"].add(nd)
    return [{**entry, "nd_song_ids": sorted(entry["nd_song_ids"])} for entry in out.values()]


@dataclass
class _Group:
    members: set[int] = field(default_factory=set)
    manual: dict[int, SongTrack] = field(default_factory=dict)
    originals: set[int] = field(default_factory=set)
    labels: dict[int, str] = field(default_factory=dict)


async def _groups(s: AsyncSession, ids: set[int]) -> tuple[dict[int, _Group], dict[int, tuple[int, int]]]:
    if not ids:
        return {}, {}
    original, alternate = aliased(TrackCatalogRef), aliased(TrackCatalogRef)
    original_local, alternate_local = aliased(Track), aliased(Track)
    relation = CatalogReleaseTrackLink
    base_id = func.coalesce(original.track_id, original_local.id)
    version_id = func.coalesce(alternate.track_id, alternate_local.id)
    aliases = await _verified_members(s, ids)
    remaining = ids | {member for member, _ in aliases.values()}
    seen: set[int] = set()
    manuals: dict[int, SongTrack] = {}
    edges: dict[tuple[int, int], str] = {}
    while remaining:
        seen.update(remaining)
        song_ids = select(SongTrack.song_id).where(SongTrack.track_id.in_(remaining))
        manuals.update((row.track_id, row) for row in await s.scalars(
            select(SongTrack).where(SongTrack.song_id.in_(song_ids)),
        ))
        rows = await s.execute(
            select(base_id, version_id, relation.label)
            .select_from(relation)
            .outerjoin(original, original.ref == relation.album_track_ref)
            .outerjoin(alternate, alternate.ref == relation.track_ref)
            .outerjoin(original_local, original_local.id == cast(case(
                (relation.album_track_ref.startswith("lib:"), func.substr(relation.album_track_ref, 5)),
            ), Integer))
            .outerjoin(alternate_local, alternate_local.id == cast(case(
                (relation.track_ref.startswith("lib:"), func.substr(relation.track_ref, 5)),
            ), Integer))
            .where(relation.relation == "version", base_id != version_id,
                   base_id.in_(remaining) | version_id.in_(remaining))
            .order_by(relation.release_id, relation.track_ref),
        )
        for base, other, label in rows:
            edges.setdefault((base, other), label)
        remaining = (manuals.keys() | {i for edge in edges for i in edge}) - seen

    links: dict[int, set[int]] = {}
    first: dict[int, int] = {}
    for tid, row in manuals.items():
        base = first.setdefault(row.song_id, tid)
        links.setdefault(base, set()).add(tid)
        links.setdefault(tid, set()).add(base)
    for base, other in edges:
        links.setdefault(base, set()).add(other)
        links.setdefault(other, set()).add(base)
    groups: dict[int, _Group] = {}
    for tid in links:
        if tid in groups:
            continue
        group, pending = _Group(), [tid]
        while pending:
            member = pending.pop()
            if member in group.members:
                continue
            group.members.add(member)
            groups[member] = group
            pending.extend(links[member] - group.members)
    for tid, row in manuals.items():
        groups[tid].manual[tid] = row
    for (base, other), label in edges.items():
        groups[base].originals.add(base)
        groups[other].labels.setdefault(other, label)
    for tid, (member, _) in aliases.items():
        if tid not in groups and member in groups:
            groups[tid] = groups[member]
    return groups, aliases


async def counts(s: AsyncSession, track_ids: Iterable[int]) -> dict[int, int]:
    ids = {i for i in track_ids if i}
    groups, _ = await _groups(s, ids)
    return {tid: len(groups[tid].members) for tid in ids if tid in groups}


async def songs_of(s: AsyncSession, track_ids: Iterable[int]) -> dict[int, tuple[int, int | None]]:
    """track -> (its song, the song's preferred track), for the tracks that are a version of something."""
    ids = list({i for i in track_ids if i})
    if not ids:
        return {}
    rows = (await s.execute(select(SongTrack.track_id, SongTrack.song_id, Song.preferred_track_id)
                            .join(Song, Song.id == SongTrack.song_id).where(SongTrack.track_id.in_(ids)))).all()
    return {tid: (sid, pref) for tid, sid, pref in rows}


async def mark(s: AsyncSession, outs: list[Any]) -> None:
    """Say on each track of a list how many versions its song has (`versions`; 0: it is nobody's version)."""
    many = await counts(s, [o.library_track_id for o in outs if getattr(o, "library_track_id", None)])
    for o in outs:
        o.versions = many.get(getattr(o, "library_track_id", None) or 0, 0)


async def once(s: AsyncSession, outs: list[Any], track_id=lambda o: getattr(o, "library_track_id", None),
               *, replace=lambda first, preferred: preferred) -> list[Any]:
    """A list that shows a song once (a search, an artist's most listened, what plays by itself): of the versions
    of one song that are in it only one stays — the preferred one where it is among them, else the first — in the
    place of the first of them. Tracks that are nobody's version stay as they are."""
    told = await songs_of(s, [track_id(o) for o in outs if track_id(o)])
    if not told:
        return outs
    at: dict[int, int] = {}  # a song -> where its one row stands
    out: list[Any] = []
    for o in outs:
        tid = track_id(o)
        hit = told.get(tid) if tid else None
        if hit is None:
            out.append(o)
        elif hit[0] not in at:
            at[hit[0]] = len(out)
            out.append(o)
        elif tid == hit[1]:
            pos = at[hit[0]]
            out[pos] = replace(out[pos], o)
    return out


def _guess(title: str) -> str | None:
    """A word for what a recording is, where its own name says so: «(Deluxe)», «- Live», «(Remix)»."""
    try:
        version = split_version(title)[1]
    except (ValueError, TypeError):
        version = None
    return version.strip()[:64] if version and version.strip() else None


async def _cover(s: AsyncSession, t: Track) -> str | None:
    own = track_cover_url(t)
    if own:
        return own
    if t.album_id:
        album = await s.get(Album, t.album_id)
        if album is not None and album.cover_path:
            return f"/api/library/albums/{album.id}/cover"
    cat = t.catalog or {}
    return cat.get("cover_small_url") or cat.get("cover_url")


async def _out(s: AsyncSession, t: Track, row: SongTrack | None, preferred: bool, file: Any) -> dict[str, Any]:
    q = TrackQuery(title=t.title, artist=t.artist)
    verified = await corrections.query(s, f"lib:{t.id}", q) if not t.renamed_at else q
    return {
        "track_id": t.id, "title": verified.title, "artist": t.artist, "album": t.album, "duration_s": t.duration_s,
        "verified_audio_ref": f"ym:{verified.yandex_id}" if verified.yandex_id else None,
        "label": row.label if row else None, "preferred": preferred, "cover_url": await _cover(s, t),
        "ref": t.ref, "nd_song_id": file.nd_song_id if file is not None else None,
        "codec": file.codec if file is not None else None, "bitrate_kbps": file.bitrate_kbps if file is not None else None,
        "has_file": file is not None,
    }


_CATALOG_DUP_DURATION_S = 5


def _dedupe_catalog_order(
    order: list[int],
    tracks: dict[int, Track],
    group: _Group,
    files: dict[int, TrackFile],
    keep_id: int,
) -> list[int]:
    """Collapse duplicate catalog-linked version tracks representing the same recording (same label, duration, ISRC)."""
    kept: list[int] = []
    # label_key -> list of indices in `kept` for catalog-only version tracks
    by_label: dict[str, list[int]] = {}
    for tid in order:
        if tid in group.manual or tid in group.originals:
            kept.append(tid)
            continue
        lbl = (group.labels.get(tid) or "").strip().lower()
        if not lbl:
            kept.append(tid)
            continue
        cand = tracks[tid]
        matched_pos: int | None = None
        for pos in by_label.get(lbl, ()):
            prev_id = kept[pos]
            prev = tracks[prev_id]
            if isrc_conflicts(cand.isrc, prev.isrc):
                continue
            if cand.duration_s and prev.duration_s and abs(cand.duration_s - prev.duration_s) > _CATALOG_DUP_DURATION_S:
                continue
            matched_pos = pos
            break
        if matched_pos is None:
            by_label.setdefault(lbl, []).append(len(kept))
            kept.append(tid)
        else:
            prev_id = kept[matched_pos]
            prev_rank = (prev_id != keep_id, prev_id not in files, not bool(tracks[prev_id].isrc), prev_id)
            cand_rank = (tid != keep_id, tid not in files, not bool(cand.isrc), tid)
            if cand_rank < prev_rank:
                kept[matched_pos] = tid
    return kept


async def card(s: AsyncSession, track: Track) -> dict[str, Any]:
    """The song a track is, as the window shows it: every version — the preferred one first, then as they were
    joined — with what each is and what it plays from. A track that is nobody's version is the only one."""
    groups, aliases = await _groups(s, {track.id})
    group = groups.get(track.id)
    if group is None:
        files = await mains(s, [track.id])
        return {"track_id": track.id, "song_id": None, "title": track.title,
                "versions": [await _out(s, track, None, True, files.get(track.id))]}
    member = track.id if track.id in group.members else aliases[track.id][0]
    row = group.manual.get(member)
    manual = sorted(group.manual.values(), key=lambda entry: (entry.joined_at, entry.track_id))
    song = await s.get(Song, (row or manual[0]).song_id) if manual else None
    if song is not None:
        preferred_id = song.preferred_track_id if song.preferred_track_id in group.members else None
    else:
        preferred_id = min(group.originals or {member})
    first_id = preferred_id if preferred_id is not None else min(
        group.originals or {manual[0].track_id if manual else member},
    )
    order = [first_id, *(entry.track_id for entry in manual if entry.track_id != first_id)]
    order.extend(sorted(group.members - set(order)))
    tracks = {t.id: t for t in await s.scalars(select(Track).where(Track.id.in_(order)))}
    files = await mains(s, order)
    order = _dedupe_catalog_order(order, tracks, group, files, member)
    out = []
    for tid in order:
        entry = group.manual.get(tid)
        version = await _out(s, tracks[tid], entry, preferred_id is not None and tid == preferred_id, files.get(tid))
        if entry is None:
            version.update(label=group.labels.get(tid), catalog_link=True)
        out.append(version)
    return {"track_id": member, "song_id": song.id if song else None, "title": out[0]["title"], "versions": out}


def _journal(s: AsyncSession, user_id: int | None, track_id: int, changes: dict[str, list[Any]]) -> None:
    audit.record_edit(s, "track", track_id, changes, user_id=user_id)


async def link(s: AsyncSession, user_id: int | None, of: Track, other: Track, *, prefer_of: bool = True) -> None:
    """`other` is another recording of the song `of` is. A song is made of the two where neither had one (`of` is
    the preferred version when `prefer_of` is True, else left unset so both stand as equal versions); where both had,
    the two songs are one from now on."""
    if of.id == other.id:
        raise ValueError("Это тот же трек")
    mine, theirs = await _row(s, of.id), await _row(s, other.id)
    if mine is None:
        song = Song(preferred_track_id=of.id if prefer_of else None)
        s.add(song)
        await s.flush()
        mine = SongTrack(track_id=of.id, song_id=song.id, label=_guess(of.title))
        s.add(mine)
        await s.flush()
    if theirs is None:
        s.add(SongTrack(track_id=other.id, song_id=mine.song_id, label=_guess(other.title)))
    elif theirs.song_id != mine.song_id:
        gone = theirs.song_id
        await s.execute(update(SongTrack).where(SongTrack.song_id == gone).values(song_id=mine.song_id))
        await s.execute(delete(Song).where(Song.id == gone))
    else:
        return
    _journal(s, user_id, other.id, {"version_of": [None, of.title]})
    audit.record(
        s,
        "track",
        of.id,
        category="link",
        kind="version.added",
        diff={"version_added": [None, other.title]},
        meta={"version_track_id": other.id, "label": _guess(other.title)},
        actor_user_id=user_id,
        ref_type="track",
        ref_id=other.id,
    )
    await s.flush()


async def unlink(s: AsyncSession, user_id: int | None, track: Track, *, keep_separate: bool = False) -> set[int]:
    """The track is not a version of that song after all. A song left with one track is no song of several: the
    track is by itself again."""
    row = await _row(s, track.id)
    if row is None:
        return set()
    song_id = row.song_id
    await s.delete(row)
    await s.flush()
    left = (await s.execute(select(SongTrack.track_id).where(SongTrack.song_id == song_id).order_by(SongTrack.joined_at, SongTrack.track_id))).scalars().all()
    if len(left) < 2:
        await s.execute(delete(SongTrack).where(SongTrack.song_id == song_id))
        await s.execute(delete(Song).where(Song.id == song_id))
    else:
        song = await s.get(Song, song_id)
        if song is not None and song.preferred_track_id is not None and song.preferred_track_id not in left:
            song.preferred_track_id = left[0]
    changes: dict[str, list[Any]] = {"version_of": ["", None]}
    if keep_separate and left:
        pairs = [{"low_id": min(track.id, other), "high_id": max(track.id, other)} for other in left]
        await s.execute(insert(TrackApart).values(pairs).on_conflict_do_nothing())
        changes["different_song_from"] = [[], left]
    _journal(s, user_id, track.id, changes)
    await s.flush()
    return {track.id, *left}


async def prefer(s: AsyncSession, user_id: int | None, track: Track) -> None:
    """This version is the song's preferred one, for everyone here."""
    row = await _row(s, track.id)
    if row is None:
        raise ValueError("У трека нет других версий")
    song = await s.get(Song, row.song_id)
    if song is not None and song.preferred_track_id != track.id:
        _journal(s, user_id, track.id, {"preferred_version": [song.preferred_track_id, track.id]})
        song.preferred_track_id = track.id
        await s.flush()


async def label(s: AsyncSession, user_id: int | None, track: Track, text: str | None) -> None:
    """What the version is, in a word («старая версия»); nothing: what its name says, if it says."""
    row = await _row(s, track.id)
    if row is None:
        raise ValueError("У трека нет других версий")
    text = " ".join((text or "").split())[:64] or None
    if text != row.label:
        _journal(s, user_id, track.id, {"version_label": [row.label, text]})
        row.label = text
        await s.flush()


async def candidates(s: AsyncSession, track: Track, q: str, limit: int = 12) -> list[dict[str, Any]]:
    """Tracks of the library that may be joined to the song as its versions: found by the words, not its versions yet."""

    groups, _ = await _groups(s, {track.id})
    group = groups.get(track.id)
    taken = group.members | {track.id} if group else {track.id}
    found = [t for t, _ in await song_search.found(s, q, limit + len(taken)) if t.id not in taken][:limit]
    files = await mains(s, [t.id for t in found])
    return [await _out(s, t, None, False, files.get(t.id)) for t in found]
