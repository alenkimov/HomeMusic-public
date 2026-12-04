"""The look-through of «Наведение порядка»: what the rules find, then what the AI is asked, written down as
proposals (app/tidy/kinds.py `offer`). A job of the queue (`tidy_scan`): every night after the backup, and when
somebody asks («Проверить сейчас»). Each step is a transaction of its own — an AI call takes seconds, and what was
found before it is kept whatever comes after.

A subject that has an open proposal of its section is not asked about again until that one is decided: two
proposals about one name would undo each other.
"""

from __future__ import annotations

import difflib
import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.identity.recordings import SAME_AUDIO, compare
from app.jobs.queue import handler
from app.library import artists as artists_
from app.library import files as library_files
from app.library.artwork import album_cover_url
from app.matching.normalize import has_cyrillic
from app.models import (
    Album,
    AlbumArtist,
    AppSetting,
    Artist,
    ArtistApart,
    ArtistLink,
    ArtistName,
    Job,
    Lyrics,
    SongTrack,
    TidyProposal,
    Track,
    TrackArtist,
    TrackFile,
    utcnow,
)
from app.tidy import ai, kinds, lyric_sources, rules, twins
from app.words import count

log = logging.getLogger(__name__)

STATUS_KEY = "tidy"
JOB = "tidy_scan"
PRIORITY = -5  # the Hub's own work: never in the way of a listener's


# ---------------------------------------------------------------- what the page shows of a subject


def _track_cover(t: Track, albums: dict[int, Album]) -> str | None:
    from app.library.edits import cover_url

    album = albums.get(t.album_id or 0)
    cat = t.catalog or {}
    return cover_url(t) or (album_cover_url(album) if album else None) or cat.get("cover_small_url") or cat.get("cover_url")


def _track_show(t: Track, albums: dict[int, Album], **more: Any) -> dict[str, Any]:
    return {"what": "Трек", "line": t.artist, "cover": _track_cover(t, albums), "album_id": t.album_id, **more}


def _album_show(a: Album, **more: Any) -> dict[str, Any]:
    return {"what": "Альбом", "line": a.album_artist, "cover": album_cover_url(a), "album_id": a.id, **more}


def _tracks_word(n: int) -> str:
    return count(n, "трек", "трека", "треков")


# ---------------------------------------------------------------- the library, as the steps read it


async def _busy(s: AsyncSession, section: str, track_ids: set[int] | None = None) -> set[tuple[str, int]]:
    query = select(TidyProposal.subject_type, TidyProposal.subject_id).where(
        TidyProposal.section == section, TidyProposal.state == "open",
    )
    if track_ids is not None:
        query = query.where(TidyProposal.subject_type == "track", TidyProposal.subject_id.in_(track_ids))
    rows = (await s.execute(query)).all()
    return {(t, i) for t, i in rows}


async def _albums(s: AsyncSession, tracks: Iterable[Track] | None = None) -> dict[int, Album]:
    query = select(Album)
    if tracks is not None:
        query = query.where(Album.id.in_({t.album_id for t in tracks if t.album_id is not None}))
    return {a.id: a for a in await s.scalars(query)}


async def _music_counts(s: AsyncSession) -> dict[int, int]:
    """Artist -> how many tracks they are credited on (the artists with music only)."""
    counts = dict((await s.execute(select(TrackArtist.artist_id, func.count(TrackArtist.track_id))
                                   .group_by(TrackArtist.artist_id))).all())
    for artist_id in (await s.execute(select(AlbumArtist.artist_id).distinct())).scalars():
        counts.setdefault(artist_id, 0)
    return counts


async def _named_freely(s: AsyncSession, track_id: int | None = None) -> list[Track]:
    """The tracks whose names may be put right: not the ones a listener named by hand. A name «Наведение порядка»
    gave is not theirs — the next look-through may put it right further (a note gone, then the Cyrillic)."""
    edits = select(TidyProposal.subject_id, TidyProposal.to_json["name"].astext).where(
        TidyProposal.subject_type == "track", TidyProposal.state == "accepted", TidyProposal.kind.in_(("title", "cyrillic")))
    query = select(Track)
    if track_id is not None:
        edits = edits.where(TidyProposal.subject_id == track_id)
        query = query.where(Track.id == track_id)
    ours = set((await s.execute(edits)).all())
    return [t for t in await s.scalars(query)
            if t.renamed_at is None or (t.id, t.title) in ours]


async def _first_artist(s: AsyncSession) -> dict[int, int]:
    """Track -> whose it is (the first of its artists)."""
    return dict((await s.execute(select(TrackArtist.track_id, TrackArtist.artist_id).where(TrackArtist.position == 0))).all())


# ---------------------------------------------------------------- names


async def _titles(s: AsyncSession, track_id: int | None = None) -> int:
    """The notes of videos and sites in names, the artist and the number written into them (by rule). A name a
    listener wrote by hand is theirs: it is not offered to be put right."""
    busy = await _busy(s, "names", {track_id} if track_id is not None else None)
    tracks = await _named_freely(s, track_id)
    albums = await _albums(s, tracks if track_id is not None else None)
    n = 0
    for t in tracks:
        if ("track", t.id) in busy or not (c := rules.clean_title(t.title, t.artist, t.track_no)):
            continue
        n += await kinds.offer(s, kind="title", subject_type="track", subject_id=t.id, was={"name": t.title},
                               to={"name": c.title}, show=_track_show(t, albums), by="rule", sure=True, why=c.why)
    for a in albums.values() if track_id is None else ():
        if ("album", a.id) in busy or not (c := rules.clean_title(a.title, a.album_artist)):
            continue
        n += await kinds.offer(s, kind="title", subject_type="album", subject_id=a.id, was={"name": a.title},
                               to={"name": c.title}, show=_album_show(a), by="rule", sure=True, why=c.why)
    return n


# How alike the AI's Cyrillic and the Latin it was asked of read in Latin letters, at the least (rapidfuzz ratio).
# Measured: transliterations read 73–100 alike («Splean» / «Сплин» the least of them, most 100), what is not one — the
# artist's name put in a track's place, a translation («Love» / «Любовь») — 60 at the most.
SAME_READING = 70


# what a name in Cyrillic of the AI must not have: a Latin letter left, a letter of the Cyrillic of other languages
# than Russian, Ukrainian and Belarusian
_NOT_RUSSIAN = re.compile(r"[A-Za-z]|[Ѐ-ӿ](?<![А-Яа-яЁёІіЇїЄєҐґЎў])")


def _cyrillic_answer(item: dict[str, Any], was: str) -> str | None:
    """The AI's Cyrillic for a name, if it is that name written so: the two read alike in Latin letters
    (`SAME_READING`). The AI has answered a track with its artist's name, sure of it — a rule holds it to the task."""
    from rapidfuzz import fuzz

    name = " ".join(str(item.get("name") or "").split())
    if not name or not has_cyrillic(name) or name == was:
        return None
    if _NOT_RUSSIAN.search(name):  # «Раuf & Faik», «рэппер sonah», «теиқол»: half done, or not Russian letters
        log.info("tidy: the AI's «%s» for «%s» is not in Russian letters: left out", name, was)
        return None
    if fuzz.ratio(artists_.fold(name), artists_.fold(was)) < SAME_READING:
        log.info("tidy: the AI's «%s» for «%s» is not that name written in Cyrillic: left out", name, was)
        return None
    return name


async def _catalog_names(s: AsyncSession, artist_ids: Iterable[int]) -> dict[int, list[str]]:
    """How the catalogs tied to each artist write their name (the profiles' pages kept, `ArtistRef.page_json`)."""
    from app.models import ArtistRef

    ids = list(artist_ids)
    out: dict[int, list[str]] = defaultdict(list)
    if not ids:
        return out
    for artist_id, name in (await s.execute(select(ArtistRef.artist_id, ArtistRef.page_json["artist"]["name"].astext)
                                            .where(ArtistRef.artist_id.in_(ids), ArtistRef.page_json.is_not(None)))).all():
        if name and name.strip():
            out[artist_id].append(name.strip())
    return out


