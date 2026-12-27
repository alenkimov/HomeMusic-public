"""Names to put right: a note in a title (by rule), and a Russian name written in Latin letters (by a catalog, else
by the AI)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import artists as artists_
from app.matching.normalize import has_cyrillic
from app.models.artists import AlbumArtist, Artist, ArtistName, ArtistRef, TrackArtist
from app.models.catalog import ArtistCatalogRelease, CatalogCache, CatalogRelease, CatalogReleaseRef
from app.models.library import Album, Track, TrackCatalogRef
from app.models.lyrics import Lyrics
from app.models.tidy import TidyProposal
from app.tidy import ai, ai_queue, kind_names, kinds, rules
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
    n = 0
    if track_id is not None:
        tracks = await named_freely(s, track_id)
        albums = await albums_of(s, tracks)
        for t in tracks:
            if ("track", t.id) in busy or not (c := rules.clean_title(t.title, t.artist, t.track_no)):
                continue
            n += await kinds.offer(s, kind="title", subject_type="track", subject_id=t.id, was={"name": t.title},
                                   to={"name": c.title}, show=track_show(t, albums), by="rule", sure=True, why=c.why)
        return n

    ours = set((await s.execute(select(TidyProposal.subject_id, TidyProposal.to_json["name"].astext).where(
        TidyProposal.subject_type == "track", TidyProposal.state == "accepted", TidyProposal.kind.in_(("title", "cyrillic")),
    ))).all())
    matched_tracks: list[tuple[int, rules.Cleaned]] = []
    last_id = 0
    while True:
        chunk = (await s.execute(
            select(Track.id, Track.title, Track.artist, Track.track_no, Track.renamed_at)
            .where(Track.id > last_id).order_by(Track.id).limit(3000)
        )).all()
        if not chunk:
            break
        last_id = int(chunk[-1][0])
        for idx, (tid, title, artist, track_no, renamed_at) in enumerate(chunk):
            if idx and idx % 500 == 0:
                await asyncio.sleep(0)
            if renamed_at is not None and (tid, title) not in ours:
                continue
            if ("track", tid) in busy:
                continue
            if c := rules.clean_title(title, artist, track_no):
                matched_tracks.append((int(tid), c))
        await asyncio.sleep(0)

    if matched_tracks:
        hit_ids = [tid for tid, _ in matched_tracks]
        track_map = {t.id: t for t in await s.scalars(select(Track).where(Track.id.in_(hit_ids)))}
        hit_albums = await albums_of(s, track_map.values())
        for tid, c in matched_tracks:
            if (t := track_map.get(tid)) is None:
                continue
            n += await kinds.offer(s, kind="title", subject_type="track", subject_id=t.id, was={"name": t.title},
                                   to={"name": c.title}, show=track_show(t, hit_albums), by="rule", sure=True, why=c.why)

    albums = await albums_of(s)
    for idx, a in enumerate(albums.values()):
        if idx and idx % 500 == 0:
            await asyncio.sleep(0)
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


_CONTRADICTORY_CYR_WHY_RE = re.compile(
    r"не\s+нужн|не\s+требует|не\s+является\s+русск|не\s+перевод|оставить\s+латиниц"
    r"|официальн\w*\s+латиниц|немецк\w*\s+групп|английск\w*\s+слов",
    re.I,
)


def _cyrillic_answer(item: dict[str, Any], was: str) -> str | None:
    """The AI's Cyrillic for a name, if it is that name written so: the two read alike in Latin letters
    (`SAME_READING`). The AI has answered a track with its artist's name, sure of it — a rule holds it to the task."""
    why = str(item.get("why") or "")
    if why and _CONTRADICTORY_CYR_WHY_RE.search(why):
        return None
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


# Russian transliteration morphology fallback for uncataloged tracks without Cyrillic titles/lyrics/ISRCs
# (catches e.g. "Mikhail Krug / Vladimirskiy central", "Egor Kreed / Grustnaya pesnya" while rejecting foreign names).
_RU_TRANSLIT_RE = re.compile(
    r"(?:(?:skiy|skaya|skoye|skoe|nyaya|vskiy|ovich|evich|ovna|evna|tsya)\b|\bshch"
    r"|\b(?:mikhail|sergey|sergei|dmitry|dmitri|aleksey|alexey|egor|yegor|maksim|nikolay|andrey|viktor|pavel|vladimir"
    r"|pesnya|grustnaya|lyubov|serdtse|gorod|zhizn|vremya|noch|solntse|zvezda|zemlya|doroga|privet|prosti|krug|kino)\b)",
    re.I,
)


