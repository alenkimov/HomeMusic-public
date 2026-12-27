"""Versions and doubles: a track that is another version of a song, two files of one recording, and the version
a name's tail says."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from itertools import combinations
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.identity.recordings import SAME_AUDIO, compare
from app.library import acoustic, recording_checks, version_tail
from app.library import files as library_files
from app.library.layout import lock_library
from app.library.versions import manually_separated
from app.models.artists import TrackArtist
from app.models.library import Album, SongTrack, Track, TrackApart, TrackFile
from app.models.tidy import TidyProposal
from app.tidy import ai, ai_queue, kind_lyrics, kind_versions, kinds, rules, scan_cross_versions, twins
from app.tidy.scan_subjects import (
    albums_of,
    first_artist,
    named_freely,
    track_show,
    with_open_proposal,
)


async def _songs(s: AsyncSession, ids: set[int] | None = None) -> dict[int, int]:
    query = select(SongTrack.track_id, SongTrack.song_id)
    if ids is not None:
        query = query.where(SongTrack.track_id.in_(ids))
    return dict((await s.execute(query)).all())


def _same_song(songs: dict[int, int], a: int, b: int) -> bool:
    return a in songs and songs.get(a) == songs.get(b)


def _version_show(t: Track, of: Track, label: str, albums: dict[int, Album]) -> dict[str, Any]:
    return track_show(t, albums, title=t.title, of_title=of.title, of_artist=of.artist, label=label)


def _label_key(label: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", label.casefold()))


_SEQUEL_TAIL_RE = re.compile(
    r"^(?:№\s*\d+|no\.?\s*\d+|part\s*(?:\d+|[ivx]+)|pt\.?\s*(?:\d+|[ivx]+)|vol(?:ume)?\.?\s*\d+"
    r"|chapter\s*\d+|act\s*\d+|часть\s*\d+|\d+)$",
    re.I,
)
_INVALID_AI_LABEL_RE = re.compile(r"^<?unknown>?$", re.I)
_DOUBTFUL_AI_VERSION_WHY_RE = re.compile(
    r"продолжение|отдельн(?:ая|ой|ый)\s+(?:песн|трек)|не\s+другая\s+(?:запись|версия)"
    r"|тот\s+же\s+трек\s+из\s+саундтрек|тип\s+версии\s+неясен|версия\s+неочевидна",
    re.I,
)


async def find_versions(
    s: AsyncSession,
    budget: ai.Budget | None,
    track_id: int | None = None,
    *,
    lyric_pairs: list[tuple[int, int, float]] | None = None,
    defer_ai: bool = False,
) -> int:
    """Tracks of one artist whose names are one song's: what the name says is the version (by rule); a name that
    is the other's with words a rule does not know (the AI, where it may ask)."""

    if track_id is None:
        first = await first_artist(s)
    else:
        primary = select(TrackArtist.artist_id).where(TrackArtist.track_id == track_id, TrackArtist.position == 0)
        first = dict((await s.execute(select(TrackArtist.track_id, TrackArtist.artist_id).where(
            TrackArtist.artist_id.in_(primary), TrackArtist.position == 0,
        ))).all())
    if not first:
        return await scan_cross_versions.find(s, budget, track_id=track_id, lyric_pairs=lyric_pairs, defer_ai=defer_ai)
    scope = set(first) if track_id is not None else None
    busy = await with_open_proposal(s, "versions", scope)
    pending = await kind_lyrics.lyrics_waiting(s, scope, comparison_only=True)
    song = await _songs(s, set(first) if track_id is not None else None)
    different = {
        frozenset((track, other)) for track, other in (await s.execute(select(
            TidyProposal.subject_id, TidyProposal.to_json["of"].as_integer(),
        ).where(TidyProposal.kind == "version", TidyProposal.state == "rejected",
                TidyProposal.undo_json["different_song"].as_boolean().is_(True)))).all()
    }
    different.update(await manually_separated(s, scope))
    different.update(frozenset(pair) for pair in await _apart(s, track_id))
    first_list = list(first)
    with_file: set[int] = set()
    # Lightweight scan tuples: tid -> (title, artist, song_key)
    meta: dict[int, tuple[str, str, str]] = {}
    full_tracks: dict[int, Track] = {}
    if track_id is None:
        with_file = set(await s.scalars(select(TrackFile.track_id).where(TrackFile.main)))
        last_id = 0
        while True:
            chunk = (await s.execute(
                select(Track.id, Track.title, Track.artist, Track.song_key)
                .where(Track.id > last_id).order_by(Track.id).limit(3000)
            )).all()
            if not chunk:
                break
            last_id = int(chunk[-1][0])
            for tid, title, artist, sk in chunk:
                if tid in first:
                    meta[int(tid)] = (title, artist, sk or "")
            await asyncio.sleep(0)
    else:
        for start in range(0, len(first_list), 500):
            chunk = first_list[start : start + 500]
            with_file.update(await s.scalars(select(TrackFile.track_id).where(TrackFile.main, TrackFile.track_id.in_(chunk))))
            for t in await s.scalars(select(Track).where(Track.id.in_(chunk))):
                full_tracks[t.id] = t
                meta[t.id] = (t.title, t.artist, t.song_key or "")

    def answered(a: int, b: int) -> bool:
        return _same_song(song, a, b) or frozenset((a, b)) in different

    def original_id(cands: list[int]) -> int:  # the one to join the others to: a song's already, with a file
        return min(cands, key=lambda tid: (tid not in song, tid not in with_file, tid))

    by_song: dict[tuple[int, str], list[int]] = defaultdict(list)
    ver_of_tid: dict[int, rules.Version | None] = {}
    key_of_tid: dict[int, str] = {}
    for idx, (tid, (title, _artist, sk)) in enumerate(meta.items()):
        if idx and idx % 500 == 0:
            await asyncio.sleep(0)
        if tid in pending:
            continue
        key = sk or rules.song_key(title)
        key_of_tid[tid] = key
        if key:
            by_song[(first[tid], key)].append(tid)

    # Identify colliding same-artist groups and pre-load full Track ORM objects ONLY for those groups.
    active_groups: list[list[int]] = []
    need_full: set[int] = set()
    for g_idx, group in enumerate(by_song.values()):
        if g_idx and g_idx % 500 == 0:
            await asyncio.sleep(0)
        if len(group) < 2:
            continue
        if track_id is not None and all(tid != track_id for tid in group):
            continue
        active_groups.append(group)
        need_full.update(group)

    missing_full = list(need_full - set(full_tracks))
    for start in range(0, len(missing_full), 500):
        for t in await s.scalars(select(Track).where(Track.id.in_(missing_full[start : start + 500]))):
            full_tracks[t.id] = t
    albums = await albums_of(s, full_tracks.values()) if full_tracks else {}

    def _ver(tid: int) -> rules.Version | None:
        if tid not in ver_of_tid:
            ver_of_tid[tid] = rules.version_of(meta[tid][0])
        return ver_of_tid[tid]

    n = 0
    for g_idx, group in enumerate(active_groups):
        if g_idx and g_idx % 200 == 0:
            await asyncio.sleep(0)
        plain = [tid for tid in group if _ver(tid) is None]
        if plain:
            of = full_tracks[original_id(plain)]
        else:
            of = scan_cross_versions.choose_anchor([full_tracks[tid] for tid in group if tid in full_tracks], song, with_file)
        of_v = _ver(of.id)
        for tid in group:
            if tid == of.id or tid not in full_tracks:
                continue
            v = _ver(tid)
            if v is None or answered(of.id, tid) or ("track", tid) in busy:
                continue
            t = full_tracks[tid]
            same_label = of_v is not None and _label_key(of_v.label) == _label_key(v.label)
            why = (
                f"Обе записи с меткой «{v.label}» — возможно, дубль или перезалив"
                if same_label
                else f"В названии: «{v.label}»"
            )
            n += await kinds.offer(s, kind="version", subject_type="track", subject_id=t.id, was={"together": False},
                                   to={"of": of.id, "label": v.label}, show=_version_show(t, of, v.label, albums),
                                   by="rule", sure=not same_label, why=why)
    if budget is not None:
        # O(N log N) sorted prefix scan: «Trampoline slowed», «Song sped up version» — or «Song Part 2»
        by_artist: dict[int, list[tuple[str, int]]] = defaultdict(list)
        for idx, (tid, key) in enumerate(key_of_tid.items()):
            if idx and idx % 1000 == 0:
                await asyncio.sleep(0)
            if key:
                by_artist[first[tid]].append((key, tid))
        pair_ids: list[tuple[int, int]] = []
        for a_idx, items in enumerate(by_artist.values()):
            if a_idx and a_idx % 200 == 0:
                await asyncio.sleep(0)
            if len(items) < 2:
                continue
            items.sort(key=lambda x: x[0])
            m = len(items)
            for i in range(m):
                key, base_id = items[i]
                prefix = key + " "
                plen = len(key)
                if track_id is not None and base_id != track_id:
                    # Only care if `track_id` appears as a prefixed `other_key` after `i`
                    pass
                j = i + 1
                while j < m:
                    other_key, tid = items[j]
                    if other_key == key:
                        j += 1
                        continue
                    if not other_key.startswith(prefix):
                        break
                    tail_words = other_key[plen:].strip()
                    if (
                        tid != base_id
                        and (track_id is None or base_id == track_id or tid == track_id)
                        and len(other_key) - plen <= 30
                        and not _SEQUEL_TAIL_RE.match(tail_words)
                        and not recording_checks.benign_title_match(meta[base_id][0], meta[tid][0])
                        and ("track", tid) not in busy
                        and not answered(base_id, tid)
                        and _ver(base_id) is None
                        and _ver(tid) is None
                    ):
                        pair_ids.append((base_id, tid))
                    j += 1
        if pair_ids:
            need_ai = {tid for a, b in pair_ids for tid in (a, b) if tid not in full_tracks}
            if need_ai:
                ai_list = list(need_ai)
                for start in range(0, len(ai_list), 500):
                    for t in await s.scalars(select(Track).where(Track.id.in_(ai_list[start : start + 500]))):
                        full_tracks[t.id] = t
                albums.update(await albums_of(s, [full_tracks[i] for i in need_ai if i in full_tracks]))
            pairs = [(full_tracks[b], full_tracks[t]) for b, t in pair_ids if b in full_tracks and t in full_tracks]
            questions = [{"id": i, "artist": t.artist, "title": base.title, "other": t.title} for i, (base, t) in enumerate(pairs)]
            if defer_ai and questions:
                await ai_queue.enqueue(s, "version", [
                    ("track", t.id, q, {"of": base.id})
                    for (base, t), q in zip(pairs, questions, strict=True)
                ])
            else:
                for item in await ai.ask(s, budget, "version", questions):
                    base, t = pairs[item["id"]]
                    label = " ".join(str(item.get("label") or "").split())[:64]
                    why_str = str(item.get("why") or f"Версия: {label}")
                    if not label or _INVALID_AI_LABEL_RE.match(label) or _DOUBTFUL_AI_VERSION_WHY_RE.search(why_str):
                        continue
                    n += await kinds.offer(s, kind="version", subject_type="track", subject_id=t.id, was={"together": False},
                                           to={"of": base.id, "label": label}, show=_version_show(t, base, label, albums),
                                           by="ai", sure=bool(item.get("sure")), why=why_str)
    n += await scan_cross_versions.find(s, budget, track_id=track_id, lyric_pairs=lyric_pairs, defer_ai=defer_ai)
    return n


