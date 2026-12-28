"""Idempotent offline backfill to re-clean stored lyrics, unpin legacy Tidy rows, and re-cluster layers."""

from __future__ import annotations

import argparse
import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope, sessionmaker
from app.library.files import main_of
from app.lyrics import archive, clean, judge, parse
from app.matching.search_keys import normalize_lyrics_search
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsVariant, LyricText

log = logging.getLogger(__name__)


def _lines_from_payload(lines_json: object, plain: str | None) -> list[str]:
    if isinstance(lines_json, list) and lines_json:
        return [str(item.get("text") or "") for item in lines_json if isinstance(item, dict)]
    return (plain or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()


def lines_need_clean(lines: list[str], title: str | None, artist: str | None) -> bool:
    """True when `lines` contain credit/banner junk or section headers that `clean` now strips."""
    if not lines:
        return False
    return bool(clean.find_junk_indices(lines, track_title=title, track_artist=artist)) or any(
        ln.strip() and clean.is_section_header(ln) for ln in lines
    )


async def _collect_candidates(s: AsyncSession) -> tuple[int, set[int], set[int]]:
    legacy_hub_ids = set(
        (await s.scalars(
            select(Lyrics.track_id).where(
                Lyrics.kind != "none",
                Lyrics.source.in_((archive.HUB_SOURCE, "aligned")),
                Lyrics.pinned.is_(True),
                Lyrics.text_pinned.is_(False),
                Lyrics.text_id.is_(None),
            )
        )).all()
    )
    locked_ids = set(
        (await s.scalars(
            select(Lyrics.track_id).where((Lyrics.source == archive.MANUAL_SOURCE) | Lyrics.text_pinned.is_(True))
        )).all()
    )

    scanned_tracks, dirty_ids = 0, set[int]()
    last_tid = 0
    while chunk := (await s.execute(
        select(Lyrics.track_id, Lyrics.lines_json, Lyrics.plain, Track.title, Track.artist)
        .join(Track, Track.id == Lyrics.track_id)
        .where(
            Lyrics.track_id > last_tid,
            Lyrics.kind != "none",
            Lyrics.source != archive.MANUAL_SOURCE,
            Lyrics.text_pinned.is_(False),
        )
        .order_by(Lyrics.track_id.asc())
        .limit(1000)
    )).all():
        last_tid = int(chunk[-1][0])
        for tid, ljson, plain, title, artist in chunk:
            scanned_tracks += 1
            if lines_need_clean(_lines_from_payload(ljson, plain), title, artist):
                dirty_ids.add(int(tid))

    last_lt_id = 0
    while lt_chunk := (await s.execute(
        select(LyricText.id, LyricText.track_id, LyricText.lines_text, Track.title, Track.artist)
        .join(Track, Track.id == LyricText.track_id)
        .where(LyricText.id > last_lt_id, LyricText.is_manual.is_(False))
        .order_by(LyricText.id.asc())
        .limit(1000)
    )).all():
        last_lt_id = int(lt_chunk[-1][0])
        for _id, tid, lines_text, title, artist in lt_chunk:
            itid = int(tid)
            if itid not in locked_ids and itid not in dirty_ids and isinstance(lines_text, list):
                if lines_need_clean([str(x) for x in lines_text], title, artist):
                    dirty_ids.add(itid)

    last_vid = 0
    while v_chunk := (await s.execute(
        select(LyricsVariant.id, LyricsVariant.track_id, LyricsVariant.lines_json, LyricsVariant.plain, Track.title, Track.artist)
        .join(Track, Track.id == LyricsVariant.track_id)
        .where(LyricsVariant.id > last_vid, LyricsVariant.kind != "none", LyricsVariant.source != archive.MANUAL_SOURCE)
        .order_by(LyricsVariant.id.asc())
        .limit(1000)
    )).all():
        last_vid = int(v_chunk[-1][0])
        for _id, tid, ljson, plain, title, artist in v_chunk:
            itid = int(tid)
            if itid not in locked_ids and itid not in dirty_ids:
                if lines_need_clean(_lines_from_payload(ljson, plain), title, artist):
                    dirty_ids.add(itid)

    return scanned_tracks, legacy_hub_ids, dirty_ids


async def _reclean_track(
    s: AsyncSession,
    track_id: int,
    *,
    is_legacy_hub: bool,
) -> tuple[bool, bool, bool, int, tuple[int, str, str, int, int] | None]:
    track = await s.get(Track, track_id)
    row = await s.get(Lyrics, track_id)
    if row is not None and (row.source == archive.MANUAL_SOURCE or row.text_pinned):
        return False, False, False, 0, None

    prev_lines = parse.plain_of(row.lines_json, row.plain).splitlines() if (row and row.kind != "none") else []
    prev_sig = (row.kind, row.source, row.text_id, row.timing_id, row.lines_json, row.plain) if row else None

    unpinned = False
    if row is not None and is_legacy_hub and row.source in (archive.HUB_SOURCE, "aligned") and row.pinned and not row.text_pinned and row.text_id is None:
        row.pinned = False
        unpinned = True

    has_variants = (await s.scalar(select(LyricsVariant.id).where(LyricsVariant.track_id == track_id).limit(1))) is not None
    main_file = await main_of(s, track_id)
    if has_variants:
        sel = await judge.judge_track(s, track_id, file_uid=main_file.uid if main_file else None)
        if row is not None and not row.text_pinned and row.source != archive.MANUAL_SOURCE and sel.kind != "none":
            sel_plain = None if sel.lines_json else sel.plain
            need_apply = (
                row.kind != sel.kind
                or row.source != sel.source
                or row.text_id != (sel.text.id if sel.text else None)
                or row.timing_id != (sel.timing.id if sel.timing else None)
                or row.lines_json != sel.lines_json
                or row.plain != sel_plain
                or row.offset_ms != sel.offset_ms
            )
            if need_apply:
                await judge.apply_selection_to_row(s, row, sel)

    t_title = track.title if track is not None else None
    t_artist = track.artist if track is not None else None
    if row is not None and row.kind != "none" and not row.text_pinned and row.source != archive.MANUAL_SOURCE:
        cur_lines = parse.plain_of(row.lines_json, row.plain).splitlines()
        if not has_variants or lines_need_clean(cur_lines, t_title, t_artist):
            cleaned = clean.clean_lyrics_payload(
                row.lines_json if isinstance(row.lines_json, list) else None,
                row.plain,
                track_title=t_title,
                track_artist=t_artist,
            )
            new_plain = None if cleaned.lines_json else cleaned.plain
            if cleaned.lines_text and (cleaned.lines_json != row.lines_json or new_plain != row.plain):
                row.lines_json = cleaned.lines_json
                row.plain = new_plain
                row.kind = parse.kind_of(row.lines_json, row.plain)
                full_text = parse.plain_of(row.lines_json, row.plain)
                row.search_text = normalize_lyrics_search(full_text) if full_text else None

    new_sig = (row.kind, row.source, row.text_id, row.timing_id, row.lines_json, row.plain) if row else None
    new_lines = parse.plain_of(row.lines_json, row.plain).splitlines() if (row and row.kind != "none") else []
    cleaned_row = new_lines != prev_lines
    sample = (track_id, t_artist or "", t_title or "", len(prev_lines), len(new_lines)) if (cleaned_row and track) else None
    return unpinned, new_sig != prev_sig, cleaned_row, (max(0, len(prev_lines) - len(new_lines)) if cleaned_row else 0), sample


async def _run_batch(
    s: AsyncSession,
    batch: list[int],
    legacy_hub_ids: set[int],
    stats: dict[str, int],
    samples: list[tuple[int, str, str, int, int]],
) -> None:
    for tid in batch:
        unpinned, rejudged, cleaned_row, stripped_cnt, sample = await _reclean_track(
            s, tid, is_legacy_hub=(tid in legacy_hub_ids)
        )
        stats["unpinned_legacy_hub"] += int(unpinned)
        stats["rejudged_tracks"] += int(rejudged)
        stats["tracks_cleaned"] += int(cleaned_row)
        stats["stripped_lines_count"] += stripped_cnt
        if sample is not None and len(samples) < 15:
            samples.append(sample)


async def reclean_stored_lyrics(*, batch_size: int = 200, dry_run: bool = False) -> dict[str, int]:
    """Re-clean stored lyrics offline (`allow_network=False`), unpinning legacy `hub`/`aligned` rows."""
    async with session_scope() as s:
        scanned_tracks, legacy_hub_ids, dirty_ids = await _collect_candidates(s)

    candidate_ids = sorted(legacy_hub_ids | dirty_ids)
    stats = {
        "scanned_tracks": scanned_tracks,
        "unpinned_legacy_hub": 0,
        "rejudged_tracks": 0,
        "tracks_cleaned": 0,
        "stripped_lines_count": 0,
    }
    samples: list[tuple[int, str, str, int, int]] = []

    for start in range(0, len(candidate_ids), max(1, batch_size)):
        batch = candidate_ids[start : start + max(1, batch_size)]
        if dry_run:
            async with sessionmaker()() as s:
                await _run_batch(s, batch, legacy_hub_ids, stats, samples)
                await s.rollback()
        else:
            async with session_scope() as s:
                await _run_batch(s, batch, legacy_hub_ids, stats, samples)

    sample_str = ", ".join(f"{tid} ({artist} — {title}: {before}->{after})" for tid, artist, title, before, after in samples)
    log.info("reclean_stored_lyrics dry_run=%s stats=%s samples=[%s]", dry_run, stats, sample_str)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline idempotent re-clean of stored HomeMusic lyrics.")
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    print(asyncio.run(reclean_stored_lyrics(batch_size=args.batch_size, dry_run=args.dry_run)))


if __name__ == "__main__":
    main()