def _has_translit_signal(name: str, sample_titles: list[str]) -> bool:
    hay = " ".join([name, *sample_titles])
    return bool(_RU_TRANSLIT_RE.search(hay))


async def _catalog_names(s: AsyncSession, artist_ids: Iterable[int]) -> dict[int, list[tuple[str, str]]]:
    """How the catalogs tied to each artist write their name: `artist_id -> [(source, name)]`."""
    ids = list(artist_ids)
    out: dict[int, list[tuple[str, str]]] = defaultdict(list)
    if not ids:
        return out
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        folded_target: dict[int, str] = {
            int(aid): artists_.fold(aname)
            for aid, aname in (await s.execute(select(Artist.id, Artist.name).where(Artist.id.in_(chunk)))).all()
        }
        seen_entries: dict[int, set[tuple[str, str]]] = defaultdict(set)
        for artist_id, ref, name in (await s.execute(
            select(ArtistRef.artist_id, ArtistRef.ref, ArtistRef.page_json["artist"]["name"].astext)
            .where(ArtistRef.artist_id.in_(chunk), ArtistRef.page_json.is_not(None))
        )).all():
            if name and name.strip():
                entry = (ref.partition(":")[0], name.strip())
                if entry not in seen_entries[artist_id]:
                    seen_entries[artist_id].add(entry)
                    out[artist_id].append(entry)
        # Fallback when `ArtistRef.page_json` is NULL: read solo `CatalogReleaseRef` and catalog `Track.catalog` spellings
        # (never `Track.artist`, which may come from local tags or earlier edits).
        missing_page = [aid for aid in chunk if not seen_entries[aid]]
        if not missing_page:
            continue
        for artist_id, ref, snap in (await s.execute(
            select(ArtistRef.artist_id, ArtistRef.ref, CatalogReleaseRef.album_json)
            .join(ArtistCatalogRelease, ArtistCatalogRelease.profile_ref == ArtistRef.ref)
            .join(CatalogReleaseRef, CatalogReleaseRef.ref == ArtistCatalogRelease.release_ref)
            .where(
                ArtistRef.artist_id.in_(missing_page),
                CatalogReleaseRef.album_json.is_not(None),
            )
        )).all():
            if not isinstance(snap, dict):
                continue
            arts = snap.get("artists")
            if isinstance(arts, list) and len(arts) > 1:
                continue
            aid = int(artist_id)
            cand = str(snap.get("artist") or "").strip()
            if cand and artists_.fold(cand) == folded_target.get(aid):
                entry = (str(ref).partition(":")[0], cand)
                if entry not in seen_entries[aid]:
                    seen_entries[aid].add(entry)
                    out[aid].append(entry)
        still_missing = [aid for aid in missing_page if not seen_entries[aid]]
        if not still_missing:
            continue
        for artist_id, tref, cat_json in (await s.execute(
            select(TrackArtist.artist_id, Track.ref, Track.catalog)
            .join(Track, Track.id == TrackArtist.track_id)
            .where(
                TrackArtist.artist_id.in_(still_missing),
                TrackArtist.position == 0,
                Track.ref.is_not(None),
                Track.catalog.is_not(None),
            )
        )).all():
            if not isinstance(cat_json, dict):
                continue
            aid = int(artist_id)
            src = str(tref or "").partition(":")[0]
            if src not in ("ym", "dz", "sp", "am"):
                continue
            if cat_json.get("source") and cat_json.get("source") != src:
                continue
            cat_arts = cat_json.get("artists")
            if isinstance(cat_arts, list) and len(cat_arts) > 1:
                continue
            cand = str(cat_json.get("artist") or "").strip()
            if cand and artists_.fold(cand) == folded_target.get(aid):
                entry = (src, cand)
                if entry not in seen_entries[aid]:
                    seen_entries[aid].add(entry)
                    out[aid].append(entry)
    return out


def _official_latin(said: list[tuple[str, str]], artist_name: str) -> bool:
    """True when Yandex Music (a Russian catalog) explicitly spells this artist in Latin, or >=2 catalogs do with 0 Cyrillic."""
    if not said:
        return False
    fold_target = artists_.fold(artist_name)
    ym_names = [n for src, n in said if src == "ym"]
    if ym_names and all(not has_cyrillic(n) and artists_.fold(n) == fold_target for n in ym_names):
        return True
    cyr_sources = {src for src, n in said if has_cyrillic(n)}
    lat_sources = {src for src, n in said if not has_cyrillic(n) and artists_.fold(n) == fold_target}
    return not cyr_sources and len(lat_sources) >= 2


