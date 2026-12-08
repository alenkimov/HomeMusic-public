"""Versions and doubles: a track that is another version of a song, two files of one recording, and the version
a name's tail says."""

from __future__ import annotations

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
from app.tidy import ai, kind_lyrics, kind_versions, kinds, rules, scan_cross_versions, twins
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


async def find_versions(s: AsyncSession, budget: ai.Budget | None, track_id: int | None = None) -> int:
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
        return 0
    scope = set(first) if track_id is not None else None
    busy = await with_open_proposal(s, "versions", scope)
    pending = await kind_lyrics.lyrics_waiting(s, scope, comparison_only=True)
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
    albums = await albums_of(s, tracks.values())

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
        if len(group) < 2:
            continue
        if track_id is not None and all(t.id != track_id for t in group):
            continue
        plain = [t for t in group if rules.version_of(t.title) is None]
        of = original(plain) if plain else scan_cross_versions.choose_anchor(group, song, with_file)
        of_v = rules.version_of(of.title)
        for t in group:
            if t.id == of.id:
                continue
            v = rules.version_of(t.title)
            if v is None or answered(of.id, t.id) or ("track", t.id) in busy:
                continue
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
    n += await scan_cross_versions.find(s, budget, track_id=track_id)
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
    albums = await albums_of(s, tracks.values())
    songs = await _songs(s, ids)
    busy = await kind_lyrics.lyrics_waiting(s, ids if track_id is not None else None, comparison_only=True)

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
        show = track_show(t, albums, title=facts[gone].title, file=_file_word(files[gone]),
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
                             was=kind_versions.compared_files(files, gone, keep), to={"keep": keep}, show=show,
                             by="rule", sure=sure, why=why):
            found += 1
        busy.update((a, b))
    return found


def _file_word(f: TrackFile) -> str:
    codec = (f.codec or "").upper()
    return " · ".join(x for x in (codec, f"{f.bitrate_kbps} kbps" if f.bitrate_kbps else "") if x)


async def find_version_tails(s: AsyncSession, budget: ai.Budget | None, track_id: int | None = None) -> int:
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
    questions = [{"id": i, "title": t.title, "artist": t.artist, "tail": said} for i, (t, said) in tracks.items()]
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
