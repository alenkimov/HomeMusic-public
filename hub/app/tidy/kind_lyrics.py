"""Proposals about lyrics: the lines of a text that are not the song, the words censorship hid."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library.files import mains
from app.library.versions import label_of
from app.lyrics import archive, parse
from app.lyrics.service import _retag
from app.models.accounts import User
from app.models.library import SongTrack, Track, TrackFile
from app.models.lyrics import Lyrics, LyricsVariant
from app.models.tidy import TidyProposal
from app.tidy import rules
from app.tidy.kind_common import text_hash
from app.tidy.outcome import After, Changed


async def lyrics_state(s: AsyncSession, track: Track, row: Lyrics, file: TrackFile | None) -> dict[str, Any]:
    return {"text": text_hash(row), "variant_id": row.variant_id, "recording": {
        "ref": track.ref, "isrc": track.isrc, "artist": track.artist, "title": track.title,
        "version": await label_of(s, track.id) or track.version, "explicit": track.explicit, "duration": track.duration_s,
        "file_uid": file.uid if file else None,
    }}


async def lyrics_states(
    s: AsyncSession,
    tracks: dict[int, Track],
    rows: dict[int, Lyrics],
    files: dict[int, TrackFile],
) -> dict[int, dict[str, object]]:
    """Batch version of `lyrics_state`: loads `SongTrack.label` in chunked queries instead of N+1."""
    if not tracks:
        return {}
    labels: dict[int, str | None] = {}
    id_list = list(tracks)
    for start in range(0, len(id_list), 500):
        chunk = id_list[start : start + 500]
        labels.update((await s.execute(
            select(SongTrack.track_id, SongTrack.label).where(SongTrack.track_id.in_(chunk))
        )).all())
    out: dict[int, dict[str, object]] = {}
    for tid, track in tracks.items():
        row = rows.get(tid)
        if row is None:
            continue
        f = files.get(tid)
        out[tid] = {
            "text": text_hash(row),
            "variant_id": row.variant_id,
            "recording": {
                "ref": track.ref,
                "isrc": track.isrc,
                "artist": track.artist,
                "title": track.title,
                "version": labels.get(tid) or track.version,
                "explicit": track.explicit,
                "duration": track.duration_s,
                "file_uid": f.uid if f else None,
            },
        }
    return out


def recording_peer():
    return func.coalesce(TidyProposal.to_json["of"].as_integer(), TidyProposal.to_json["keep"].as_integer())


RECORDING_KINDS = ("version", "vtail", "double", "listen")


async def lyrics_waiting(s: AsyncSession, track_ids: set[int] | None = None, *, comparison_only: bool = False) -> set[int]:
    peer = recording_peer()
    query = select(TidyProposal.subject_id, peer).where(
        TidyProposal.state == "open", TidyProposal.kind.in_(("double", "listen") if comparison_only else RECORDING_KINDS),
    )
    if track_ids is not None:
        query = query.where(or_(TidyProposal.subject_id.in_(track_ids), peer.in_(track_ids)))
    return {i for row in await s.execute(query) for i in row if i is not None}


def waiting_for_fingerprint():
    return TrackFile.main.is_(True) & TrackFile.chroma.is_(None)


async def lyrics_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    track, row = await s.get(Track, p.subject_id), await s.get(Lyrics, p.subject_id)
    if track is None or row is None or row.kind == "none" or await lyrics_waiting(s, {p.subject_id}):
        return None
    if await s.scalar(select(TrackFile.id).where(TrackFile.track_id == track.id, waiting_for_fingerprint())):
        return None
    return await lyrics_state(s, track, row, (await mains(s, {track.id})).get(track.id))


def _unmasked(line: dict[str, Any], words: list[str]) -> dict[str, Any]:
    """A timed line with its hidden words put in: the line's text, and the timed words each mask is in."""

    out = {**line, "text": rules.put_words(line.get("text", ""), words)}
    if line.get("words"):
        left = list(words)
        timed = []
        for w in line["words"]:
            n = len(rules.masks(w.get("text", "")))
            timed.append({**w, "text": rules.put_words(w.get("text", ""), left[:n])} if n else w)
            left = left[n:]
        out["words"] = timed
    return out


async def lyrics_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    """Drop the lines that are not the song (`drop`), put the words a censored line hides back (`replace`: the
    line's place -> its words in order)."""

    row = await s.get_one(Lyrics, p.subject_id, with_for_update=True, populate_existing=True)
    if await lyrics_now(s, p) != p.was_json:  # again, now that the text is locked
        raise Changed("Текст с тех пор изменили")
    base = await archive.selected(s, row)
    drop = set(p.to_json.get("drop") or [])
    replace = {int(k): v for k, v in (p.to_json.get("replace") or {}).items()}
    lines = plain = None
    if row.lines_json:
        lines = [_unmasked(ln, replace[i]) if i in replace else ln
                 for i, ln in enumerate(row.lines_json) if i not in drop]
    else:
        plain = "\n".join(rules.put_words(ln, replace[i]) if i in replace else ln
                          for i, ln in enumerate((row.plain or "").split("\n")) if i not in drop)
    kind = parse.kind_of(lines, plain)
    if kind == "none":
        raise ValueError("Правка убирает весь текст")
    derived = await archive.keep(
        s, row.track_id, archive.HUB_SOURCE, kind, lines, plain, parent_id=base.id,
        details={"proposal_id": p.id, "kind": p.kind, "by": p.by, "patch": p.to_json,
                 "coverage": p.show_json.get("coverage"), "evidence": p.show_json.get("evidence", [])},
    )
    undo = {"variant_id": base.id, "after_variant_id": derived.id, "pinned": row.pinned, "offset_ms": row.offset_ms}
    archive.activate(row, derived)
    row.pinned = True  # put right by hand: the lyrics' search leaves it as it is
    await s.flush()
    await _retag(s, row.track_id)
    return undo


async def lyrics_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    row = await s.get(Lyrics, p.subject_id, with_for_update=True, populate_existing=True)
    undo = p.undo_json or {}
    if row is None or text_hash(row) != undo.get("after"):
        raise Changed("Текст с тех пор изменили")
    if "after_variant_id" in undo and row.variant_id != undo["after_variant_id"]:
        raise Changed("Выбран другой текст")
    current = await archive.selected(s, row)
    previous_id = undo.get("variant_id")
    if not previous_id and current and (current.details or {}).get("proposal_id") == p.id:
        previous_id = current.parent_id
    previous = await s.get(LyricsVariant, previous_id) if previous_id else None
    if previous is None:
        lines, plain = undo.get("lines"), undo.get("plain")
        if parse.kind_of(lines, plain) == "none":
            raise Changed("Исходный текст больше недоступен")
        previous = await archive.keep(s, row.track_id, row.source or "library", parse.kind_of(lines, plain), lines, plain)
    archive.activate(row, previous)
    row.pinned = bool(undo.get("pinned"))
    row.offset_ms = undo.get("offset_ms", row.offset_ms)
    await s.flush()
    await _retag(s, row.track_id)