async def _apart_in_a_catalog(s: AsyncSession, pairs: Iterable[tuple[int, int]]) -> set[tuple[int, int]]:
    """The pairs of artists a catalog has as two profiles: each has a profile of it, none the other's. Catalogs do
    split one artist at times — a sign for a person to weigh, not a proof."""
    from app.catalog import profiles
    from app.models import ArtistRef

    pairs = list(pairs)
    ids = {i for p in pairs for i in p}
    if not ids:
        return set()
    rows = (await s.execute(select(ArtistRef.artist_id, ArtistRef.ref).where(ArtistRef.artist_id.in_(ids)))).all()
    empty = await profiles.known_empty(s, (ref for _, ref in rows))  # an empty page is nobody's: no profile of theirs
    refs: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for artist_id, ref in rows:
        if ref not in empty:
            refs[artist_id][ref.partition(":")[0]].add(ref)
    return {(a, b) for a, b in pairs
            if any(refs[a][src] and refs[b][src] and not (refs[a][src] & refs[b][src]) for src in refs[a])}


async def _catalog_titles(s: AsyncSession, tracks: dict[int, Track]) -> dict[int, list[str]]:
    """How the catalogs write the recordings these tracks are (`TrackCatalogRef`): their records kept from a
    lookup, and the track in the record of its album — no request made. Yandex and Deezer write a Russian name in
    Cyrillic where Spotify, asked from abroad, gives it in Latin letters."""
    from app.models import CatalogCache, CatalogRelease, CatalogReleaseRef, TrackCatalogRef

    out: dict[int, list[str]] = defaultdict(list)
    of_ref = {ref: tid for tid, ref in (await s.execute(select(TrackCatalogRef.track_id, TrackCatalogRef.ref)
                                                       .where(TrackCatalogRef.track_id.in_(tracks)))).all()}
    if not of_ref:
        return out
    keys = {f"{source}:track:{ident}": ref for ref in of_ref if (source := ref.partition(":")[0]) and (ident := ref.partition(":")[2])}
    for key, payload in (await s.execute(select(CatalogCache.key, CatalogCache.payload_json)
                                         .where(CatalogCache.key.in_(keys)))).all():
        if title := ((payload or {}).get("v") or {}).get("title"):
            out[of_ref[keys[key]]].append(str(title))
    albums = {t.album_id for t in tracks.values() if t.album_id is not None}
    for (snapshot,) in (await s.execute(select(CatalogReleaseRef.album_json).join(
            CatalogRelease, CatalogRelease.id == CatalogReleaseRef.release_id).where(
            CatalogRelease.album_id.in_(albums), CatalogReleaseRef.album_json.is_not(None)))).all() if albums else []:
        for item in snapshot.get("tracks") or []:
            if (tid := of_ref.get(item.get("ref"))) is not None and item.get("title"):
                out[tid].append(str(item["title"]))
    return out


async def _catalog_album_titles(s: AsyncSession, album_ids: Iterable[int]) -> dict[int, list[str]]:
    """How the catalogs write these albums: the records of the releases they are."""
    from app.models import CatalogRelease, CatalogReleaseRef

    out: dict[int, list[str]] = defaultdict(list)
    ids = list(album_ids)
    if ids:
        for album_id, title in (await s.execute(select(CatalogRelease.album_id, CatalogReleaseRef.album_json["title"].astext).join(
                CatalogReleaseRef, CatalogReleaseRef.release_id == CatalogRelease.id).where(
                CatalogRelease.album_id.in_(ids), CatalogReleaseRef.album_json.is_not(None)))).all():
            if title:
                out[album_id].append(title)
    return out


def _told_by_catalog(said: list[str], was: str) -> str | None:
    """A catalog's own spelling of the name in Cyrillic, if one of them is that name so written."""
    return next((x for x in said if has_cyrillic(x) and _cyrillic_answer({"name": x}, was)), None)


async def _lyric_lines(s: AsyncSession, track_ids: Iterable[int], n: int = 3) -> dict[int, list[str]]:
    """The first lines of the tracks' texts that are in Russian letters: what the song is sung in."""
    out: dict[int, list[str]] = {}
    for tid, text in (await s.execute(select(Lyrics.track_id, Lyrics.search_text).where(
            Lyrics.track_id.in_(list(track_ids)), Lyrics.search_text.op("~")("[а-яё]{3}")))).all():
        out[tid] = [line.strip() for line in (text or "").splitlines() if has_cyrillic(line)][:n]
    return out


async def _cyrillic_tracks(s: AsyncSession, budget: ai.Budget | None, russian: set[int], track_id: int | None = None) -> int:
    """A track's name in Latin letters: in Cyrillic where a catalog writes the recording so (by rule, sure); else
    the AI, for the tracks of Russian music — it need not know the song: Russian words in Latin letters are read as
    such, English ones left as they are («Pomnish» is «Помнишь», «Sport» stays)."""
    busy = await _busy(s, "names", {track_id} if track_id is not None else None)
    tracks = {t.id: t for t in await _named_freely(s, track_id)
              if rules.needs_cyrillic(t.title) and ("track", t.id) not in busy}
    if not tracks:
        return 0
    albums = await _albums(s, tracks.values())
    n = 0
    for tid, said in (await _catalog_titles(s, tracks)).items():
        t = tracks[tid]
        if name := _told_by_catalog(said, t.title):
            n += await kinds.offer(s, kind="cyrillic", subject_type="track", subject_id=tid, was={"name": t.title},
                                   to={"name": name}, show=_track_show(t, albums), by="rule", sure=True,
                                   why=f"Так пишет каталог: «{name}»")
            del tracks[tid]
    if budget is None or not tracks:
        return n
    artists = dict((await s.execute(select(TrackArtist.track_id, Artist.id).join(Artist)
                                   .where(TrackArtist.track_id.in_(tracks), TrackArtist.position == 0))).all())
    primary = set(artists.values())
    russian = russian | set(await s.scalars(select(Artist.id).where(Artist.id.in_(primary),
                                                                     Artist.name.op("~")("[а-яёА-ЯЁ]"))))
    russian.update(await s.scalars(select(TidyProposal.subject_id).where(
        TidyProposal.kind == "cyrillic", TidyProposal.subject_type == "artist", TidyProposal.subject_id.in_(primary))))
    lyrics_ru = set(await s.scalars(select(Lyrics.track_id).where(Lyrics.track_id.in_(tracks),
                                                                  Lyrics.search_text.op("~")("[а-яё]{3}"))))
    asked = [t for t in tracks.values() if artists.get(t.id) in russian or t.id in lyrics_ru or has_cyrillic(t.artist)]
    sung = await _lyric_lines(s, (t.id for t in asked))
    questions = [{"id": t.id, "type": "track", "name": t.title, "artist": t.artist,
                  **({"lyrics": sung[t.id]} if sung.get(t.id) else {})} for t in asked]
    for item in await ai.ask(s, budget, "cyrillic", questions):
        t = tracks[item["id"]]
        if item.get("sure") and (name := _cyrillic_answer(item, t.title)):
            n += await kinds.offer(s, kind="cyrillic", subject_type="track", subject_id=t.id, was={"name": t.title},
                                   to={"name": name}, show=_track_show(t, albums), by="ai", sure=True,
                                   why=str(item.get("why") or "Русское название латиницей"))
    return n


async def _holder(s: AsyncSession, artist_id: int, name: str) -> Artist | None:
    """Another artist of music of their own who has this name: «Егор Крид» of 9 tracks, the Cyrillic of «Egor
    Kreed» of 2 — one person under two names, not a name to give."""
    holder = await s.scalar(select(Artist).join(ArtistName, ArtistName.artist_id == Artist.id).where(
        ArtistName.key == artists_.key(name), Artist.id != artist_id, Artist.merged_into_id.is_(None)))
    return holder if holder is not None and await kinds._has_music(s, holder.id) else None


async def _offer_artist_name(s: AsyncSession, a: Artist, name: str, music: dict[int, int], *, by: str, sure: bool,
                             why: str) -> int:
    """An artist's name in Cyrillic — or, where another artist of music of their own has it already, the question
    whether the two are one (`artist`: the one in Latin letters joins the one in Cyrillic)."""
    if (holder := await _holder(s, a.id, name)) is not None:
        return await kinds.offer(
            s, kind="artist", subject_type="artist", subject_id=a.id, was={"apart": True}, to={"into": holder.id},
            show={"what": "Исполнитель", "line": _tracks_word(music.get(a.id, 0)), "artist_id": a.id,
                  "into_name": holder.name, "into_line": _tracks_word(music.get(holder.id, 0)), "name": a.name},
            by=by, sure=False, why=f"«{a.name}» — это «{name}» латиницей, а «{holder.name}» в библиотеке уже есть")
    return await kinds.offer(s, kind="cyrillic", subject_type="artist", subject_id=a.id, was={"name": a.name},
                             to={"name": name}, show={"what": "Исполнитель", "line": _tracks_word(music.get(a.id, 0)),
                                                      "artist_id": a.id},
                             by=by, sure=sure, why=why)


