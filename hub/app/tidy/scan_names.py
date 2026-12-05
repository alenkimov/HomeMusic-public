"""Names to put right: a note in a title (by rule), and a Russian name written in Latin letters (by a catalog, else
by the AI)."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import artists as artists_
from app.matching.normalize import has_cyrillic
from app.models.artists import AlbumArtist, Artist, ArtistName, ArtistRef, TrackArtist
from app.models.catalog import CatalogCache, CatalogRelease, CatalogReleaseRef
from app.models.library import Track, TrackCatalogRef
from app.models.lyrics import Lyrics
from app.models.tidy import TidyProposal
from app.tidy import ai, kind_names, kinds, rules
from app.tidy.scan_subjects import (
    album_show,
    albums_of,
    music_counts,
    named_freely,
    track_show,
    tracks_word,
    with_open_proposal,
)

log = logging.getLogger(__name__)


async def find_titles(s: AsyncSession, track_id: int | None = None) -> int:
    """The notes of videos and sites in names, the artist and the number written into them (by rule). A name a
    listener wrote by hand is theirs: it is not offered to be put right."""
    busy = await with_open_proposal(s, "names", {track_id} if track_id is not None else None)
    tracks = await named_freely(s, track_id)
    albums = await albums_of(s, tracks if track_id is not None else None)
    n = 0
    for t in tracks:
        if ("track", t.id) in busy or not (c := rules.clean_title(t.title, t.artist, t.track_no)):
            continue
        n += await kinds.offer(s, kind="title", subject_type="track", subject_id=t.id, was={"name": t.title},
                               to={"name": c.title}, show=track_show(t, albums), by="rule", sure=True, why=c.why)
    for a in albums.values() if track_id is None else ():
        if ("album", a.id) in busy or not (c := rules.clean_title(a.title, a.album_artist)):
            continue
        n += await kinds.offer(s, kind="title", subject_type="album", subject_id=a.id, was={"name": a.title},
                               to={"name": c.title}, show=album_show(a), by="rule", sure=True, why=c.why)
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

    ids = list(artist_ids)
    out: dict[int, list[str]] = defaultdict(list)
    if not ids:
        return out
    for artist_id, name in (await s.execute(select(ArtistRef.artist_id, ArtistRef.page_json["artist"]["name"].astext)
                                            .where(ArtistRef.artist_id.in_(ids), ArtistRef.page_json.is_not(None)))).all():
        if name and name.strip():
            out[artist_id].append(name.strip())
    return out


async def _catalog_titles(s: AsyncSession, tracks: dict[int, Track]) -> dict[int, list[str]]:
    """How the catalogs write the recordings these tracks are (`TrackCatalogRef`): their records kept from a
    lookup, and the track in the record of its album — no request made. Yandex and Deezer write a Russian name in
    Cyrillic where Spotify, asked from abroad, gives it in Latin letters."""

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
    busy = await with_open_proposal(s, "names", {track_id} if track_id is not None else None)
    tracks = {t.id: t for t in await named_freely(s, track_id)
              if rules.needs_cyrillic(t.title) and ("track", t.id) not in busy}
    if not tracks:
        return 0
    albums = await albums_of(s, tracks.values())
    n = 0
    for tid, said in (await _catalog_titles(s, tracks)).items():
        t = tracks[tid]
        if name := _told_by_catalog(said, t.title):
            n += await kinds.offer(s, kind="cyrillic", subject_type="track", subject_id=tid, was={"name": t.title},
                                   to={"name": name}, show=track_show(t, albums), by="rule", sure=True,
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
                                   to={"name": name}, show=track_show(t, albums), by="ai", sure=True,
                                   why=str(item.get("why") or "Русское название латиницей"))
    return n


async def _holder(s: AsyncSession, artist_id: int, name: str) -> Artist | None:
    """Another artist of music of their own who has this name: «Егор Крид» of 9 tracks, the Cyrillic of «Egor
    Kreed» of 2 — one person under two names, not a name to give."""
    holder = await s.scalar(select(Artist).join(ArtistName, ArtistName.artist_id == Artist.id).where(
        ArtistName.key == artists_.key(name), Artist.id != artist_id, Artist.merged_into_id.is_(None)))
    return holder if holder is not None and await kind_names.artist_has_music(s, holder.id) else None


async def _offer_artist_name(s: AsyncSession, a: Artist, name: str, music: dict[int, int], *, by: str, sure: bool,
                             why: str) -> int:
    """An artist's name in Cyrillic — or, where another artist of music of their own has it already, the question
    whether the two are one (`artist`: the one in Latin letters joins the one in Cyrillic)."""
    if (holder := await _holder(s, a.id, name)) is not None:
        return await kinds.offer(
            s, kind="artist", subject_type="artist", subject_id=a.id, was={"apart": True}, to={"into": holder.id},
            show={"what": "Исполнитель", "line": tracks_word(music.get(a.id, 0)), "artist_id": a.id,
                  "into_name": holder.name, "into_line": tracks_word(music.get(holder.id, 0)), "name": a.name},
            by=by, sure=False, why=f"«{a.name}» — это «{name}» латиницей, а «{holder.name}» в библиотеке уже есть")
    return await kinds.offer(s, kind="cyrillic", subject_type="artist", subject_id=a.id, was={"name": a.name},
                             to={"name": name}, show={"what": "Исполнитель", "line": tracks_word(music.get(a.id, 0)),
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


async def find_cyrillic(s: AsyncSession, budget: ai.Budget | None, track_id: int | None = None) -> int:
    """Russian names written in Latin letters: the artists first — whose music is Russian then tells which albums
    and tracks to ask about."""
    if track_id is not None:
        return await _cyrillic_tracks(s, budget, set(), track_id)
    busy = await with_open_proposal(s, "names")
    music = await music_counts(s)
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
    albums = await albums_of(s)
    owner = dict((await s.execute(select(AlbumArtist.album_id, AlbumArtist.artist_id).where(AlbumArtist.position == 0))).all())
    cands = {a.id: a for a in albums.values() if rules.needs_cyrillic(a.title) and ("album", a.id) not in busy}
    for album_id, said in (await _catalog_album_titles(s, cands)).items():
        if name := _told_by_catalog(said, cands[album_id].title):
            n += await kinds.offer(s, kind="cyrillic", subject_type="album", subject_id=album_id,
                                   was={"name": cands[album_id].title}, to={"name": name}, show=album_show(cands[album_id]),
                                   by="rule", sure=True, why=f"Так пишет каталог: «{name}»")
            del cands[album_id]
    cands = {i: a for i, a in cands.items() if owner.get(i) in russian or has_cyrillic(a.album_artist)}
    questions = [{"id": a.id, "type": "album", "name": a.title, "artist": a.album_artist} for a in cands.values()]
    for item in await ai.ask(s, budget, "cyrillic", questions) if budget is not None else []:
        a = cands[item["id"]]
        if item.get("sure") and (name := _cyrillic_answer(item, a.title)):  # the AI unsure: not asked
            n += await kinds.offer(s, kind="cyrillic", subject_type="album", subject_id=a.id, was={"name": a.title},
                                   to={"name": name}, show=album_show(a), by="ai", sure=True,
                                   why=str(item.get("why") or "Русское название латиницей"))
    return n
