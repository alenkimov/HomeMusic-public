"""A catalog's track becomes a track here the moment it matters to someone (`of_catalog`), and a track keeps what
the catalog says of it (`fill_catalog`)."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import merged_records, release_matches, track_records
from app.catalog.models import CATALOGS, CatalogTrack
from app.library import artists, titles, track_names
from app.library.tracks import bind_refs, by_ref, has_file, tracks_by_refs, unnamed_match
from app.matching.normalize import fingerprint, isrc_conflicts
from app.models.library import Track


def _names(c: CatalogTrack) -> dict:
    """What a track says of its song, as the catalog tells it — the name without the credits written into it
    (app/library/titles.py): the catalog's own word is kept whole in `Track.catalog`."""

    title, _, producers = titles.clean(c.title)
    return dict(
        producer=", ".join(producers) or None,
        artist=c.artist, title=title, album=c.album_title, album_artist=c.album_artist,
        track_no=c.track_no, disc_no=c.disc_no, year=c.release_date.year if c.release_date else None,
        duration_s=c.duration_s, isrc=c.isrc.upper() if c.isrc else None, explicit=c.explicit,
        fingerprint=fingerprint(c.artist, title))


async def of_catalog(s: AsyncSession, c: CatalogTrack, *, user_id: int | None = None, word: bool = True,
                     exclude_id: int | None = None) -> Track:
    """The track of this catalog track; made if the Hub does not know the song. A track the Hub has under no
    catalog name yet (an uploaded file, say) that is this very song — the same ISRC, or the same names and length —
    takes the name instead of a second track being made. `word` False: `c` is what somebody else called the song
    (a music service's row matched with the catalog's track), not the catalog's record of it — the track is named
    by it, and the catalog's own word is asked for later (`fill_catalog`)."""

    ref = c.ref if c.source != "nd" else None
    variants = []
    if c.album_ref and ref:
        group = (await release_matches.groups_for(s, [c.album_ref])).get(c.album_ref)
        if group:
            variants = release_matches.track_versions(group, ref)
    track = await by_ref(s, ref)
    if track is not None and track.id == exclude_id:
        track = None
    if track is None and variants:
        known = {k: t for k, t in (await tracks_by_refs(s, [t.ref for t in variants])).items() if t.id != exclude_id}
        track = min(known.values(), key=lambda t: (t.path is None, t.id), default=None)
        if track is None:
            c = merged_records.combined_track(variants)
            ref = c.ref
    said = c.model_dump(mode="json") if word else None
    if track is not None:
        await bind_refs(s, track, [ref, *(t.ref for t in variants)])
        if (track.title == ref or not track.artist) and track.ref == ref:
            # met by its ref alone (a like that said nothing of the song): now it is known what the song is
            for k, v in _names(c).items():
                setattr(track, k, v)
            track.catalog = said or track.catalog
            await artists.credit_track(s, track, credited=c.artists)
        elif said and track.ref == ref and track.renamed_at is None and not isrc_conflicts(c.isrc, track.isrc):
            kept = track.catalog or {}
            if not kept or sum(bool(r) for r in kept.get("artist_refs") or []) < sum(bool(r) for r in c.artist_refs):
                track.catalog = said
            await artists.complete_track_credits(s, track)
        for other in variants:
            await track_names.add_title(s, track, other.title, "catalog")
        return track
    track = await unnamed_match(s, artist=c.artist, title=c.title, duration_s=c.duration_s, isrc=c.isrc, exclude_id=exclude_id)
    if track is not None:
        if ref:
            track.ref = ref
        track.catalog = track.catalog or said
        await bind_refs(s, track, [ref, *(t.ref for t in variants)])
        await artists.complete_track_credits(s, track)
        return track
    track = Track(ref=ref, **_names(c), catalog=said, created_by=user_id)
    s.add(track)
    await s.flush()
    await s.refresh(track)  # what is read with a track (its song, its path) is there to be read: none, for now
    await bind_refs(s, track, [ref, *(t.ref for t in variants)])
    await artists.credit_track(s, track, credited=c.artists)
    for other in variants:
        await track_names.add_title(s, track, other.title, "catalog")
    return track


async def fill_catalog(s: AsyncSession, tracks: Iterable[Track] | None = None, limit: int = 60) -> int:
    """Tracks the catalog knows (`ref`) that do not keep what the catalog says of them get it now: who their artists
    are there, their album, their cover. Such are the tracks made before a track kept it, and the ones made of what
    somebody else called the song — a music service's row, a like that knew only the name: what they keep does not
    say whose record the artist is. Keep identified guest credits even when the track already has a file.
    `tracks`: these ones (an artist's page needs its few at once);
    none: any that lack it, `limit` at a time. Returns how many were filled."""
    def lacks(t: Track) -> bool:
        return bool(t.ref and t.ref.partition(":")[0] in CATALOGS) and not (t.catalog or {}).get("artist_ref")

    rows = [t for t in tracks if lacks(t)] if tracks is not None else list(
        (await s.execute(select(Track).where(
            or_(*(Track.ref.like(f"{source}:%") for source in CATALOGS)),
            or_(Track.catalog.is_(None), Track.catalog["artist_ref"].as_string().is_(None)))
            .order_by(Track.id.desc()).limit(limit))).scalars())
    filled: list[Track] = []
    for t in rows[:limit]:
        c = await track_records.catalog_track(t.ref)
        if c is not None and c.artist_ref:
            t.catalog = c.model_dump(mode="json")
            filled.append(t)
    for t in filled:
        if t.renamed_at is None:
            if await has_file(s, t.id):
                await artists.complete_track_credits(s, t)
            else:
                await artists.credit_track(s, t)
    if filled:
        await s.flush()
    return len(filled)