async def _catalog_titles(s: AsyncSession, track_ids: Iterable[int], album_ids: set[int]) -> dict[int, list[str]]:
    """How the catalogs write the recordings these tracks are (`TrackCatalogRef`): their records kept from a
    lookup, and the track in the record of its album — no request made. Yandex and Deezer write a Russian name in
    Cyrillic where Spotify, asked from abroad, gives it in Latin letters."""
    tids = list(track_ids)
    out: dict[int, list[str]] = defaultdict(list)
    if not tids:
        return out
    of_ref: dict[str, int] = {}
    for start in range(0, len(tids), 1000):
        for tid, ref in (await s.execute(
            select(TrackCatalogRef.track_id, TrackCatalogRef.ref).where(TrackCatalogRef.track_id.in_(tids[start : start + 1000]))
        )).all():
            of_ref[ref] = int(tid)
    if not of_ref:
        return out
    keys = {f"{source}:track:{ident}": ref for ref in of_ref if (source := ref.partition(":")[0]) and (ident := ref.partition(":")[2])}
    key_list = list(keys)
    for start in range(0, len(key_list), 1000):
        for key, title in (await s.execute(
            select(CatalogCache.key, CatalogCache.payload_json["v"]["title"].astext)
            .where(CatalogCache.key.in_(key_list[start : start + 1000]), CatalogCache.payload_json.is_not(None))
        )).all():
            if title and has_cyrillic(title):
                out[of_ref[keys[key]]].append(str(title))
        await asyncio.sleep(0)
    if album_ids:
        alb_list = list(album_ids)
        for start in range(0, len(alb_list), 500):
            snaps = (await s.execute(
                select(CatalogReleaseRef.album_json)
                .join(CatalogRelease, CatalogRelease.id == CatalogReleaseRef.release_id)
                .where(
                    CatalogRelease.album_id.in_(alb_list[start : start + 500]),
                    CatalogReleaseRef.album_json.is_not(None),
                    CatalogReleaseRef.album_json["tracks"].astext.op("~")("[А-Яа-яЁё]"),
                )
            )).all()
            for idx, (snapshot,) in enumerate(snaps):
                if idx and idx % 50 == 0:
                    await asyncio.sleep(0)
                if not snapshot:
                    continue
                for item in snapshot.get("tracks") or []:
                    if (tid := of_ref.get(item.get("ref"))) is not None and (t_str := item.get("title")) and has_cyrillic(str(t_str)):
                        out[tid].append(str(t_str))
            await asyncio.sleep(0)
    return out


async def _catalog_album_titles(s: AsyncSession, album_ids: Iterable[int]) -> dict[int, list[str]]:
    """How the catalogs write these albums: the records of the releases they are."""

    out: dict[int, list[str]] = defaultdict(list)
    ids = list(album_ids)
    for start in range(0, len(ids), 1000):
        chunk = ids[start : start + 1000]
        for album_id, title in (await s.execute(
            select(CatalogRelease.album_id, CatalogReleaseRef.album_json["title"].astext)
            .join(CatalogReleaseRef, CatalogReleaseRef.release_id == CatalogRelease.id)
            .where(
                CatalogRelease.album_id.in_(chunk),
                CatalogReleaseRef.album_json.is_not(None),
                CatalogReleaseRef.album_json["title"].astext.op("~")("[А-Яа-яЁё]"),
            )
        )).all():
            if title:
                out[album_id].append(title)
        await asyncio.sleep(0)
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