async def _apart(s: AsyncSession, track_id: int | None = None) -> set[tuple[int, int]]:
    """The pairs of tracks said to be two recordings («Разные»): not offered to be joined."""

    query = select(TrackApart.low_id, TrackApart.high_id)
    if track_id is not None:
        query = query.where((TrackApart.low_id == track_id) | (TrackApart.high_id == track_id))
    return {tuple(r) for r in await s.execute(query)}


async def find_doubles(s: AsyncSession, track_id: int | None = None, *, related_ids: set[int] | None = None) -> int:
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
    safe_master_ids = await recording_checks.safe_isrc_master_dup_ids(s, tracks, files)
    albums = await albums_of(s, tracks.values())
    songs = await _songs(s, ids)
    busy = await kind_lyrics.lyrics_waiting(s, ids if track_id is not None else None, comparison_only=True)

    found = 0
    order = sorted(pairs, key=lambda pair: (sound.get(pair, 0), pair in coded, pair), reverse=True)
    for o_idx, (a, b) in enumerate(order):
        if o_idx and o_idx % 200 == 0:
            await asyncio.sleep(0)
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
        allow_master = (
            a in safe_master_ids
            and b in safe_master_ids
            and {tracks[a].explicit, tracks[b].explicit} != {True, False}
        )
        kind = recording_checks.review_pair(
            evidence,
            related=_same_song(songs, a, b),
            left_title=facts[a].title,
            right_title=facts[b].title,
            allow_isrc_master_dup=allow_master,
        )
        if kind is None:
            continue
        sure = kind == "double"
        keep, gone = sorted((a, b), key=lambda i: twins.better(files[i], tracks[i]), reverse=True)
        t, k = tracks[gone], tracks[keep]
        misfiled_version = "version" in evidence.conflicts and likeness is not None and likeness >= SAME_AUDIO
        show = track_show(t, albums, title=facts[gone].title, file=_file_word(files[gone]),
                           keep_title=facts[keep].title, keep_file=_file_word(files[keep]),
                           album=albums[t.album_id].title if t.album_id in albums else None,
                           keep_album=albums[k.album_id].title if k.album_id in albums else None,
                           likeness=round(evidence.sound * 100) if evidence.sound is not None else None,
                           **({"needs_preview_check": True} if misfiled_version else {}))
        why = "Один код записи (ISRC)" if evidence.same_code else "Звучат одинаково"
        if "isrc" in evidence.conflicts:
            why = "Звук совпадает, но ISRC разные. Нужно проверить, каким записям принадлежат файлы"
        elif misfiled_version:
            why = "Названия указывают на разные версии, но файлы звучат одинаково. Проверьте записи"
        elif likeness is not None and likeness < SAME_AUDIO and not evidence.same_code:
            why = f"Сходство файлов — {round(likeness * 100)} %"
        elif not sure:
            why += ", но нужно сверить названия, версию или принадлежность файла"
        if await kinds.offer(s, kind=kind, subject_type="track", subject_id=gone,
                             was=kind_versions.compared_files(files, gone, keep), to={"keep": keep}, show=show,
                             by="rule", sure=sure, why=why):
            found += 1
        busy.update((a, b))
    return found