async def _names_held(s: AsyncSession, music: dict[int, int]) -> int:
    """The open proposals of an artist's Cyrillic name another artist has had since: asked again as whether the two
    are one — a name proposal there cannot be done."""
    n = 0
    for p in list(await s.scalars(select(TidyProposal).where(
            TidyProposal.kind == "cyrillic", TidyProposal.subject_type == "artist", TidyProposal.state == "open"))):
        a = await s.get(Artist, p.subject_id)
        name = str(p.to_json.get("name") or "")
        if a is None or a.merged_into_id is not None or not name or await _holder(s, a.id, name) is None:
            continue
        await s.delete(p)
        await s.flush()
        n += await _offer_artist_name(s, a, name, music, by=p.by, sure=False, why=p.why or "")
    return n


async def _cyrillic(s: AsyncSession, budget: ai.Budget | None, track_id: int | None = None) -> int:
    """Russian names written in Latin letters: the artists first — whose music is Russian then tells which albums
    and tracks to ask about."""
    if track_id is not None:
        return await _cyrillic_tracks(s, budget, set(), track_id)
    busy = await _busy(s, "names")
    music = await _music_counts(s)
    who = {a.id: a for a in (await s.execute(select(Artist).where(Artist.merged_into_id.is_(None), Artist.id.in_(list(music))))).scalars()}
    sample: dict[int, list[str]] = defaultdict(list)
    for artist_id, title in (await s.execute(select(TrackArtist.artist_id, Track.title).join(Track, Track.id == TrackArtist.track_id)
                                             .order_by(Track.id))).all():
        if len(sample[artist_id]) < 3:
            sample[artist_id].append(title)
    n = 0
    russian = {i for i, a in who.items() if has_cyrillic(a.name)}
    # An artist's name is theirs, in every tag of their music: in Cyrillic when a catalog writes it so (by rule);
    # what the AI is sure of is asked of a person, never done by itself — «NILETTO», «MIA BOYKA» write themselves in
    # Latin letters, «Dmitry Malikov» is a transliteration, and the AI tells the two apart no better than a coin (the
    # catalogs neither: they write a Russian name in Latin letters where they are asked from abroad). What the AI is
    # not sure of is not asked at all: «неясно, как исполнитель пишет имя сам» is no question for a person
    n += await _names_held(s, music)
    latin = [a for a in who.values() if rules.needs_cyrillic(a.name) and ("artist", a.id) not in busy]
    said = await _catalog_names(s, (a.id for a in latin))
    questions = []
    for a in latin:
        if cyr := next((x for x in said.get(a.id, []) if has_cyrillic(x) and _cyrillic_answer({"name": x}, a.name)), None):
            russian.add(a.id)
            n += await _offer_artist_name(s, a, cyr, music, by="rule", sure=True, why=f"Так пишет каталог: «{cyr}»")
        else:
            questions.append({"id": a.id, "type": "artist", "name": a.name, "tracks": sample.get(a.id, [])})
    for item in await ai.ask(s, budget, "cyrillic", questions) if budget is not None else []:
        a = who[item["id"]]
        if not item.get("sure") or not (name := _cyrillic_answer(item, a.name)):
            continue
        russian.add(a.id)
        n += await _offer_artist_name(s, a, name, music, by="ai", sure=False,
                                      why=str(item.get("why") or "Русское имя латиницей"))
    # an artist the AI was asked about before keeps telling: a proposal of their name, open or decided, says so
    russian |= set((await s.execute(select(TidyProposal.subject_id).where(TidyProposal.kind == "cyrillic",
                                                                           TidyProposal.subject_type == "artist"))).scalars())
    n += await _cyrillic_tracks(s, budget, russian)
    albums = await _albums(s)
    owner = dict((await s.execute(select(AlbumArtist.album_id, AlbumArtist.artist_id).where(AlbumArtist.position == 0))).all())
    cands = {a.id: a for a in albums.values() if rules.needs_cyrillic(a.title) and ("album", a.id) not in busy}
    for album_id, said in (await _catalog_album_titles(s, cands)).items():
        if name := _told_by_catalog(said, cands[album_id].title):
            n += await kinds.offer(s, kind="cyrillic", subject_type="album", subject_id=album_id,
                                   was={"name": cands[album_id].title}, to={"name": name}, show=_album_show(cands[album_id]),
                                   by="rule", sure=True, why=f"Так пишет каталог: «{name}»")
            del cands[album_id]
    cands = {i: a for i, a in cands.items() if owner.get(i) in russian or has_cyrillic(a.album_artist)}
    questions = [{"id": a.id, "type": "album", "name": a.title, "artist": a.album_artist} for a in cands.values()]
    for item in await ai.ask(s, budget, "cyrillic", questions) if budget is not None else []:
        a = cands[item["id"]]
        if item.get("sure") and (name := _cyrillic_answer(item, a.title)):  # the AI unsure: not asked
            n += await kinds.offer(s, kind="cyrillic", subject_type="album", subject_id=a.id, was={"name": a.title},
                                   to={"name": name}, show=_album_show(a), by="ai", sure=True,
                                   why=str(item.get("why") or "Русское название латиницей"))
    return n


# ---------------------------------------------------------------- versions and doubles


async def _songs(s: AsyncSession, ids: set[int] | None = None) -> dict[int, int]:
    query = select(SongTrack.track_id, SongTrack.song_id)
    if ids is not None:
        query = query.where(SongTrack.track_id.in_(ids))
    return dict((await s.execute(query)).all())


def _same_song(songs: dict[int, int], a: int, b: int) -> bool:
    return a in songs and songs.get(a) == songs.get(b)


def _version_show(t: Track, of: Track, label: str, albums: dict[int, Album]) -> dict[str, Any]:
    return _track_show(t, albums, title=t.title, of_title=of.title, of_artist=of.artist, label=label)