async def _cyrillic_tracks(
    s: AsyncSession,
    budget: ai.Budget | None,
    russian: set[int],
    track_id: int | None = None,
    *,
    defer_ai: bool = False,
) -> int:
    """A track's name in Latin letters: in Cyrillic where a catalog writes the recording so (by rule, sure); else
    the AI, for the tracks of Russian music — it need not know the song: Russian words in Latin letters are read as
    such, English ones left as they are («Pomnish» is «Помнишь», «Sport» stays)."""
    busy = await with_open_proposal(s, "names", {track_id} if track_id is not None else None)
    # Lightweight tuple map: tid -> (title, artist, album_id)
    cand_meta: dict[int, tuple[str, str, int | None]] = {}
    if track_id is not None:
        for t in await named_freely(s, track_id):
            if rules.needs_cyrillic(t.title) and ("track", t.id) not in busy:
                cand_meta[t.id] = (t.title, t.artist, t.album_id)
    else:
        ours = set((await s.execute(select(TidyProposal.subject_id, TidyProposal.to_json["name"].astext).where(
            TidyProposal.subject_type == "track", TidyProposal.state == "accepted", TidyProposal.kind.in_(("title", "cyrillic")),
        ))).all())
        last_id = 0
        while True:
            chunk = (await s.execute(
                select(Track.id, Track.title, Track.artist, Track.album_id, Track.renamed_at)
                .where(
                    Track.id > last_id,
                    Track.title.op("~")("[A-Za-z]{2}"),
                    Track.title.op("!~")("[А-Яа-яЁё]"),
                )
                .order_by(Track.id)
                .limit(3000)
            )).all()
            if not chunk:
                break
            last_id = int(chunk[-1][0])
            for tid, title, artist, album_id, renamed_at in chunk:
                if renamed_at is not None and (tid, title) not in ours:
                    continue
                if ("track", tid) not in busy and rules.needs_cyrillic(title):
                    cand_meta[int(tid)] = (title, artist, album_id)
            await asyncio.sleep(0)
    if not cand_meta:
        return 0
    cand_album_ids = {aid for _, _, aid in cand_meta.values() if aid is not None}
    n = 0
    rule_hits: list[tuple[int, str]] = []
    for tid, said in (await _catalog_titles(s, cand_meta, cand_album_ids)).items():
        title = cand_meta[tid][0]
        if name := _told_by_catalog(said, title):
            rule_hits.append((tid, name))
            del cand_meta[tid]
    if rule_hits:
        hit_ids = [tid for tid, _ in rule_hits]
        hit_tracks = {t.id: t for t in await s.scalars(select(Track).where(Track.id.in_(hit_ids)))}
        hit_albums = await albums_of(s, hit_tracks.values())
        for tid, name in rule_hits:
            if (t := hit_tracks.get(tid)) is None:
                continue
            n += await kinds.offer(s, kind="cyrillic", subject_type="track", subject_id=tid, was={"name": t.title},
                                   to={"name": name}, show=track_show(t, hit_albums), by="rule", sure=True,
                                   why=f"Так пишет каталог: «{name}»")
    if budget is None or not cand_meta:
        return n
    cand_id_list = list(cand_meta)
    artists: dict[int, int] = {}
    lyrics_ru: set[int] = set()
    for start in range(0, len(cand_id_list), 1000):
        chunk = cand_id_list[start : start + 1000]
        artists.update((await s.execute(select(TrackArtist.track_id, Artist.id).join(Artist)
                                        .where(TrackArtist.track_id.in_(chunk), TrackArtist.position == 0))).all())
        lyrics_ru.update(await s.scalars(select(Lyrics.track_id).where(Lyrics.track_id.in_(chunk),
                                                                       Lyrics.search_text.op("~")("[а-яё]{3}"))))
        await asyncio.sleep(0)
    primary = set(artists.values())
    if primary:
        russian = russian | set(await s.scalars(select(Artist.id).where(Artist.id.in_(primary),
                                                                        Artist.name.op("~")("[а-яёА-ЯЁ]"))))
        russian.update(await s.scalars(select(TidyProposal.subject_id).where(
            TidyProposal.kind == "cyrillic", TidyProposal.subject_type == "artist", TidyProposal.subject_id.in_(primary))))
    asked_ids = [
        tid for tid, (_title, artist, _aid) in cand_meta.items()
        if artists.get(tid) in russian or tid in lyrics_ru or has_cyrillic(artist)
    ]
    if not asked_ids:
        return n
    sung = await _lyric_lines(s, asked_ids)
    questions = [
        {"id": tid, "type": "track", "name": cand_meta[tid][0], "artist": cand_meta[tid][1],
         **({"lyrics": sung[tid]} if sung.get(tid) else {})}
        for tid in asked_ids
    ]
    if defer_ai and questions:
        await ai_queue.enqueue(s, "cyrillic", [
            ("track", tid, q, {"was": cand_meta[tid][0]}) for tid, q in zip(asked_ids, questions, strict=True)
        ])
        return n
    answers = await ai.ask(s, budget, "cyrillic", questions)
    ai_hits = [
        (int(item["id"]), name, str(item.get("why") or "Русское название латиницей"))
        for item in answers
        if item.get("sure") and int(item["id"]) in cand_meta and (name := _cyrillic_answer(item, cand_meta[int(item["id"])][0]))
    ]
    if ai_hits:
        ai_tracks = {t.id: t for t in await s.scalars(select(Track).where(Track.id.in_([tid for tid, _, _ in ai_hits])))}
        ai_albums = await albums_of(s, ai_tracks.values())
        for tid, name, why in ai_hits:
            if (t := ai_tracks.get(tid)) is None:
                continue
            n += await kinds.offer(s, kind="cyrillic", subject_type="track", subject_id=t.id, was={"name": t.title},
                                   to={"name": name}, show=track_show(t, ai_albums), by="ai", sure=True, why=why)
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


