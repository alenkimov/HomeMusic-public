"""An artist's releases changed: their editions are to be checked again — one queued job an artist, with every
change asked for gathered in it (`app.tidy.editions` checks)."""

from __future__ import annotations

from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import release_links
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.jobs.queue import enqueue
from app.matching import versions
from app.matching.normalize import normalize_title
from app.models.artists import Artist
from app.models.system import Job

JOB = "tidy_discography"


class ReleaseChanges(BaseModel):
    refs: set[str] = Field(default_factory=set)
    edition_keys: set[tuple[str, str]] = Field(default_factory=set)
    album_recordings: set[str] = Field(default_factory=set)

    def include(self, album: CatalogAlbum) -> None:
        self.refs.add(album.ref)
        if key := edition_key(album):
            self.edition_keys.add(key)
        if album.record_type == "album":
            self.album_recordings.update(release_links.recording_keys(album))

    def extend(self, other: ReleaseChanges) -> None:
        self.refs.update(other.refs)
        self.edition_keys.update(other.edition_keys)
        self.album_recordings.update(other.album_recordings)


def queued_check(artist_id: int):
    return select(Job).where(Job.kind == JOB, Job.status == "queued",
                             Job.payload_json["artist_id"].as_integer() == artist_id).order_by(Job.id).with_for_update()


async def lock_check_queue(s: AsyncSession, artist_id: int) -> None:
    await s.execute(select(func.pg_advisory_xact_lock(7013438, artist_id)))


def check_payload(artist_id: int, changes: ReleaseChanges) -> dict:
    return {"artist_id": artist_id, "changes": changes.model_dump(mode="json")}


async def request(s: AsyncSession, artist_id: int, changes: ReleaseChanges) -> None:
    await lock_check_queue(s, artist_id)
    await s.execute(update(Artist).where(Artist.id == artist_id).values(editions_dirty=True))
    job = await s.scalar(queued_check(artist_id).limit(1))
    if job is None:
        await enqueue(s, JOB, check_payload(artist_id, changes), priority=-4, delay_s=2)
    else:
        combined = ReleaseChanges.model_validate(job.payload_json["changes"])
        combined.extend(changes)
        job.payload_json = check_payload(artist_id, combined)


def whole_tracklist(album: CatalogAlbum) -> list[CatalogTrack]:
    tracks = album.tracks or []
    return tracks if tracks and (album.nb_tracks is None or album.nb_tracks == len(tracks)) else []


def speed_version(title: str) -> tuple[str, str | None]:
    return versions.speed(title)


def edition_key(album: CatalogAlbum) -> tuple[str, str] | None:
    if album.record_type == "album":
        nt = normalize_title(versions.without_expanded(album.title))
        return "album", nt.latin or nt.text
    if album.record_type == "single" and len(tracks := whole_tracklist(album)) == 1:
        name = speed_version(tracks[0].title)[0]
        nt = normalize_title(name)
        return "single", nt.latin or name
    return None