async def _versions(s: AsyncSession, budget: ai.Budget | None, track_id: int | None = None) -> int:
    """Tracks of one artist whose names are one song's: what the name says is the version (by rule); a name that
    is the other's with words a rule does not know (the AI, where it may ask)."""
    from app.library.versions import manually_separated

    if track_id is None:
        first = await _first_artist(s)
    else:
        primary = select(TrackArtist.artist_id).where(TrackArtist.track_id == track_id, TrackArtist.position == 0)
        first = dict((await s.execute(select(TrackArtist.track_id, TrackArtist.artist_id).where(
            TrackArtist.artist_id.in_(primary), TrackArtist.position == 0,
        ))).all())
    if not first:
        return 0
    scope = set(first) if track_id is not None else None
    busy = await _busy(s, "versions", scope)
    pending = await kinds.lyrics_waiting(s, scope, comparison_only=True)
    song = await _songs(s, set(first))
    different = {
        frozenset((track, other)) for track, other in (await s.execute(select(
            TidyProposal.subject_id, TidyProposal.to_json["of"].as_integer(),
        ).where(TidyProposal.kind == "version", TidyProposal.state == "rejected",
                TidyProposal.undo_json["different_song"].as_boolean().is_(True)))).all()
    }
    different.update(await manually_separated(s, scope))
    with_file = set(await s.scalars(select(TrackFile.track_id).where(TrackFile.main, TrackFile.track_id.in_(first))))
    tracks = {t.id: t for t in (await s.execute(select(Track).where(Track.id.in_(list(first))))).scalars()}
    albums = await _albums(s, tracks.values())

    def answered(a: int, b: int) -> bool:
        return _same_song(song, a, b) or frozenset((a, b)) in different

    def original(cands: list[Track]) -> Track:  # the one to join the others to: a song's already, with a file
        return min(cands, key=lambda t: (t.id not in song, t.id not in with_file, t.id))

    by_song: dict[tuple[int, str], list[Track]] = defaultdict(list)
    for t in tracks.values():
        if t.id in pending:
            continue
        if key := rules.song_key(t.title):
            by_song[(first[t.id], key)].append(t)
    n = 0
    for group in by_song.values():
        if track_id is not None and all(t.id != track_id for t in group):
            continue
        plain = [t for t in group if rules.version_of(t.title) is None]
        if not plain or len(group) < 2:
            continue
        of = original(plain)
        for t in group:
            v = rules.version_of(t.title)
            if v is None or answered(of.id, t.id) or ("track", t.id) in busy:
                continue
            n += await kinds.offer(s, kind="version", subject_type="track", subject_id=t.id, was={"together": False},
                                   to={"of": of.id, "label": v.label}, show=_version_show(t, of, v.label, albums),
                                   by="rule", sure=True, why=f"В названии: «{v.label}»")
    if budget is None:
        return n
    # a name that goes on after the other's: «Trampoline slowed», «Song sped up version» — or «Song Part 2»
    by_artist: dict[int, list[tuple[str, Track]]] = defaultdict(list)
    for t in tracks.values():
        if t.id not in pending:
            by_artist[first[t.id]].append((rules.song_key(t.title), t))
    pairs: list[tuple[Track, Track]] = []
    for items in by_artist.values():
        if len(items) < 2:
            continue
        focused = [(key, t) for key, t in items if t.id == track_id]
        for key, base in items:
            if not key or rules.version_of(base.title) is not None:
                continue
            for other_key, t in items if track_id is None or base.id == track_id else focused:
                if (t.id != base.id and other_key.startswith(key + " ") and len(other_key) - len(key) <= 30
                        and rules.version_of(t.title) is None and not answered(base.id, t.id) and ("track", t.id) not in busy):
                    pairs.append((base, t))
    questions = [{"id": i, "artist": t.artist, "title": base.title, "other": t.title} for i, (base, t) in enumerate(pairs)]
    for item in await ai.ask(s, budget, "version", questions):
        base, t = pairs[item["id"]]
        label = " ".join(str(item.get("label") or "").split())[:64]
        if not label:
            continue
        n += await kinds.offer(s, kind="version", subject_type="track", subject_id=t.id, was={"together": False},
                               to={"of": base.id, "label": label}, show=_version_show(t, base, label, albums),
                               by="ai", sure=bool(item.get("sure")), why=str(item.get("why") or f"Версия: {label}"))
    return n


async def _apart(s: AsyncSession, track_id: int | None = None) -> set[tuple[int, int]]:
    """The pairs of tracks said to be two recordings («Разные»): not offered to be joined."""
    from app.models import TrackApart

    query = select(TrackApart.low_id, TrackApart.high_id)
    if track_id is not None:
        query = query.where((TrackApart.low_id == track_id) | (TrackApart.high_id == track_id))
    return {tuple(r) for r in await s.execute(query)}


async def _doubles(s: AsyncSession, track_id: int | None = None, *, related_ids: set[int] | None = None) -> int:
    from itertools import combinations

    from app.library import acoustic, recording_checks

    observed = {}
    if track_id is None:
        sound = await acoustic.main_file_pairs()
        codes = await recording_checks.recording_codes(s)
        by_code: dict[str, set[int]] = defaultdict(set)
        for ident, aliases in codes.items():
            for code in aliases:
                by_code[code].add(ident)
        coded = {pair for tracks in by_code.values() for pair in combinations(sorted(tracks), 2)}
    else:
        from app.library.importer import lock_library

        observed = await acoustic.main_pairs_for(s, track_id)
        await lock_library(s)
        peers = await recording_checks.code_peers(s, track_id)
        coded = {(min(track_id, peer), max(track_id, peer)) for peer in peers}
        codes = await recording_checks.recording_codes(s, {track_id, *peers, *(i for pair in observed for i in pair)})
        sound = {p: m.score for p, m in observed.items()}
    pairs = (coded | set(sound)) - await _apart(s, track_id)
    if not pairs:
        return 0
    ids = {i for pair in pairs for i in pair}
    if related_ids is not None:
        related_ids.update(ids)
    tracks = {t.id: t for t in await s.scalars(select(Track).where(Track.id.in_(ids)))}
    files = await library_files.mains(s, ids)
    facts = await recording_checks.library_recordings(s, tracks, codes)
    albums = await _albums(s, tracks.values())
    songs = await _songs(s, ids)
    busy = await kinds.lyrics_waiting(s, ids if track_id is not None else None, comparison_only=True)

    found = 0
    order = sorted(pairs, key=lambda pair: (sound.get(pair, 0), pair in coded, pair), reverse=True)
    for a, b in order:
        if (a not in files or b not in files or a not in facts or b not in facts
                or a in busy or b in busy):
            continue
        likeness = sound.get((a, b))
        if (match := observed.get((a, b))) and match.files != (files[a].id, files[b].id):
            likeness = None
            if (a, b) not in coded:
                continue
        if likeness is None:
            likeness = await recording_checks.file_likeness(s, files[a], files[b])
        evidence = compare(facts[a], facts[b], sound=likeness)
        kind = recording_checks.review_pair(evidence, related=_same_song(songs, a, b))
        if kind is None:
            continue
        sure = kind == "double"
        keep, gone = sorted((a, b), key=lambda i: twins.better(files[i], tracks[i]), reverse=True)
        t, k = tracks[gone], tracks[keep]
        show = _track_show(t, albums, title=facts[gone].title, file=_file_word(files[gone]),
                           keep_title=facts[keep].title, keep_file=_file_word(files[keep]),
                           album=albums[t.album_id].title if t.album_id in albums else None,
                           keep_album=albums[k.album_id].title if k.album_id in albums else None,
                           likeness=round(evidence.sound * 100) if evidence.sound is not None else None)
        why = "Один код записи (ISRC)" if evidence.same_code else "Звучат одинаково"
        if "isrc" in evidence.conflicts:
            why = "Звук совпадает, но ISRC разные. Нужно проверить, каким записям принадлежат файлы"
        elif "version" in evidence.conflicts and likeness is not None and likeness >= SAME_AUDIO:
            why = "Названия указывают на разные версии, но файлы звучат одинаково. Проверьте записи"
        elif likeness is not None and likeness < SAME_AUDIO and not evidence.same_code:
            why = f"Сходство файлов — {round(likeness * 100)} %"
        elif not sure:
            why += ", но нужно сверить названия, версию или принадлежность файла"
        if await kinds.offer(s, kind=kind, subject_type="track", subject_id=gone,
                             was=kinds.compared_files(files, gone, keep), to={"keep": keep}, show=show,
                             by="rule", sure=sure, why=why):
            found += 1
        busy.update((a, b))
    return found


def _file_word(f: TrackFile) -> str:
    codec = (f.codec or "").upper()
    return " · ".join(x for x in (codec, f"{f.bitrate_kbps} kbps" if f.bitrate_kbps else "") if x)


# ---------------------------------------------------------------- one person under two names


async def _sample(s: AsyncSession, artist_ids: set[int], n: int = 5) -> dict[int, dict[str, list[str]]]:
    """A few of each artist's tracks and albums by name: what the AI is shown to tell who they are."""
    out: dict[int, dict[str, list[str]]] = {i: {"tracks": [], "albums": []} for i in artist_ids}
    if not artist_ids:
        return out
    for artist_id, title in (await s.execute(select(TrackArtist.artist_id, Track.title).join(Track, Track.id == TrackArtist.track_id)
                                             .where(TrackArtist.artist_id.in_(artist_ids)).order_by(Track.id))).all():
        if len(out[artist_id]["tracks"]) < n:
            out[artist_id]["tracks"].append(title)
    for artist_id, title in (await s.execute(select(AlbumArtist.artist_id, Album.title).join(Album, Album.id == AlbumArtist.album_id)
                                             .where(AlbumArtist.artist_id.in_(artist_ids)).order_by(Album.id))).all():
        if len(out[artist_id]["albums"]) < n:
            out[artist_id]["albums"].append(title)
    return out