async def find_cyrillic(
    s: AsyncSession,
    budget: ai.Budget | None,
    track_id: int | None = None,
    *,
    defer_ai: bool = False,
) -> int:
    """Russian names written in Latin letters: the artists first — whose music is Russian then tells which albums
    and tracks to ask about."""
    if track_id is not None:
        return await _cyrillic_tracks(s, budget, set(), track_id, defer_ai=defer_ai)
    busy = await with_open_proposal(s, "names")
    music = await music_counts(s)
    who = {a.id: a for a in (await s.execute(select(Artist).where(Artist.merged_into_id.is_(None), Artist.id.in_(list(music))))).scalars()}
    sample: dict[int, list[str]] = defaultdict(list)
    artist_has_ru_track: set[int] = set()
    artist_has_ru_isrc: set[int] = set()
    artist_has_foreign_isrc: set[int] = set()
    for idx, (artist_id, title, isrc) in enumerate((await s.execute(
        select(TrackArtist.artist_id, Track.title, Track.isrc)
        .join(Track, Track.id == TrackArtist.track_id)
        .order_by(Track.id)
    )).all()):
        if idx and idx % 1000 == 0:
            await asyncio.sleep(0)
        if len(sample[artist_id]) < 3:
            sample[artist_id].append(title)
        if has_cyrillic(title):
            artist_has_ru_track.add(artist_id)
        if isrc and len(isrc) >= 2:
            cc = isrc[:2].upper()
            if cc in ("RU", "UA", "BY", "KZ"):
                artist_has_ru_isrc.add(artist_id)
            else:
                artist_has_foreign_isrc.add(artist_id)
    artist_has_ru_lyrics = set(await s.scalars(
        select(TrackArtist.artist_id)
        .join(Lyrics, Lyrics.track_id == TrackArtist.track_id)
        .where(Lyrics.search_text.op("~")("[а-яё]{3}"))
        .distinct()
    ))
    n = 0
    russian = {i for i, a in who.items() if has_cyrillic(a.name)}
    cyr_folded = {artists_.fold(who[i].name) for i in russian}
    n += await _names_held(s, music)
    latin = [a for a in who.values() if rules.needs_cyrillic(a.name) and ("artist", a.id) not in busy]
    said = await _catalog_names(s, (a.id for a in latin))
    questions = []
    for idx, a in enumerate(latin):
        if idx and idx % 200 == 0:
            await asyncio.sleep(0)
        entries = said.get(a.id, [])
        if _official_latin(entries, a.name):
            # Official Latin stylization on Yandex Music (e.g. FEDUK, NILETTO, SQWOZ BAB): never propose Cyrillic.
            if a.id in artist_has_ru_track or a.id in artist_has_ru_lyrics or a.id in artist_has_ru_isrc:
                russian.add(a.id)
            continue
        names_list = [nm for _, nm in entries]
        if cyr := next((x for x in names_list if has_cyrillic(x) and _cyrillic_answer({"name": x}, a.name)), None):
            russian.add(a.id)
            n += await _offer_artist_name(s, a, cyr, music, by="rule", sure=True, why=f"Так пишет каталог: «{cyr}»")
            continue
        # Gate LLM calls with Russian signals so ~8 000 clearly foreign Latin artists never burn tokens.
        has_ru_signal = (
            a.id in artist_has_ru_track
            or a.id in artist_has_ru_lyrics
            or a.id in artist_has_ru_isrc
            or any(src == "ym" for src, _ in entries)
            or artists_.fold(a.name) in cyr_folded
            or (
                a.id not in artist_has_foreign_isrc
                and not entries
                and _has_translit_signal(a.name, sample.get(a.id, []))
            )
        )
        if has_ru_signal:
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
    cands: dict[int, Album] = {}
    for idx, a in enumerate(albums.values()):
        if idx and idx % 1000 == 0:
            await asyncio.sleep(0)
        if rules.needs_cyrillic(a.title) and ("album", a.id) not in busy:
            cands[a.id] = a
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
