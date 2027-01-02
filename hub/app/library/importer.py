"""Import an audio file into MUSIC_ROOT/library: album row, tags, atomic move, Track row (PLAN 8.4).

Navidrome is not notified here: callers enqueue an `nd_scan` job (coalesced) that scans and links nd ids.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import uuid
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any

from mutagen import MutagenError
from pydantic import BaseModel
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, tags
from app.catalog import registry, release_links, release_matches
from app.config import get_settings
from app.library import (
    acoustic,
    album_names,
    artists,
    covers_kept,
    files,
    importer,
    loudness,
    probe,
    tagger,
    titles,
    track_names,
)
from app.library.album_names import catalog_uid
from app.library.artists import key
from app.library.files import kept, main_of, trash
from app.library.layout import (
    album_dirname,
    canonical_relpath,
    library_abs,
    lock_library,
    move_file,
    next_version_path,
    sanitize_component,
    track_filename,
    unique_path,
)
from app.library.tracks import bind_refs, by_ref, catalog_bound, dz_id, dz_ref
from app.matching.normalize import fingerprint, normalize_title
from app.matching.search_keys import album_split_key
from app.models.artists import AlbumArtist
from app.models.base import utcnow
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.library import Album, AlbumName, LibraryEvent, Track, TrackFile

log = logging.getLogger(__name__)


class ImportSpec(BaseModel):
    artist: str
    title: str
    artists: list[str] = []
    artist_refs: list[str | None] = []  # the catalog's records of `artists`, in their order (None: not said)
    producer: str | None = None  # who made the beat (taken out of the name where it carried it)
    album: str | None = None
    album_artist: str | None = None
    album_id: int | None = None  # existing Hub album (uploads, editor)
    catalog_album_ref: str | None = None
    album_confirmed: bool = False
    year: int | None = None
    release_date: date | None = None
    release_type: str | None = None
    track_no: int | None = None
    track_total: int | None = None
    disc_no: int | None = None
    genre: str | None = None
    genre_source: str | None = None
    isrc: str | None = None
    explicit: bool | None = None
    deezer_track_id: str | None = None
    ref: str | None = None  # the catalog track the file is of (a Deezer id alone is "dz:<id>")
    track_id: int | None = None  # the track the file is of, when the Hub knows it already
    deezer_album_id: str | None = None
    upc: str | None = None
    cover: bytes | None = None
    source: str | None = None
    source_url: str | None = None
    source_upload_date: date | None = None
    duration_s: int | None = None
    bitrate_kbps: int | None = None
    codec: str | None = None
    warnings: list[str] = []
    added_by: int | None = None
    force: bool = False  # explicit re-download: keep the old file, add a "[vN]" version next to it
    chroma: bytes | None = None  # the picture of the file's sound, when it is drawn already (an upload / preview check)
    loudness_info: loudness.LoudnessInfo | None = None  # precomputed EBU R128 + silence bounds on staging file
    # what brings the file, for the journal of the track's files (`library.files`): download / upload / picked /
    # upgrade; and the download it came by
    why: str = "download"
    download_item_id: int | None = None
    personal_only: bool = False


def album_reldir(album: Album) -> PurePosixPath:
    return PurePosixPath(sanitize_component(album.album_artist), album_dirname(album.year, album.title))


def has_cover(a: Album) -> bool:
    return (library_abs(album_reldir(a)) / "cover.jpg").is_file()


def track_reldir(track: Track, album: Album | None) -> PurePosixPath:
    return album_reldir(album) if album else PurePosixPath("_Без альбома", sanitize_component(track.artist))


async def find_album(s: AsyncSession, *, title: str, album_artist: str, deezer_album_id: str | None,
                     upc: str | None = None, year: int | None = None, catalog_refs: tuple[str, ...] = (),
                     track_refs: tuple[str, ...] = ()) -> Album | None:
    if catalog_refs:
        registered = (select(func.coalesce(CatalogRelease.edition_of_id, CatalogRelease.id))
                      .join(CatalogReleaseRef).where(CatalogReleaseRef.ref.in_(catalog_refs)))
        if a := await s.scalar(select(Album).join(CatalogRelease).where(
            CatalogRelease.id.in_(registered),
        ).order_by(Album.id).limit(1)):
            return a
    if deezer_album_id:
        a = (
            await s.execute(select(Album).where(Album.deezer_album_id == str(deezer_album_id)).limit(1))
        ).scalar_one_or_none()
        if a:
            return a
    if catalog_refs:
        known = (await s.scalars(select(Album).where(Album.uid.in_([catalog_uid(ref) for ref in catalog_refs])))).all()
        by_uid = {a.uid: a for a in known}
        for ref in catalog_refs:
            if a := by_uid.get(catalog_uid(ref)):
                return a
        album_ids = select(Track.album_id).where(or_(
            Track.ref.in_(track_refs), Track.catalog["album_ref"].as_string().in_(catalog_refs),
        ))
        if a := await s.scalar(select(Album).where(Album.id.in_(album_ids)).order_by(Album.id).limit(1)):
            return a
    nt = normalize_title(title)
    rows = (await s.execute(select(Album).where(Album.title == title))).scalars().all()
    if not rows:
        # same album typed with a different case/ё/punctuation: use indexed split_key + artist albums first
        skey = album_split_key(title, album_artist)
        conds = []
        if skey:
            conds.append(Album.split_key == skey)
        if who := await artists.holder(s, album_artist):
            conds.append(Album.id.in_(select(AlbumArtist.album_id).where(AlbumArtist.artist_id == who.id)))
        if conds:
            rows = (await s.execute(select(Album).where(or_(*conds)))).scalars().all()
        if not rows:
            rows = (await s.execute(select(Album))).scalars().all()
    # whose album it is: the artist here under any spelling of theirs («Auktyon» of a catalog is «Аукцыон» here)
    people = await artists.reader(s, [album_artist, *(a.album_artist for a in rows)])
    na = people.who(album_artist)

    def compatible(a: Album) -> bool:
        return (people.who(a.album_artist) == na
                and not (deezer_album_id and a.deezer_album_id and a.deezer_album_id != str(deezer_album_id))
                and not (upc and a.upc and a.upc.lstrip("0") != upc.lstrip("0"))
                and not (year and a.year and year != a.year))
    for a in rows:
        current = normalize_title(a.title)
        if (current.latin or current.text, current.version) == (nt.latin or nt.text, nt.version) and compatible(a):
            return a
    if catalog_refs:
        former = (await s.scalars(select(Album).join(AlbumName).where(
            AlbumName.key == key(title), AlbumName.source.in_(["catalog", "renamed"]),
        ))).all()
        matches = [a for a in former if compatible(a)]
        if len(matches) == 1:
            return matches[0]
    return None


async def get_or_create_album(s: AsyncSession, spec: ImportSpec) -> Album:
    if spec.album_id:
        a = await s.get(Album, spec.album_id)
        if a is None:
            raise ValueError(f"album {spec.album_id} not found")
        return a
    title = spec.album or spec.title
    album_artist = spec.album_artist or spec.artist
    ref = spec.catalog_album_ref or dz_ref(spec.deezer_album_id)
    if ref and (release := await registry.by_address(s, ref)):
        root = await registry.primary(s, release)
        if root.id != release.id or len(await registry.editions(s, root)) > 1:
            if root.album_id is not None and (current := await s.get(Album, root.album_id)):
                return current
            head = release_links.edition_snapshot(root)
            spec = spec.model_copy(update={
                "album": head.title, "album_artist": head.artist, "year": head.year,
                "release_date": head.release_date, "upc": head.upc, "genre": head.genre,
                "release_type": "compilation" if head.record_type == "compile" else head.record_type,
                "deezer_album_id": head.id if head.source == "dz" else None,
            })
            title, album_artist = head.title, head.artist
    group = (await release_matches.groups_for(s, [ref])).get(ref, []) if ref else []
    deezer_id = next((item.id for item in group if item.source == "dz"), spec.deezer_album_id)
    refs = tuple(item.ref for item in group) or ((ref,) if ref else ())
    if group:
        title = release_matches.combined(group).title  # the name that reads best
    # without the credits written into it, as a track's («Superlove (feat. Oh Wonder)» of a single): the catalog's
    # whole name stays the album's other name (below)
    title = titles.clean(title)[0] if title else title
    a = await find_album(s, title=title, album_artist=album_artist, deezer_album_id=deezer_id,
                         upc=spec.upc, year=spec.year or (spec.release_date.year if spec.release_date else None),
                         catalog_refs=refs, track_refs=tuple(t.ref for item in group for t in item.tracks or []))
    if a is None:
        a = Album(
            uid=album_names.catalog_uid(refs[0]) if refs else str(uuid.uuid4()),
            title=title,
            album_artist=album_artist,
            year=spec.year or (spec.release_date.year if spec.release_date else None),
            release_type=spec.release_type or ("single" if not spec.album else "album"),
            deezer_album_id=deezer_id,
            upc=spec.upc,
            genre=spec.genre,
            created_by=spec.added_by,
        )
        s.add(a)
        await s.flush()
    elif deezer_id and not a.deezer_album_id:
        a.deezer_album_id = deezer_id
    for item in group:
        await album_names.add(s, a, item.title, "catalog")
    if not group and (spec.album or spec.title) and (spec.album or spec.title) != a.title:
        # its whole name, credits and all: a catalog's where it is of one, a file's own else (which is no catalog's
        # word: an album of one's own stays one's own)
        await album_names.add(s, a, spec.album or spec.title, "catalog" if ref else "file")
    if refs:
        registered = (select(func.coalesce(CatalogRelease.edition_of_id, CatalogRelease.id))
                      .join(CatalogReleaseRef).where(CatalogReleaseRef.ref.in_(refs)))
        await s.execute(update(CatalogRelease).where(
            CatalogRelease.id.in_(registered), CatalogRelease.album_id.is_(None),
        ).values(album_id=a.id))
    return a


def tagdata_for(track: Track, album: Album | None, file: TrackFile, *, cover: bytes | None = None,
                artists: list[str] | None = None, track_total: int | None = None) -> tagger.TagData:
    return tagger.TagData(
        title=track.title,
        artist=track.artist,
        artists=artists or [],
        album=album.title if album else None,
        album_artist=album.album_artist if album else None,
        track_no=track.track_no if album else None,
        track_total=track_total if album else None,
        disc_no=track.disc_no if album else None,
        date=str(track.year) if track.year else None,
        genre=track.genre or (album.genre if album else None),
        isrc=track.isrc,
        explicit=track.explicit,
        release_type=album.release_type if album else None,
        track_uid=file.uid,
        album_uid=album.uid if album else None,
        source=file.source,
        source_url=file.source_url,
        source_date=file.source_upload_date,
        acquired=file.acquired_at,
        deezer_track_id=dz_id(track.ref),
        deezer_album_id=album.deezer_album_id if album else None,
        producer=track.producer,
        cover=cover,
    )


def _write_cover_file(album_dir: Path, cover: bytes) -> None:
    album_dir.mkdir(parents=True, exist_ok=True)
    tmp = album_dir / ".cover.jpg.part"
    tmp.write_bytes(cover)
    os.replace(tmp, album_dir / "cover.jpg")


def is_original(source_date: date | None, explicit: bool | None) -> bool:
    """Pre-censorship upload or explicit version: never replaced automatically (PLAN 8.6)."""
    cutoff = get_settings().cfg.matching.original_before
    return bool(explicit) or (source_date is not None and source_date < cutoff)


class TrackAlreadyFiled(ValueError):
    """The current file changed while a manual file selection was being prepared."""


async def _read_embedded_tags(src: Path) -> tuple[str | None, bytes | None]:
    try:
        original = await asyncio.to_thread(tagger.read_tag_fields, src)
        return original.get("album"), original.get("cover")
    except (tagger.UnsupportedFormat, MutagenError, OSError, ValueError):
        log.debug("unable to read original file artwork: %s", src.name, exc_info=True)
        return None, None


async def _prepare_cover_bytes(image: bytes | None, embedded: bytes | None) -> tuple[bytes | None, bytes | None]:
    for candidate in (image, embedded):
        if candidate:
            try:
                return await asyncio.to_thread(tagger.prepare_cover, candidate), candidate
            except ValueError:
                image = None
    return None, image


async def _prepare_staging_assets(
    src: Path, spec: ImportSpec, *, read_embedded: bool
) -> tuple[str | None, bytes | None, bytes | None, bytes | None, loudness.LoudnessInfo | None]:
    """Run CPU/I/O-heavy cover preparation, fpcalc, and ffmpeg loudness on staging `src` before `lock_library`."""
    original_album, embedded = await _read_embedded_tags(src) if read_embedded else (None, None)
    cover, image = await _prepare_cover_bytes(spec.cover, embedded)
    file_chroma = spec.chroma
    if file_chroma is None:
        got = await acoustic.of_file(src)
        file_chroma = got[0] if got else None
    file_loudness = spec.loudness_info
    if file_loudness is None:
        try:
            file_loudness = await loudness.analyze(src, duration_s=float(spec.duration_s) if spec.duration_s else None)
        except (probe.ProbeError, TimeoutError, OSError, ValueError):
            # Loudness metadata is optional on import; broken/unreadable audio falls back to background backfill.
            log.debug("importer: loudness analysis skipped for %s", src.name, exc_info=True)
            file_loudness = None
    return original_album, image, cover, file_chroma, file_loudness


async def import_file(s: AsyncSession, src: Path, spec: ImportSpec, *, require_missing: bool = False,
                      fallback_cover: bytes | None = None) -> Track:
    """Tag `src` (a file in staging/), move it into the library and make its track and file rows (caller
    commits). `fallback_cover` is a prepared JPEG used when the track and album have no saved cover."""
    # the name is the name: a guest written into it is one of the artists, the producer has a field of their own
    spec.title, guests, producers = titles.clean(spec.title)
    if guests:
        spec.artist, spec.artists = titles.with_guests(spec.artist, spec.artists, guests)
    spec.producer = spec.producer or (", ".join(producers) or None)
    ref = spec.ref or dz_ref(spec.deezer_track_id)
    has_spec_release = bool(
        spec.album_id or (spec.album and (spec.album_confirmed or spec.catalog_album_ref or spec.deezer_album_id))
    )
    original_album, image, cover, file_chroma, file_loudness = await _prepare_staging_assets(
        src, spec, read_embedded=not has_spec_release
    )
    # Take the filesystem lock only after cover prep, fpcalc, and ffmpeg finished on fast staging storage.
    await lock_library(s)
    met = await by_ref(s, ref)
    if require_missing and spec.track_id is not None and await main_of(s, spec.track_id) is not None:
        raise TrackAlreadyFiled()
    known = await s.get(Track, spec.track_id) if spec.track_id else met
    # who the music is by — by the catalog's records of them where the catalog said, else by the names — and the
    # lines in their names: a spelling that is somebody's is filed under their name
    refs = artists.beside(spec.artists, spec.artist_refs) or artists.refs_of(known.catalog if known else None)
    theirs = artists.trusted_track_credits(
        known, (await artists.track_credits(s, [known.id])).get(known.id, []),
    ) if known else []
    if theirs and known is not None:
        by = await artists.complete_track_credits(s, known, theirs)
        spec.artist = known.artist if by == theirs else ", ".join(a.name for a in by)
    else:
        spec.artist, by = await artists.credits(s, spec.artist, refs, names=spec.artists)
        if spec.artists and len(by) > 1:
            spec.artist = ", ".join(a.name for a in by)
    spec.artists = [a.name for a in by]
    album_by = None
    has_release = bool(spec.album_id or (spec.album and (spec.album_confirmed or spec.catalog_album_ref or spec.deezer_album_id)))
    if has_release and known and known.album_id is None and (not met or met.id != known.id) and await catalog_bound(s, known):
        has_release = False
    if has_release and spec.album_artist:
        spec.album_artist, album_by = await artists.credits(s, spec.album_artist, refs)
    if known and known.album_id:
        album = await s.get(Album, known.album_id)
    elif has_release:
        album = await get_or_create_album(s, spec)
    else:
        album = None

    # a file of a song the Hub knows is one more file of that track: its tags, lyrics and places stay with it
    track = known or Track(
        album_id=album.id if album else None,
        artist=spec.artist,
        title=spec.title,
        album=album.title if album else None,
        album_artist=album.album_artist if album else None,
        track_no=spec.track_no if album else None,
        disc_no=spec.disc_no if album else None,
        year=album.year if album else spec.year,
        genre=spec.genre or (album.genre if album else None),
        duration_s=spec.duration_s,
        isrc=spec.isrc.upper() if spec.isrc else None,
        ref=ref,
        explicit=spec.explicit,
        producer=spec.producer,
        fingerprint=fingerprint(spec.artist, spec.title),
        created_by=spec.added_by,
        personal_only=spec.personal_only,
    )
    if known is not None:  # the file is filed under this album: the track follows its main file, this one
        if album:
            use_position = known.album_id is None or spec.album_id == album.id or bool(
                (spec.catalog_album_ref or spec.deezer_album_id) and met and met.id == known.id
            )
            known.album_id, known.album, known.album_artist = album.id, album.title, album.album_artist
            if use_position:
                known.track_no, known.disc_no = spec.track_no or known.track_no, spec.disc_no or known.disc_no
        else:
            known.album_id = known.album = known.album_artist = known.track_no = known.disc_no = None
        known.year = (album.year if album else spec.year) or known.year
        known.genre = spec.genre or (album.genre if album else None) or known.genre
        known.duration_s = spec.duration_s or known.duration_s
        known.explicit = spec.explicit if spec.explicit is not None else known.explicit
        known.producer = known.producer or spec.producer
        if known.title == known.ref or not known.artist:
            # met by its ref alone (a like that said nothing of the song): the file says what the song is
            known.artist, known.title = spec.artist, spec.title
            known.fingerprint = fingerprint(spec.artist, spec.title)
            known.isrc = known.isrc or (spec.isrc.upper() if spec.isrc else None)
    album_dir_rel = track_reldir(track, album)
    album_dir = library_abs(album_dir_rel)
    own = await covers_kept.track_cover(s, track.id) if track.cover_key else None
    if album is not None:
        original_album = None
        if spec.cover is None:
            cover, image = None, None
    elif has_spec_release:
        original_album, embedded = await _read_embedded_tags(src)
        if cover is None and embedded:
            cover, image = await _prepare_cover_bytes(image, embedded)
    if cover is None and album and (album_dir / "cover.jpg").is_file():
        cover = await asyncio.to_thread((album_dir / "cover.jpg").read_bytes)
    cover = cover or fallback_cover
    sources = dict(track.genre_sources or {})
    sources.pop("file", None)
    if spec.genre_source and spec.genre_source in tags.TRUSTED_GENRE_SOURCES and spec.genre:
        sources[spec.genre_source] = tags.genre_names([spec.genre])
    genres_changed = sources != (track.genre_sources or {})
    if genres_changed:
        track.genre_sources = sources
    track.genres_checked_at = None
    file = TrackFile(
        uid=str(uuid.uuid4()),
        path="",
        bitrate_kbps=spec.bitrate_kbps,
        codec=spec.codec,
        source=spec.source,
        source_url=spec.source_url,
        source_upload_date=spec.source_upload_date,
        acquired_at=utcnow(),
        locked=is_original(spec.source_upload_date, spec.explicit),
        warnings=list(spec.warnings),
        added_by=spec.added_by,
        chroma=file_chroma,
    )

    if file_loudness is not None:
        file.loudness_lufs = file_loudness.loudness_lufs
        file.sample_peak = file_loudness.sample_peak
        file.music_start_ms = file_loudness.music_start_ms
        file.music_end_ms = file_loudness.music_end_ms
        file.loudness_checked_at = utcnow()

    await asyncio.to_thread(
        tagger.write_tags, src, tagdata_for(track, album, file, cover=own or cover, artists=spec.artists,
                                            track_total=spec.track_total)
    )

    ext = src.suffix.lstrip(".").lower() or "mp3"
    name = track_filename(spec.disc_no, spec.track_no, spec.title, ext) if album else f"{sanitize_component(spec.title)}.{ext}"
    dest = album_dir / name
    if dest.exists():
        dest = next_version_path(dest) if spec.force else unique_path(album_dir, name)
    await asyncio.to_thread(move_file, src, dest)
    if album and cover and not (album_dir / "cover.jpg").is_file():
        await asyncio.to_thread(_write_cover_file, album_dir, cover)
        album.cover_path = await asyncio.to_thread(canonical_relpath, album_dir_rel / "cover.jpg")
    elif album and not album.cover_path and (album_dir / "cover.jpg").is_file():
        album.cover_path = await asyncio.to_thread(canonical_relpath, album_dir_rel / "cover.jpg")  # the folder has its picture: so has the album

    file.path = await asyncio.to_thread(canonical_relpath, PurePosixPath(album_dir_rel, dest.name))
    try:
        file.size_bytes = dest.stat().st_size
    except OSError:
        file.size_bytes = None
    s.add(track)
    await s.flush()
    if known is None:
        audit.record_birth(
            s, "track", track.id,
            actor_user_id=spec.added_by,
            actor_label=None if spec.added_by else "Импорт / сканирование",
            meta={"artist": track.artist, "title": track.title, "source": spec.source, "why": spec.why},
            ref_type="download_item" if spec.download_item_id else None,
            ref_id=spec.download_item_id,
        )
    if album is None and cover and own is None:
        await covers_kept.keep_track_cover(s, track, image or cover, cover, {"source": spec.source or "file"}, spec.added_by)
    await bind_refs(s, track, [ref])
    catalog_album = spec.catalog_album_ref or dz_ref(spec.deezer_album_id) or (track.catalog or {}).get("album_ref")
    if catalog_album:
        group = (await release_matches.groups_for(s, [catalog_album])).get(catalog_album)
        if group:
            versions = release_matches.track_versions(group, ref or track.ref)
            await bind_refs(s, track, [other.ref for other in versions])
            for other in versions:
                await track_names.add_title(s, track, other.title, "catalog")
    await artists.credit_track(s, track, by if track.artist == spec.artist or theirs else None)
    if album and album_by and album.album_artist == spec.album_artist:
        await artists.credit_album(s, album, album_by)
    file.track_id = track.id

    # the main file of its track from now on (the one before stays beside it), written in the track's journal
    await files.added(s, file, why=spec.why, user_id=spec.added_by, download_item_id=spec.download_item_id,
                      original_album=original_album)
    if track.genre or genres_changed:
        await tags.sync(s, [track.id])
    log.info("imported %s", file.path, extra={"user_id": spec.added_by})
    return track


def staging_dir_for(kind: str, key: str | int) -> Path:
    d = get_settings().staging_dir / kind / str(key)
    d.mkdir(parents=True, exist_ok=True)
    return d


def copy_limited(src, dest: Path, limit: int) -> int:
    size = 0
    with dest.open("wb") as output:
        while chunk := src.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise ValueError("too large")
            output.write(chunk)
    return size


def cleanup_dir(d: Path) -> None:
    shutil.rmtree(d, ignore_errors=True)


async def replace_main(s: AsyncSession, track_id: int, path: Path, spec: Any, *, why: str, user_id: int | None,
                       expected_file_uid: str | None = None) -> LibraryEvent | None:
    """`path` (in the staging folder) comes in the place of the track's main file, which goes to the trash folder
    (the track's other files stay). Returns the main file's «trashed» event (None: the track had no file): what
    takes the replacement back (`restore`). If the new file does not come in, the old one is put back where it
    was, and the caller's rollback brings its row back. `expected_file_uid`: the main file the caller saw — another
    one there is `TrackAlreadyFiled`."""
    await lock_library(s)
    main = await main_of(s, track_id)
    if expected_file_uid is not None and (main is None or main.uid != expected_file_uid):
        raise importer.TrackAlreadyFiled()
    gone = await trash(s, main, why=why, user_id=user_id, promote=False) if main is not None else None
    spec.why = why
    try:
        await importer.import_file(s, path, spec)
    except Exception:
        if gone is not None and (src := kept(gone)) is not None:
            # the library is still this transaction's (`trash` took it); the session may be broken: the disk alone
            raw_home = gone.file_data.get("path")
            if isinstance(raw_home, str) and raw_home:
                home = library_abs(raw_home)
                if not await asyncio.to_thread(home.exists):
                    await asyncio.to_thread(home.parent.mkdir, parents=True, exist_ok=True)
                    await asyncio.to_thread(move_file, src, home)
        raise
    if gone is not None:
        # the new file is the main one in the old one's place: the ♥ moves from the old file's song to it
        came = (await s.execute(
            select(LibraryEvent)
            .where(
                LibraryEvent.entity_type == "track",
                LibraryEvent.entity_id == track_id,
                LibraryEvent.kind == "file.added",
            )
            .order_by(LibraryEvent.id.desc())
            .limit(1)
        )).scalar_one()
        old_song = gone.file_data.get("nd_song_id")
        came.star_from = came.star_from or (str(old_song) if old_song else None)
        await s.flush()
    return gone