async def _twins(s: AsyncSession, budget: ai.Budget | None) -> int:
    """One person under two names, with their albums and tracks (`app/tidy/twins.py`): one case each. A case the
    rule is sure of is the rule's; one it would ask about is the AI's to judge first, from the clues and a few tracks
    and albums of each — sure, it is the AI's sure answer (done by itself where «Доверие» lets it); else a person is
    asked, the AI's word beside. A case found before the AI could be asked is judged so too while it is open. The
    plain question of joining the two (section «Исполнители»), where it was open, is the case's now."""
    from sqlalchemy import delete, or_

    from app.library import acoustic

    busy = await _busy(s, "twins")
    music = await _music_counts(s)
    cases = []
    for case in await twins.find(s, await acoustic.main_file_pairs(), music):
        into, other = case["into"], case["other"]
        if ("artist", into) in busy:
            continue
        open_case = (await s.execute(select(TidyProposal).where(
            TidyProposal.kind == "twin", TidyProposal.state == "open", TidyProposal.subject_id == other,
            TidyProposal.to_json["into"].as_integer() == into))).scalar_one_or_none()
        if ("artist", other) in busy and (open_case is None or open_case.sure or open_case.by == "ai"):
            continue  # asked already, and nothing left to judge of it
        busy |= {("artist", other), ("artist", into)}
        cases.append((case, open_case))
    if not cases:
        return 0
    who = {a.id: a for a in (await s.execute(select(Artist).where(
        Artist.id.in_({i for c, _ in cases for i in (c["into"], c["other"])})))).scalars()}

    judged: dict[int, dict] = {}
    declined: set[int] = set()
    doubtful = [k for k, (c, _) in enumerate(cases) if not c["sure"]]
    if budget is not None and doubtful:
        sample = await _sample(s, {i for k in doubtful for i in (cases[k][0]["into"], cases[k][0]["other"])})
        questions = [{"id": k, "a": who[c["other"]].name, "a_tracks": sample[c["other"]]["tracks"],
                      "a_albums": sample[c["other"]]["albums"], "b": who[c["into"]].name,
                      "b_tracks": sample[c["into"]]["tracks"], "b_albums": sample[c["into"]]["albums"],
                      "clues": [x["text"] for x in c["clues"]]}
                     for k in doubtful for c in [cases[k][0]]]
        judged = {item["id"]: item for item in await ai.ask(s, budget, "twin", questions)}
        split = await _apart_in_a_catalog(s, ((cases[k][0]["into"], cases[k][0]["other"]) for k in judged))
        for k, item in judged.items():
            if item.get("sure") and (cases[k][0]["into"], cases[k][0]["other"]) in split:
                item["sure"] = False
                item["why"] = f"{item.get('why') or 'Похоже, один человек'}. Но в каталоге это два разных профиля"
        # asked and left out: the AI thinks they are two, or cannot tell (a call that failed is not asked: it stays)
        unanswered = {q["id"] for q in await ai.unasked(s, "twin", questions)}
        declined = {k for k in doubtful if k not in judged and k not in unanswered}

    n = 0
    for k, (case, open_case) in enumerate(cases):
        into, other = case["into"], case["other"]
        said = "; ".join(c["text"] for c in case["clues"])
        by, sure, why = "rule", case["sure"], said
        if k in judged:
            by, sure = "ai", bool(judged[k].get("sure"))
            why = str(judged[k].get("why") or "Похоже, один человек")
        elif k in declined:
            why = f"{said}. ИИ не подтвердил, что это один человек"
        if open_case is not None:  # found before: judged now, the question stays the one asked
            open_case.by, open_case.sure, open_case.why = by, sure, why[:300]
            continue
        a, b = who[other], who[into]
        made = await kinds.offer(
            s, kind="twin", subject_type="artist", subject_id=other, was={"apart": True}, to={"into": into},
            show={"what": "Исполнитель", "name": a.name, "line": _tracks_word(music.get(other, 0)), "artist_id": other,
                  "into_name": b.name, "into_line": _tracks_word(music.get(into, 0)), "clues": case["clues"]},
            by=by, sure=sure, why=why)
        if made:
            await s.execute(delete(TidyProposal).where(
                TidyProposal.kind == "artist", TidyProposal.state == "open",
                or_((TidyProposal.subject_id == other) & (TidyProposal.to_json["into"].as_integer() == into),
                    (TidyProposal.subject_id == into) & (TidyProposal.to_json["into"].as_integer() == other))))
            n += 1
    await s.flush()
    return n


# ---------------------------------------------------------------- artists


# what a tag leaves at the edges of a name that is no part of it: an escape's backslash, a stray question mark
_FRAY = " \\/?*_|~^`\"'"


def _frayed(name: str) -> bool:
    """A name with something at its edges that is no part of it («lovesickle\\», «фрэнк?»)."""
    return name != name.strip(_FRAY)


ONE_NAME = "Одно имя, и ни в одном каталоге это не два разных исполнителя"
ONE_NAME_APART = "Одно имя, но в каталоге это два разных профиля — возможно, тёзки"
ONE_NAME_ASKED = "Два исполнителя с одним именем — возможно, это один"  # how it was asked before ONE_NAME was told


async def _artists(s: AsyncSession, budget: ai.Budget | None) -> int:
    """Two artists who read the same in Latin letters are one (by rule); names that look alike are asked about."""
    busy = await _busy(s, "artists") | await _busy(s, "twins")  # a case of the two is their question
    music = await _music_counts(s)
    who = {a.id: a for a in (await s.execute(select(Artist).where(Artist.merged_into_id.is_(None), Artist.id.in_(list(music))))).scalars()}
    if len(who) < 2:
        return 0
    spellings: dict[int, set[str]] = defaultdict(set)
    for artist_id, name in (await s.execute(select(ArtistName.artist_id, ArtistName.name))).all():
        if artist_id in who:
            spellings[artist_id].add(name)
    for a in who.values():
        spellings[a.id].add(a.name)
    pairs_off = {tuple(r) for r in (await s.execute(select(ArtistApart.low_id, ArtistApart.high_id))).all()}
    pairs_off |= {tuple(r) for r in (await s.execute(select(ArtistLink.low_id, ArtistLink.high_id))).all()}

    def off(a: int, b: int) -> bool:
        return (min(a, b), max(a, b)) in pairs_off

    # how many of each artist's track titles are written in Cyrillic: which spelling of one artist stays
    titles: dict[int, tuple[int, int]] = {a: (n, cyr) for a, n, cyr in (await s.execute(
        select(TrackArtist.artist_id, func.count(), func.count().filter(Track.title.op("~")("[А-Яа-яЁё]")))
        .join(Track, Track.id == TrackArtist.track_id).group_by(TrackArtist.artist_id))).all()}

    def stays(ids: Iterable[int]) -> list[int]:
        """The spellings of one artist, the one that stays first. Never one frayed at its edges (`_frayed`: a tag's
        «lovesickle\\», «фрэнк?») over a clean one. Of a name in Cyrillic and one in Latin letters,
        the one written as their songs are (most of the titles of all of them): «Земфира», not «Zemfira», though
        «Zemfira» has more tracks; «Eminem», not the «Эминем» a catalog wrote. Else the one with more music."""
        ids = list(ids)
        scripts = {has_cyrillic(who[i].name) for i in ids}
        n = sum(titles.get(i, (0, 0))[0] for i in ids)
        cyr = sum(titles.get(i, (0, 0))[1] for i in ids)
        want = (cyr * 2 >= n) if len(scripts) == 2 and n else None
        return sorted(ids, key=lambda i: (_frayed(who[i].name), want is not None and has_cyrillic(who[i].name) != want,
                                          -music.get(i, 0), not has_cyrillic(who[i].name), i))

    def into_of(a: int, b: int) -> tuple[int, int]:
        x, y = stays((a, b))
        return x, y

    async def offer(into: int, other: int, by: str, sure: bool, why: str) -> int:
        if ("artist", other) in busy or ("artist", into) in busy:
            return 0
        busy.add(("artist", other))
        o, i = who[other], who[into]
        return await kinds.offer(
            s, kind="artist", subject_type="artist", subject_id=other, was={"apart": True}, to={"into": into},
            show={"what": "Исполнитель", "line": _tracks_word(music.get(other, 0)), "artist_id": other,
                  "into_name": i.name, "into_line": _tracks_word(music.get(into, 0)), "name": o.name},
            by=by, sure=sure, why=why)

    folded: dict[str, set[int]] = defaultdict(set)
    for artist_id, names in spellings.items():
        for name in names:
            if f := artists_.fold(name):
                folded[f].add(artist_id)
    n = 0
    joined: set[tuple[int, int]] = set()
    same: list[tuple[int, int]] = []
    for ids in folded.values():
        if len(ids) < 2:
            continue
        ordered = stays(ids)
        into = ordered[0]
        for other in ordered[1:]:
            if not off(into, other):
                joined.add((min(into, other), max(into, other)))
                same.append((into, other))
    # One name, two records: the catalogs found the artist apart (pyrokinesis of Deezer and Yandex, and of Spotify)
    # — one artist, by rule. Namesakes are what a catalog itself has as two profiles (two «Mirèle» on Spotify): a
    # person decides. The questions asked so before this was told are answered so too.
    split = await _apart_in_a_catalog(s, same)
    told = {(p.subject_id, int(p.to_json.get("into", 0))): p for p in (await s.execute(select(TidyProposal).where(
        TidyProposal.kind == "artist", TidyProposal.by == "rule", TidyProposal.state == "open",
        TidyProposal.why == ONE_NAME_ASKED))).scalars()}
    for into, other in same:
        if artists_.key(who[other].name) != artists_.key(who[into].name):
            n += await offer(into, other, "rule", True, f"«{who[other].name}» и «{who[into].name}» читаются одинаково")
            continue
        apart = (into, other) in split
        sure, why = (False, ONE_NAME_APART) if apart else (True, ONE_NAME)
        if (p := told.get((other, into))) is not None:
            p.sure, p.why = sure, why
            busy.add(("artist", other))
            continue
        n += await offer(into, other, "rule", sure, why)
    if budget is None:
        return n
    # names that look alike: within the names that begin alike, those nearly the same
    keys = {i: artists_.fold(a.name) for i, a in who.items()}
    blocks: dict[str, list[int]] = defaultdict(list)
    for i, k in keys.items():
        if len(k) >= 3:
            blocks[k[:2]].append(i)
    pairs: list[tuple[int, int]] = []
    for ids in blocks.values():
        for x, a in enumerate(ids):
            for b in ids[x + 1:]:
                ka, kb = keys[a], keys[b]
                pair = (min(a, b), max(a, b))
                if ka == kb or pair in joined or off(a, b):
                    continue
                if ka.replace(" ", "") == kb.replace(" ", "") or difflib.SequenceMatcher(None, ka, kb).ratio() >= 0.86:
                    pairs.append(into_of(a, b))
    sample: dict[int, list[str]] = defaultdict(list)
    wanted = {i for p in pairs for i in p}
    if wanted:
        for artist_id, title in (await s.execute(select(TrackArtist.artist_id, Track.title).join(Track, Track.id == TrackArtist.track_id)
                                                 .where(TrackArtist.artist_id.in_(wanted)).order_by(Track.id))).all():
            if len(sample[artist_id]) < 3:
                sample[artist_id].append(title)
    questions = [{"id": k, "a": who[a].name, "a_tracks": sample.get(a, []), "b": who[b].name, "b_tracks": sample.get(b, [])}
                 for k, (a, b) in enumerate(pairs)]
    answers = await ai.ask(s, budget, "artist", questions)
    split = await _apart_in_a_catalog(s, (pairs[item["id"]] for item in answers))
    for item in answers:
        if not item.get("sure"):  # «мало данных», «разные группы»: no question for a person
            continue
        into, other = pairs[item["id"]]
        sure, why = True, str(item.get("why") or "Похоже, один исполнитель")
        if (into, other) in split:  # the AI's word against the catalog's: a person decides
            sure, why = False, f"{why}. Но в каталоге это два разных профиля"
        n += await offer(into, other, "ai", sure, why)
    return n