def _file_word(f: TrackFile) -> str:
    codec = (f.codec or "").upper()
    return " · ".join(x for x in (codec, f"{f.bitrate_kbps} kbps" if f.bitrate_kbps else "") if x)


async def find_version_tails(
    s: AsyncSession,
    budget: ai.Budget | None,
    track_id: int | None = None,
    *,
    defer_ai: bool = False,
) -> int:
    """A name that ends in a tail with no word of a version in it («Valak Mountain (Night)», «Sweet Dreams (Are Made
    Of This)», «(из фильма …)»): the AI says whether it is the version of the recording — shown grey after the name
    then, as a tail with such a word is by rule (`version_tail`). A tail that is the name's or a note is left."""

    if budget is None:
        return 0
    scope = {track_id} if track_id is not None else None
    busy = await with_open_proposal(s, "versions", scope)
    pending = await kind_lyrics.lyrics_waiting(s, scope, comparison_only=True)
    tracks = {t.id: (t, said) for t in await named_freely(s, track_id)
              if t.version is None and t.id not in pending and ("track", t.id) not in busy
              and (said := version_tail.asked(t.title))}
    items_list = list(tracks.items())
    questions = [{"id": i, "title": t.title, "artist": t.artist, "tail": said} for i, (t, said) in items_list]
    if defer_ai and questions:
        await ai_queue.enqueue(s, "vtail", [
            ("track", tid, q, {"tail": said}) for (tid, (_, said)), q in zip(items_list, questions, strict=True)
        ])
        return 0
    albums = await albums_of(s, (t for t, _ in tracks.values()))
    n = 0
    for item in await ai.ask(s, budget, "vtail", questions):
        # a tail the AI is not sure is a version stays a part of the name, shown as it is written: no question — it
        # said of nearly every such one «не версия» or «неясно», and a person had 200 of them to turn down
        if item.get("version") is not True or not item.get("sure"):
            continue
        t, said = tracks[item["id"]]
        n += await kinds.offer(s, kind="vtail", subject_type="track", subject_id=t.id, was={"version": None},
                               to={"version": said}, show=track_show(t, albums), by="ai", sure=True,
                               why=str(item.get("why") or "Версия записи"))
    return n