# ---------------------------------------------------------------- the version a name's tail says


async def _version_tails(s: AsyncSession, budget: ai.Budget | None, track_id: int | None = None) -> int:
    """A name that ends in a tail with no word of a version in it («Valak Mountain (Night)», «Sweet Dreams (Are Made
    Of This)», «(из фильма …)»): the AI says whether it is the version of the recording — shown grey after the name
    then, as a tail with such a word is by rule (`version_tail`). A tail that is the name's or a note is left."""
    from app.library import version_tail

    if budget is None:
        return 0
    scope = {track_id} if track_id is not None else None
    busy = await _busy(s, "versions", scope)
    pending = await kinds.lyrics_waiting(s, scope, comparison_only=True)
    tracks = {t.id: (t, said) for t in await _named_freely(s, track_id)
              if t.version is None and t.id not in pending and ("track", t.id) not in busy
              and (said := version_tail.asked(t.title))}
    questions = [{"id": i, "title": t.title, "artist": t.artist, "tail": said} for i, (t, said) in tracks.items()]
    albums = await _albums(s, (t for t, _ in tracks.values()))
    n = 0
    for item in await ai.ask(s, budget, "vtail", questions):
        # a tail the AI is not sure is a version stays a part of the name, shown as it is written: no question — it
        # said of nearly every such one «не версия» or «неясно», and a person had 200 of them to turn down
        if item.get("version") is not True or not item.get("sure"):
            continue
        t, said = tracks[item["id"]]
        n += await kinds.offer(s, kind="vtail", subject_type="track", subject_id=t.id, was={"version": None},
                               to={"version": said}, show=_track_show(t, albums), by="ai", sure=True,
                               why=str(item.get("why") or "Версия записи"))
    return n


# ---------------------------------------------------------------- the catalogs' empty pages


_CATALOG = {"sp": "Spotify", "dz": "Deezer", "ym": "Яндекс Музыке"}


async def _profiles(s: AsyncSession) -> int:
    """A catalog's record tied to an artist that has no music of its own (as its page last said: `catalog.profiles`)
    — an empty page («Почти счастье» on Spotify beside the real «почтисчастье»): untied, by rule. Nobody is asked
    for it: its page is put together with the artist's anyway, every few days."""
    from app.models import ArtistProfileCheck, ArtistRef

    busy = await _busy(s, "artists")
    rows = (await s.execute(
        select(ArtistRef.ref, Artist.id, Artist.name).join(Artist, Artist.id == ArtistRef.artist_id)
        .join(ArtistProfileCheck, ArtistProfileCheck.ref == ArtistRef.ref)
        .where(ArtistProfileCheck.releases == 0, Artist.merged_into_id.is_(None)))).all()
    music = await _music_counts(s)
    n = 0
    for ref, artist_id, name in rows:
        if ("artist", artist_id) in busy:
            continue
        where = _CATALOG.get(ref.partition(":")[0], "каталоге")
        n += await kinds.offer(
            s, kind="profile", subject_type="artist", subject_id=artist_id, was={"tied": ref}, to={"untie": ref},
            show={"what": "Исполнитель", "name": name, "artist_id": artist_id, "line": _tracks_word(music.get(artist_id, 0)),
                  "ref": ref},
            by="rule", sure=True, why=f"Пустая страница в {where}: ни одного своего релиза — отвязать")
    return n


# ---------------------------------------------------------------- lyrics


def _said(text: str) -> str:
    """A line as it is compared across the sources of a text: its words alone, in one case."""
    return " ".join(re.findall(r"\w+", text.casefold()))


def _found_lyric_line(line: str, other_lines: list[str], whole: str) -> bool:
    from rapidfuzz import fuzz

    return bool(line and (f" {line} " in whole or (
        len(line.split()) >= 4 and any(fuzz.ratio(line, other, score_cutoff=91) for other in other_lines)
    )))


def _lyric_lookup_key(track_id: int, state: dict[str, Any]) -> dict[str, Any]:
    return {"id": track_id, **state, "refresh_week": utcnow().date().toordinal() // 7}


async def _lyrics(s: AsyncSession, budget: ai.Budget | None, track_ids: set[int] | None = None) -> int:
    """The lines of a text that are not the song. An address, a site's own line — by rule, sure. A line that only
    looks like a call to subscribe or an advert («TikTok», «реклама», «подписка») is first laid against the other
    sources of the text of the song: found there, it is sung («И рекламные погаснут огни») and nothing is proposed
    of it; absent from a source that has the rest of the song, it may be a site's own. The AI can propose removal
    for review. A line no other source tells about is not proposed: the AI
    alone took sung lines for adverts nearly every time. A text whose
    sources are not looked at yet waits for them: the look-through of the whole library queues it to be read in the
    background (`lyric_sources`); looked at once, until it changes. One proposal of a text: all its lines."""
    from app.lyrics import parse
    from app.lyrics import service as lyrics_

    busy = await _busy(s, "lyrics", track_ids)
    waiting = await kinds.lyrics_waiting(s, track_ids)
    query = select(Lyrics).where(Lyrics.kind != "none", ~select(TrackFile.id).where(
        TrackFile.track_id == Lyrics.track_id, kinds.waiting_for_fingerprint(),
    ).exists())
    if track_ids is not None:
        query = query.where(Lyrics.track_id.in_(track_ids))
    rows = (await s.scalars(query)).all()
    found: dict[int, tuple[list[str], list[rules.Junk]]] = {}
    for row in rows:
        if row.track_id in waiting or ("track", row.track_id) in busy:
            continue
        lines = kinds.text_lines(row)
        if junk := rules.lyric_junk(lines):
            found[row.track_id] = (lines, junk)
    if not found:
        return 0
    texts = {row.track_id: row for row in rows}
    tracks = {t.id: t for t in (await s.execute(select(Track).where(Track.id.in_(list(found))))).scalars()}
    files = await library_files.mains(s, found)
    states = {i: await kinds.lyrics_state(s, t, texts[i], files.get(i)) for i, t in tracks.items()}

    # the suspect lines laid against the other sources of the song
    sung: dict[int, set[int]] = defaultdict(set)  # found in another source: part of the song
    absent: dict[int, dict[int, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    looked: set[int] = set()
    weak_of = {tid: [j.index for j in junk if not j.sure] for tid, (_, junk) in found.items()}
    questions = [_lyric_lookup_key(tid, states[tid])
                 for tid, weak in weak_of.items() if weak and tid in tracks]
    todo = await ai.unasked(s, "lyrics-sources", questions)
    if track_ids is None:  # the library's old texts: read in the background, not inside the look-through
        await lyric_sources.request(s, {q["id"] for q in todo})
        todo = []
    for q in todo:
        tid = q["id"]
        lines, _ = found[tid]
        try:
            others = await lyrics_.candidates(s, tracks[tid])
        except Exception as e:  # a source away: looked at again next time
            log.info("tidy: the lyrics sources of %s failed: %r", tid, e)
            continue
        ours = {i: _said(x) for i, x in enumerate(lines) if _said(x)}
        rest = [w for i, w in ours.items() if i not in weak_of[tid]]
        for f in others:
            if f.source == texts[tid].source:
                continue
            theirs = [_said(line) for line in parse.plain_of(f.lines, f.plain).splitlines()]
            whole = " " + " ".join(line for line in theirs if line) + " "
            if not whole.strip():
                continue
            for i in weak_of[tid]:
                if _found_lyric_line(ours.get(i, ""), theirs, whole):
                    sung[tid].add(i)
                elif f" {ours.get(i - 1, '')} {ours.get(i + 1, '')} " in whole and rest and (
                    sum(f" {w} " in whole for w in rest) * 2 >= len(rest)
                ):
                    absent[tid][i].append({"source": f.source, "variant_id": f.variant_id})
        for i in sung[tid]:
            absent[tid].pop(i, None)
        looked.add(tid)
        await ai.mark_asked(s, "lyrics-sources", [q])
    confirmed: dict[int, tuple[set[int], bool, str]] = {}
    if budget is not None:
        asked = []
        for tid in looked:
            lines, _ = found[tid]
            weak = [i for i in weak_of[tid] if i not in sung[tid]]
            if not weak:
                continue
            near = sorted({k for i in weak for k in range(max(0, i - 2), min(len(lines), i + 3))})
            asked.append({"id": tid, "lines": {str(k): lines[k] for k in near}, "suspects": weak,
                          "compared": dict(absent[tid])})
        for item in await ai.ask(s, budget, "lyrics", asked):
            tid = item["id"]
            # only a line the sources showed to be the site's own: what the AI says of one nothing tells apart from
            # the song is no proposal — on the server it wanted «Канализационный люк — моя дверь» gone
            drop = {int(i) for i in item.get("drop") or [] if isinstance(i, int) and i in absent[tid]}
            if not item.get("sure"):
                continue
            if drop:
                confirmed[tid] = (drop, False, str(item.get("why") or "Не часть песни"))
    albums = await _albums(s, tracks.values())
    n = 0
    for track_id, (lines, junk) in found.items():
        strong = {j.index for j in junk if j.sure}
        more, sure, why = confirmed.get(track_id, (set(), True, ""))
        drop = sorted(strong | more)
        if not drop or track_id not in tracks:
            continue
        by = "ai" if more else "rule"
        why = why if more else "Ссылки и строки сайта"
        n += await kinds.offer(
            s, kind="lyrics", subject_type="track", subject_id=track_id, was=states[track_id],
            to={"drop": drop}, show=_track_show(tracks[track_id], albums, title=tracks[track_id].title,
                                                lines=[lines[i] for i in drop],
                                                evidence=[{"line": i, "sources": absent[track_id][i]} for i in more]),
            by=by, sure=sure if more else True, why=why)
    return n


# a text's sources read for its censored words, once a week while it stays as it is; «-2»: every text read anew when
# a source's word in a bare mask and the AI's choice among the censored words became sure (2026.12)
UNCENSOR_LOOKUP = "uncensor-sources-2"


async def _uncensor(s: AsyncSession, budget: ai.Budget | None, track_ids: set[int] | None = None) -> int:
    """Words hidden by censorship («б***ь», «[цензура]»), put back — sure wherever something tells the word:

    1. the mask itself: one censored word alone fits it letter for letter («f*ck», «mother****er», «с*ка» —
       `profanity.only_fit`); no source, no AI, no request;
    2. another source of the text with the same line whole: sure when the word fits letter for letter where the
       mask shows letters, or is one of the censored words (a bare «****» hides «nigga» in it), or two sources say it;
    3. the AI, for what is left: of a mask several censored words fit («пиз**», «s**t») it chooses by the line —
       sure when it is sure of one of them; a word a source put in that is no censored word («Fake ****» → «True's»)
       it confirms or not. A guess outside the censored words is never sure: a person decides.

    The library's old texts that need their sources wait for them (`lyric_sources`, «Ждём данных»): a text the
    mask tells whole is put right at once. Sources are looked at once a week while the text stays as it is."""
    from app.lyrics import parse
    from app.lyrics import service as lyrics_
    from app.lyrics.providers import TITLES as SOURCES
    from app.tidy import profanity

    busy = await _busy(s, "lyrics", track_ids)
    waiting = await kinds.lyrics_waiting(s, track_ids)
    query = select(Lyrics).where(Lyrics.kind != "none", ~select(TrackFile.id).where(
        TrackFile.track_id == Lyrics.track_id, kinds.waiting_for_fingerprint(),
    ).exists())
    if track_ids is not None:
        query = query.where(Lyrics.track_id.in_(track_ids))
    found: dict[int, tuple[Lyrics, list[str], dict[int, list[str]]]] = {}
    for row in await s.scalars(query):
        if row.track_id in waiting or ("track", row.track_id) in busy:
            continue
        lines = kinds.text_lines(row)
        hidden = {i: m for i, line in enumerate(lines) if (m := rules.masks(line))}
        if hidden:
            found[row.track_id] = (row, lines, hidden)
    if not found:
        return 0
    tracks = {t.id: t for t in await s.scalars(select(Track).where(Track.id.in_(found)))}
    files = await library_files.mains(s, found)
    states = {i: await kinds.lyrics_state(s, t, found[i][0], files.get(i)) for i, t in tracks.items()}

    # a line → (its words, sure, who told them)
    fixes: dict[int, dict[int, tuple[list[str], bool, str]]] = defaultdict(dict)
    evidence: dict[int, dict[int, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    disagreements: dict[int, set[int]] = defaultdict(set)
    for tid, (_row, _lines, hidden) in found.items():
        for i, masks in hidden.items():
            words = [w for m in masks if (w := profanity.only_fit(m))]
            if len(words) == len(masks):
                fixes[tid][i] = (words, True, "mask")
                evidence[tid][i].append({"source": "mask", "variant_id": None})

    left = [tid for tid, (_, _, hidden) in found.items() if tid in tracks and set(hidden) - set(fixes[tid])]
    todo = await ai.unasked(s, UNCENSOR_LOOKUP, [_lyric_lookup_key(tid, states[tid]) for tid in left])
    if track_ids is None:  # the library's old texts: read in the background, not inside the look-through
        await lyric_sources.request(s, {q["id"] for q in todo})
        for q in todo:  # proposed of once its sources are read: whole, not a part now and the rest later
            fixes.pop(q["id"], None)
        todo = []
    told_by: dict[tuple[int, int], set[str]] = defaultdict(set)
    for q in todo:
        tid = q["id"]
        _row, lines, hidden = found[tid]
        try:
            others = await lyrics_.candidates(s, tracks[tid])
        except Exception as e:  # a source away: asked again next time
            log.info("tidy: the lyrics sources of %s failed: %r", tid, e)
            continue
        for f in others:
            theirs = parse.plain_of(f.lines, f.plain).split("\n")
            for i, masks in hidden.items():
                if (prior := fixes[tid].get(i)) and prior[2] == "mask":
                    continue
                if not ((u := rules.unmask(lines[i], theirs)) and len(u.words) == len(masks)
                        and not any(rules.is_mask(w) for w in u.words)):  # «(beep)» there too: nothing put back
                    continue
                if prior:
                    if [w.casefold() for w in prior[0]] != [w.casefold() for w in u.words]:
                        disagreements[tid].add(i)
                        continue
                    if f.source not in told_by[(tid, i)]:  # two sources say it: sure
                        fixes[tid][i] = (prior[0], True, prior[2])
                else:
                    sure = ((u.strict and all(any(c.isalpha() for c in m) for m in masks))
                            or all(profanity.known(w) for w in u.words))
                    fixes[tid][i] = (list(u.words), sure, f.source)
                told_by[(tid, i)].add(f.source)
                evidence[tid][i].append({"source": f.source, "variant_id": f.variant_id})
        await ai.mark_asked(s, UNCENSOR_LOOKUP, [q])
    if budget is not None:
        # what is left: a mask several censored words fit, or one that shows a letter (a bare «***» it would only
        # guess); and a source's word to confirm
        asked: list[tuple[int, int]] = []
        qs = []
        for q in todo:
            tid = q["id"]
            _row, lines, hidden = found[tid]
            for i, masks in hidden.items():
                prior = fixes[tid].get(i)
                if prior and (prior[1] or i in disagreements[tid]):
                    continue
                if not prior and not all(any(c.isalpha() for c in m) for m in masks):
                    continue
                item: dict[str, Any] = {"id": len(asked), "artist": tracks[tid].artist, "title": tracks[tid].title,
                                        "line": lines[i], "masks": masks, "context": lines[max(0, i - 2):i + 3]}
                if prior:
                    item["from_source"] = prior[0]
                elif any(choices := [list(profanity.fits_of(m)) for m in masks]):
                    item["candidates"] = choices
                qs.append(item)
                asked.append((tid, i))
        for item in await ai.ask(s, budget, "uncensor", qs):
            tid, i = asked[item["id"]]
            words = [str(w).strip() for w in item.get("words") or []]
            masks = found[tid][2][i]
            if len(words) != len(masks) or not all(rules.fits(m, w) for m, w in zip(masks, words, strict=True)):
                continue
            sure = bool(item.get("sure"))
            if prior := fixes[tid].get(i):  # a source's word: the AI confirms it, or it stays for a person
                if sure and [w.casefold() for w in words] == [w.casefold() for w in prior[0]]:
                    fixes[tid][i] = (prior[0], True, prior[2])
                    evidence[tid][i].append({"source": "ai", "variant_id": None})
                continue
            chosen = sure and all(w.casefold() in profanity.fits_of(m) for m, w in zip(masks, words, strict=True))
            fixes[tid][i] = (words, chosen, "ai")
            evidence[tid][i].append({"source": "ai", "variant_id": None})
    albums = await _albums(s, tracks.values())
    n = 0
    for tid, fixed in fixes.items():
        row, lines, hidden = found[tid]
        fixed = {i: f for i, f in fixed.items() if rules.put_words(lines[i], f[0]) != lines[i]}
        if not fixed:
            continue
        sources = {src for _, _, src in fixed.values()}
        named = [SOURCES.get(x, x) for x in sorted(sources - {"ai", "mask"})]
        if sources == {"ai"}:
            why = "Восстановил ИИ по маске"
        else:
            parts = ([f"без цензуры в {', '.join(named)}"] if named else []) + (
                ["по маске подходит одно слово"] if "mask" in sources else []) + (
                ["восстановил ИИ"] if "ai" in sources else [])
            why = " и ".join(parts)
            why = why[:1].upper() + why[1:]
        if disagreements[tid]:
            why = f"Варианты текста расходятся. Предложены слова из {', '.join(named)}"
        sure = not disagreements[tid] and all(line_sure for _, line_sure, _ in fixed.values())
        label = {"ai": "ИИ", "mask": "По маске"}
        pairs = [{"was": lines[i], "to": rules.put_words(lines[i], words), "source": label.get(src) or SOURCES.get(src, src)}
                 for i, (words, _, src) in sorted(fixed.items())]
        n += await kinds.offer(
            s, kind="uncensor", subject_type="track", subject_id=tid, was=states[tid],
            to={"replace": {str(i): words for i, (words, _, _) in sorted(fixed.items())}},
            show=_track_show(tracks[tid], albums, title=tracks[tid].title, pairs=pairs,
                             coverage={"fixed": len(fixed), "total": len(hidden)},
                             evidence=[{"line": i, "sources": sources, "conflict": i in disagreements[tid]}
                                       for i, sources in sorted(evidence[tid].items())]),
            by="ai" if "ai" in sources else "rule", sure=sure, why=why)
    return n


# ---------------------------------------------------------------- the look-through


async def status(s: AsyncSession) -> dict[str, Any]:
    row = await s.get(AppSetting, STATUS_KEY)
    return dict(row.value_json) if row is not None else {}


async def _save_status(s: AsyncSession, value: dict[str, Any]) -> None:
    row = await s.get(AppSetting, STATUS_KEY)
    if row is None:
        s.add(AppSetting(key=STATUS_KEY, value_json=value))
    else:
        row.value_json = value
    await s.flush()


async def running(s: AsyncSession) -> bool:
    return (await s.scalar(select(func.count(Job.id)).where(Job.kind == JOB, Job.status.in_(("queued", "running"))))) > 0


async def request(s: AsyncSession) -> bool:
    """Queue a look-through, unless one is queued or going. Returns whether one was queued."""
    from app.jobs.queue import enqueue

    if await running(s):
        return False
    await enqueue(s, JOB, {}, priority=PRIORITY, max_attempts=1)
    return True


async def run() -> dict[str, Any]:
    """Look through the library, each step in a transaction of its own; then do by itself what is sure in the
    areas trusted to (`autopilot.apply`). Returns the status written down."""
    from app.models import TidyRun
    from app.tidy import autopilot, editions, progress, recordings, spotify_isrc

    async with session_scope() as s:
        dropped = await kinds.drop_stale(s)
        row = TidyRun()
        s.add(row)
        await s.flush()
        run_id = row.id
    await progress.start(run_id)
    try:
        checked = await recordings.run(run_id=run_id)
        await progress.step("editions")
        async with session_scope() as s:
            found = checked.found + await editions.scan(s)
            await spotify_isrc.request(s)
        await progress.step("attach")
        applied_albums = await autopilot.apply(run_id, areas={autopilot.ALBUM_ATTACHMENTS})
        async with session_scope() as s:  # those left with nothing — by this look-through too — are let go
            if split := await artists_.split_composites(s):
                log.info("tidy: %s catalog pages of an artist with a guest credited anew: %s", len(split), ", ".join(split[:20]))
            if forgotten := await artists_.forget_unused(s):
                log.info("tidy: %s artists nothing is of any more, forgotten: %s", len(forgotten), ", ".join(forgotten[:20]))
    finally:
        await progress.finish()
    dropped += checked.dropped
    done = checked.done + applied_albums
    value = {"checked_at": utcnow().isoformat(), "found": found, "dropped": dropped, "ai": checked.ai_state, "done": done,
             "run_id": run_id}
    async with session_scope() as s:
        row = await s.get(TidyRun, run_id)
        row.finished_at, row.found, row.done = utcnow(), found, done
        await _save_status(s, value)
    log.info("tidy: %s proposals found, %s done by itself, %s dropped as stale, ai %s", found, done, dropped,
             checked.ai_state)
    return value


@handler(JOB)
async def handle_scan(job: Job) -> None:
    from app.events import bus

    await run()
    bus.broadcast("tidy", {"kind": "checked"})
