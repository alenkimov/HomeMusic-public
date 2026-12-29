"""Offline batch export/apply for Helium (`flash_lite`) literary song translations and Genius facts."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from sqlalchemy import case, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import db, song_facts
from app.lyrics import human_translate, translate, translations
from app.models.base import utcnow
from app.models.enrichment import SongFactsCache
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsTranslation
from app.models.playlists import Playlist, PlaylistItem
from app.models.plays import PlayEvent

log = logging.getLogger(__name__)

TARGET_LANG = "ru"
_UK_LETTERS = frozenset("іїєґІЇЄҐ")
_BATCH_PAGE_SIZE = 200
_MAX_FACT_TEXT_LEN = 4000
_MIN_FACT_CYR_RATIO = 0.25


def _playlist_exists(kind: str):
    return exists(
        select(PlaylistItem.id)
        .join(Playlist, Playlist.id == PlaylistItem.playlist_id)
        .where(PlaylistItem.track_id == Track.id, Playlist.kind == kind)
    )


def _cyrillic_stats(texts: list[str]) -> tuple[int, int, bool]:
    alpha = 0
    cyr = 0
    has_uk = False
    for text in texts:
        for ch in text:
            if ch in _UK_LETTERS:
                has_uk = True
            if ch.isalpha():
                alpha += 1
                if "\u0400" <= ch <= "\u04ff":
                    cyr += 1
    return alpha, cyr, has_uk


def _is_russian_source(src_lines: list[str], detected: str | None) -> bool:
    if detected == TARGET_LANG:
        return True
    alpha, cyr, has_uk = _cyrillic_stats(src_lines)
    return alpha > 0 and (cyr / alpha) >= 0.55 and not has_uk


def _is_valid_ru_fact_text(text: str) -> bool:
    if len(text) > _MAX_FACT_TEXT_LEN:
        return False
    alpha, cyr, _ = _cyrillic_stats([text])
    return alpha > 0 and (cyr / alpha) >= _MIN_FACT_CYR_RATIO


def _should_skip_existing(existing: LyricsTranslation | None) -> bool:
    return existing is not None and translations.is_clean_translation(existing)


def _extract_facts_fields(payload: dict[str, object]) -> tuple[str, list[dict[str, str]]]:
    about = song_facts._as_str(payload.get("about")) or ""
    raw_anns = payload.get("annotations")
    annotations: list[dict[str, str]] = []
    if isinstance(raw_anns, list):
        for entry in raw_anns:
            if not isinstance(entry, dict):
                continue
            fragment = song_facts._as_str(entry.get("fragment")) or ""
            body = song_facts._as_str(entry.get("body")) or ""
            if fragment and body:
                annotations.append({"fragment": fragment, "body": body})
    return about, annotations


async def _upsert_lyrics_translation(
    s: AsyncSession,
    *,
    track_id: int,
    lang: str,
    source_sig: str,
    provider: str,
    model: str,
    lines: list[str],
    commit: bool,
) -> None:
    stmt = pg_insert(LyricsTranslation).values(
        track_id=track_id,
        lang=lang,
        source_sig=source_sig,
        provider=provider,
        model=model,
        prompt_ver=translate.PROMPT_VERSION,
        lines_json=lines,
        edited_json=[],
    )
    await s.execute(stmt.on_conflict_do_nothing())
    kept = await s.get_one(
        LyricsTranslation,
        (track_id, lang, source_sig),
        populate_existing=True,
        with_for_update=True,
    )
    old_lines = list(kept.lines_json or [])
    keep_edits = translations.is_clean_translation(kept)
    edited = [i for i in (kept.edited_json or []) if isinstance(i, int)] if keep_edits else []
    merged = list(lines)
    if keep_edits:
        for ed_i in edited:
            if 0 <= ed_i < min(len(merged), len(old_lines)):
                merged[ed_i] = old_lines[ed_i]
    kept.provider = provider
    kept.model = model
    kept.prompt_ver = translate.PROMPT_VERSION
    kept.lines_json = merged
    kept.edited_json = edited
    kept.updated_at = utcnow()
    if commit:
        await s.commit()


async def _export_lyrics(
    s: AsyncSession,
    lyrics_limit: int,
    exclude_track_ids: set[int] | frozenset[int] = frozenset(),
) -> tuple[list[dict[str, object]], int]:
    if lyrics_limit <= 0:
        return [], 0

    is_liked = _playlist_exists("liked")
    is_user_pl = _playlist_exists("user")
    play_counts = (
        select(PlayEvent.track_id, func.count(PlayEvent.id).label("play_cnt"))
        .where(PlayEvent.track_id.is_not(None), PlayEvent.kind.in_(("finish", "start")))
        .group_by(PlayEvent.track_id)
        .subquery()
    )
    priority_bucket = case(
        (is_liked, 0),
        (is_user_pl, 1),
        (func.coalesce(play_counts.c.play_cnt, 0) > 0, 2),
        else_=3,
    )

    items: list[dict[str, object]] = []
    direct_human_saved = 0
    http_probes = 0
    max_http_probes = max(lyrics_limit * 2, 24)
    offset = 0

    while len(items) < lyrics_limit and http_probes < max_http_probes:
        stmt = select(Track, Lyrics).join(Lyrics, Lyrics.track_id == Track.id).outerjoin(play_counts, play_counts.c.track_id == Track.id).where(Lyrics.kind != "none")
        if exclude_track_ids:
            stmt = stmt.where(Track.id.not_in(exclude_track_ids))
        rows = (await s.execute(stmt.order_by(priority_bucket.asc(), func.coalesce(play_counts.c.play_cnt, 0).desc(), Lyrics.track_id.desc()).offset(offset).limit(_BATCH_PAGE_SIZE))).all()
        if not rows:
            break
        offset += len(rows)

        track_ids = [track.id for track, _ in rows]
        tr_rows = (
            await s.scalars(
                select(LyricsTranslation).where(
                    LyricsTranslation.track_id.in_(track_ids),
                    LyricsTranslation.lang == TARGET_LANG,
                )
            )
        ).all()
        existing_map = {(tr.track_id, tr.source_sig): tr for tr in tr_rows}

        for track, lyrics_row in rows:
            if len(items) >= lyrics_limit or http_probes >= max_http_probes:
                break
            if track.id in exclude_track_ids:
                continue

            src_lines = translations.source_lines(lyrics_row)
            if sum(1 for ln in src_lines if ln.strip()) < 2:
                continue
            if sum(1 for ln in src_lines if any(ch.isalpha() for ch in ln)) < 2:
                continue

            detected = translate.detect("\n".join(src_lines))
            if _is_russian_source(src_lines, detected):
                continue

            sig = translations.sig_of(src_lines)
            if _should_skip_existing(existing_map.get((track.id, sig))):
                continue

            await s.commit()
            http_probes += 1

            human_source: str | None = None
            human_reference: str | None = None
            amalgama_res = await human_translate.fetch_amalgama_pairs(track.artist, track.title, source_lines=src_lines)
            if amalgama_res is not None:
                pairs, slug_path = amalgama_res
                exact = human_translate.align_amalgama_exact(src_lines, pairs, TARGET_LANG)
                if exact is not None:
                    await _upsert_lyrics_translation(
                        s,
                        track_id=track.id,
                        lang=TARGET_LANG,
                        source_sig=sig,
                        provider="amalgama",
                        model=f"amalgama:{slug_path}"[:120],
                        lines=exact,
                        commit=True,
                    )
                    direct_human_saved += 1
                    continue
                if len(pairs) >= 5:
                    human_source = "amalgama"
                    human_reference = "\n".join(f"{orig} => {ru}" for orig, ru in pairs[:140])

            if human_source is None:
                genius_res = await human_translate.fetch_genius_translation(track.artist, track.title, TARGET_LANG)
                if genius_res is not None:
                    g_text, _ = genius_res
                    human_source = "genius"
                    human_reference = g_text[:8000]

            indices, texts, breaks = translate.split_non_empty(src_lines)
            if len(texts) < 2:
                continue

            numbered_lines = [
                {
                    "n": pos + 1,
                    "idx": idx,
                    "text": text,
                    "stanza_break": pos in breaks,
                }
                for pos, (idx, text) in enumerate(zip(indices, texts, strict=True))
            ]
            items.append({
                "track_id": track.id,
                "artist": track.artist,
                "title": track.title,
                "source_sig": sig,
                "total_lines": len(src_lines),
                "detected_lang": detected,
                "numbered_lines": numbered_lines,
                "human_source": human_source,
                "human_reference": human_reference,
            })

    return items, direct_human_saved


async def _export_facts(
    s: AsyncSession,
    facts_limit: int,
    probe_genius_facts: bool,
    exclude_fact_keys: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, object]]:
    if facts_limit <= 0:
        return []

    is_liked = _playlist_exists("liked")
    is_user_pl = _playlist_exists("user")
    facts_priority = case(
        (Track.id.is_(None), 3),
        (is_liked, 0),
        (is_user_pl, 1),
        else_=2,
    )

    cached_stmt = select(SongFactsCache, Track).outerjoin(Track, Track.id == SongFactsCache.track_id).where(
        SongFactsCache.status == "found",
        or_(SongFactsCache.source_lang.is_(None), SongFactsCache.source_lang != TARGET_LANG),
        or_(SongFactsCache.ru_json.is_(None), SongFactsCache.translated_model.is_(None), SongFactsCache.translated_model != "helium"),
    )
    if exclude_fact_keys:
        cached_stmt = cached_stmt.where(SongFactsCache.lookup_key.not_in(exclude_fact_keys))
    cached_rows = (await s.execute(cached_stmt.order_by(facts_priority.asc(), SongFactsCache.updated_at.desc(), SongFactsCache.lookup_key.asc()).limit(max(facts_limit * 4, 24)))).all()

    facts_items: list[dict[str, object]] = []
    seen_keys: set[str] = set()
    for cache_row, track in cached_rows:
        if len(facts_items) >= facts_limit:
            break
        if cache_row.lookup_key in exclude_fact_keys:
            continue
        payload = cache_row.payload_json if isinstance(cache_row.payload_json, dict) else {}
        about, annotations = _extract_facts_fields(payload)
        if not about and not annotations:
            continue
        artist = (track.artist if track is not None else None) or song_facts._as_str(payload.get("artist")) or ""
        title = (track.title if track is not None else None) or song_facts._as_str(payload.get("title")) or ""
        seen_keys.add(cache_row.lookup_key)
        facts_items.append({
            "lookup_key": cache_row.lookup_key,
            "track_id": cache_row.track_id,
            "artist": artist,
            "title": title,
            "about": about,
            "annotations": annotations,
        })

    if not probe_genius_facts or len(facts_items) >= facts_limit:
        return facts_items

    need = facts_limit - len(facts_items)
    pl_priority = case((is_liked, 0), else_=1)
    playlist_tracks = (
        await s.scalars(
            select(Track)
            .where(or_(is_liked, is_user_pl))
            .order_by(pl_priority.asc(), Track.id.desc())
            .limit(max(need * 10, 60) + len(exclude_fact_keys))
        )
    ).all()

    candidates: list[tuple[Track, str, str]] = []
    candidate_keys: set[str] = set()
    for track in playlist_tracks:
        primary_artist = track.artist.split(",")[0].strip() or track.artist
        key = song_facts.make_lookup_key(primary_artist, track.title)
        if not key or key in seen_keys or key in candidate_keys or key in exclude_fact_keys:
            continue
        candidate_keys.add(key)
        candidates.append((track, primary_artist, key))

    if not candidates:
        return facts_items

    existing_keys = set(
        (
            await s.scalars(
                select(SongFactsCache.lookup_key).where(SongFactsCache.lookup_key.in_(candidate_keys))
            )
        ).all()
    )
    to_probe = [(t, pa, k) for t, pa, k in candidates if k not in existing_keys][:need]
    if not to_probe:
        return facts_items

    await s.commit()
    for track, primary_artist, key in to_probe:
        fetched = await song_facts._fetch_genius_facts(primary_artist, track.title)
        if fetched is None:
            continue
        if not fetched.has_facts:
            await song_facts._upsert_cache(
                s, lookup_key=key, track_id=track.id, status="empty",
                genius_song_id=fetched.genius_song_id, genius_url=fetched.genius_url,
                source_lang=fetched.source_lang, payload_json={}, ru_json=None, translated_model=None,
            )
            continue

        await song_facts._upsert_cache(
            s, lookup_key=key, track_id=track.id, status="found",
            genius_song_id=fetched.genius_song_id, genius_url=fetched.genius_url,
            source_lang=fetched.source_lang, payload_json=fetched.payload, ru_json=None, translated_model=None,
        )
        if fetched.source_lang == TARGET_LANG:
            continue
        about, annotations = _extract_facts_fields(fetched.payload)
        if not about and not annotations:
            continue
        facts_items.append({
            "lookup_key": key,
            "track_id": track.id,
            "artist": track.artist,
            "title": track.title,
            "about": about,
            "annotations": annotations,
        })

    return facts_items


async def export_batch(
    s: AsyncSession,
    *,
    lyrics_limit: int = 12,
    facts_limit: int = 4,
    probe_genius_facts: bool = True,
    exclude_track_ids: set[int] | frozenset[int] = frozenset(),
    exclude_fact_keys: set[str] | frozenset[str] = frozenset(),
) -> dict[str, object]:
    """Export priority untranslated lyrics and Genius song facts for offline Helium translation."""
    lyrics_items, direct_human_saved = await _export_lyrics(s, lyrics_limit, exclude_track_ids)
    facts_items = await _export_facts(s, facts_limit, probe_genius_facts, exclude_fact_keys)
    return {
        "version": 1,
        "direct_human_saved": direct_human_saved,
        "lyrics": lyrics_items,
        "facts": facts_items,
    }


def _strip_line_prefix(text: str, n: int) -> str:
    cleaned = text.strip()
    prefix = f"{n}."
    if cleaned.startswith(prefix) and (len(cleaned) == len(prefix) or cleaned[len(prefix)].isspace()):
        return cleaned[len(prefix):].strip()
    return cleaned


def _reconstruct_lyrics_lines(
    pkt_item: dict[str, object],
    item: dict[str, object],
) -> tuple[list[str], list[int]] | None:
    total_lines = pkt_item.get("total_lines")
    raw_numbered = pkt_item.get("numbered_lines")
    if (
        not isinstance(total_lines, int)
        or isinstance(total_lines, bool)
        or total_lines <= 0
        or not isinstance(raw_numbered, list)
    ):
        return None

    numbered_pairs: list[tuple[int, int]] = []
    for entry in raw_numbered:
        if not isinstance(entry, dict):
            return None
        n_val = entry.get("n")
        idx_val = entry.get("idx")
        if (
            not isinstance(n_val, int)
            or isinstance(n_val, bool)
            or not isinstance(idx_val, int)
            or isinstance(idx_val, bool)
            or not (0 <= idx_val < total_lines)
        ):
            return None
        numbered_pairs.append((n_val, idx_val))

    non_empty_indices = [idx for _, idx in numbered_pairs]
    translations_val = item.get("translations")
    if isinstance(translations_val, dict):
        full_lines = ["" for _ in range(total_lines)]
        for n_val, idx_val in numbered_pairs:
            raw_line = translations_val.get(str(n_val))
            if not isinstance(raw_line, str) and n_val in translations_val:
                raw_line = translations_val.get(n_val)
            if isinstance(raw_line, str):
                full_lines[idx_val] = _strip_line_prefix(raw_line, n_val)
        return full_lines, non_empty_indices

    if isinstance(translations_val, list):
        if len(translations_val) != len(numbered_pairs) or not all(isinstance(x, str) for x in translations_val):
            return None
        full_lines = ["" for _ in range(total_lines)]
        for (n_val, idx_val), raw_line in zip(numbered_pairs, translations_val, strict=True):
            full_lines[idx_val] = _strip_line_prefix(str(raw_line), n_val)
        return full_lines, non_empty_indices

    if translations_val is not None:
        return None

    lines_val = item.get("lines")
    if isinstance(lines_val, list) and len(lines_val) == total_lines and all(isinstance(x, str) for x in lines_val):
        return [str(x).strip() for x in lines_val], non_empty_indices
    return None


async def _apply_lyrics_item(
    s: AsyncSession,
    pkt_item: dict[str, object],
    item: dict[str, object],
) -> bool:
    tid = pkt_item.get("track_id")
    sig = pkt_item.get("source_sig")
    if not isinstance(tid, int) or isinstance(tid, bool) or not isinstance(sig, str):
        return False

    reconstructed = _reconstruct_lyrics_lines(pkt_item, item)
    if reconstructed is None:
        return False
    full_lines, non_empty_indices = reconstructed

    lyrics_row = await s.get(Lyrics, tid)
    if lyrics_row is None or lyrics_row.kind == "none":
        return False
    src_lines = translations.source_lines(lyrics_row)
    if len(src_lines) != len(full_lines) or translations.sig_of(src_lines) != sig:
        return False

    existing = await s.get(LyricsTranslation, (tid, TARGET_LANG, sig), with_for_update=True)
    if existing is not None and existing.provider in ("amalgama", "genius"):
        return False
    keep_edits = existing is not None and translations.is_clean_translation(existing)
    edited = [i for i in (existing.edited_json or []) if isinstance(i, int)] if keep_edits else []
    existing_lines = list(existing.lines_json or []) if (keep_edits and existing is not None) else []
    for ed_i in edited:
        if 0 <= ed_i < min(len(existing_lines), len(full_lines)):
            full_lines[ed_i] = existing_lines[ed_i]

    cleaned = translate.strip_untranslated(src_lines, full_lines, TARGET_LANG, edited=frozenset(edited))
    translatable = [i for i in non_empty_indices if not translate.is_vocal_or_short(src_lines[i])]
    if translatable:
        translated_count = sum(1 for i in translatable if cleaned[i].strip())
        if translated_count < max(1, int(len(translatable) * 0.6)):
            return False

    human_source = pkt_item.get("human_source")
    has_human = isinstance(human_source, str) and bool(human_source.strip())
    provider = "llm_human" if has_human else "llm"
    model = f"{human_source.strip()}+helium"[:120] if has_human and isinstance(human_source, str) else "helium"

    await _upsert_lyrics_translation(
        s,
        track_id=tid,
        lang=TARGET_LANG,
        source_sig=sig,
        provider=provider,
        model=model,
        lines=cleaned,
        commit=False,
    )
    return True


async def _apply_facts_item(
    s: AsyncSession,
    pkt_fact: dict[str, object],
    item: dict[str, object],
) -> bool:
    lkey = pkt_fact.get("lookup_key")
    if not isinstance(lkey, str) or not lkey:
        return False
    orig_about = str(pkt_fact.get("about") or "")
    raw_orig_anns = pkt_fact.get("annotations")
    orig_anns = [a for a in (raw_orig_anns if isinstance(raw_orig_anns, list) else []) if isinstance(a, dict)]

    validated = song_facts._validate_translation(
        {"about": item.get("about"), "annotations": item.get("annotations")},
        about=orig_about,
        annotations=orig_anns,
    )
    if validated is None:
        return False

    ru_about = validated.get("about")
    ru_anns = validated.get("annotations")
    if not isinstance(ru_about, str) or not isinstance(ru_anns, list):
        return False
    if ru_about and not _is_valid_ru_fact_text(ru_about):
        return False
    if any(not isinstance(ann, str) or not _is_valid_ru_fact_text(ann) for ann in ru_anns):
        return False

    row = await s.get(SongFactsCache, lkey, with_for_update=True)
    if row is None or row.status != "found" or row.source_lang == TARGET_LANG:
        return False
    db_payload = row.payload_json if isinstance(row.payload_json, dict) else {}
    db_about, db_anns = _extract_facts_fields(db_payload)
    if bool(db_about) != bool(orig_about.strip()) or len(db_anns) != len(orig_anns):
        return False

    row.ru_json = validated
    row.translated_model = "helium"
    row.updated_at = utcnow()
    return True


async def apply_batch(
    s: AsyncSession,
    packet: dict[str, object],
    result: dict[str, object],
) -> dict[str, object]:
    """Validate Helium's output against `packet` and persist accepted lyrics & facts translations."""
    packet_lyrics: dict[tuple[int, str], dict[str, object]] = {}
    raw_pkt_lyrics = packet.get("lyrics")
    if isinstance(raw_pkt_lyrics, list):
        for entry in raw_pkt_lyrics:
            if not isinstance(entry, dict):
                continue
            tid = entry.get("track_id")
            sig = entry.get("source_sig")
            if isinstance(tid, int) and not isinstance(tid, bool) and isinstance(sig, str):
                packet_lyrics[(tid, sig)] = entry

    packet_facts: dict[str, dict[str, object]] = {}
    raw_pkt_facts = packet.get("facts")
    if isinstance(raw_pkt_facts, list):
        for entry in raw_pkt_facts:
            if not isinstance(entry, dict):
                continue
            lkey = entry.get("lookup_key")
            if isinstance(lkey, str) and lkey:
                packet_facts[lkey] = entry

    applied_lyrics = 0
    rejected_lyrics = 0
    applied_track_ids: list[int] = []
    seen_lyrics_keys: set[tuple[int, str]] = set()
    raw_res_lyrics = result.get("lyrics")
    for item in raw_res_lyrics if isinstance(raw_res_lyrics, list) else ():
        if not isinstance(item, dict):
            rejected_lyrics += 1
            continue
        tid = item.get("track_id")
        sig = item.get("source_sig")
        if not isinstance(tid, int) or isinstance(tid, bool) or not isinstance(sig, str):
            rejected_lyrics += 1
            continue
        key = (tid, sig)
        if key in seen_lyrics_keys:
            continue
        seen_lyrics_keys.add(key)
        pkt_item = packet_lyrics.get(key)
        if pkt_item is None or not await _apply_lyrics_item(s, pkt_item, item):
            rejected_lyrics += 1
        else:
            applied_lyrics += 1
            applied_track_ids.append(tid)

    applied_facts = 0
    rejected_facts = 0
    applied_fact_keys: list[str] = []
    seen_fact_keys: set[str] = set()
    raw_res_facts = result.get("facts")
    for item in raw_res_facts if isinstance(raw_res_facts, list) else ():
        if not isinstance(item, dict):
            rejected_facts += 1
            continue
        lkey = item.get("lookup_key")
        if not isinstance(lkey, str) or not lkey:
            rejected_facts += 1
            continue
        if lkey in seen_fact_keys:
            continue
        seen_fact_keys.add(lkey)
        pkt_fact = packet_facts.get(lkey)
        if pkt_fact is None or not await _apply_facts_item(s, pkt_fact, item):
            rejected_facts += 1
        else:
            applied_facts += 1
            applied_fact_keys.append(lkey)

    await s.commit()
    return {
        "applied_lyrics": applied_lyrics,
        "rejected_lyrics": rejected_lyrics,
        "applied_facts": applied_facts,
        "rejected_facts": rejected_facts,
        "applied_track_ids": applied_track_ids,
        "applied_fact_keys": applied_fact_keys,
    }


async def _run_export(
    lyrics_limit: int,
    facts_limit: int,
    probe_genius_facts: bool,
    exclude_track_ids: frozenset[int] = frozenset(),
    exclude_fact_keys: frozenset[str] = frozenset(),
) -> dict[str, object]:
    db.init_engine()
    try:
        async with db.session_scope() as s:
            return await export_batch(
                s, lyrics_limit=lyrics_limit, facts_limit=facts_limit, probe_genius_facts=probe_genius_facts,
                exclude_track_ids=exclude_track_ids, exclude_fact_keys=exclude_fact_keys,
            )
    finally:
        await db.dispose()


async def _run_apply(packet: dict[str, object], result: dict[str, object]) -> dict[str, object]:
    db.init_engine()
    try:
        async with db.session_scope() as s:
            return await apply_batch(s, packet, result)
    finally:
        await db.dispose()


def _parse_exclude_tracks(raw: str) -> frozenset[int]:
    try:
        return frozenset(int(tok) for part in raw.split(",") if (tok := part.strip()))
    except ValueError as exc:
        raise SystemExit("Invalid --exclude-tracks: expected comma-separated integers.") from exc


def _parse_exclude_facts(raw: str) -> frozenset[str]:
    if not raw.strip():
        return frozenset()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit("Invalid --exclude-facts-json: expected JSON list of strings.") from exc
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise SystemExit("Invalid --exclude-facts-json: expected JSON list of strings.")
    return frozenset(item for item in parsed if item)


def _load_apply_payload(packet_path: str | None, result_path: str | None) -> tuple[dict[str, object], dict[str, object]]:
    if bool(packet_path) != bool(result_path):
        raise SystemExit("Both --packet and --result are required when specifying files.")
    if packet_path and result_path:
        packet_obj = json.loads(Path(packet_path).read_text(encoding="utf-8"))
        result_obj = json.loads(Path(result_path).read_text(encoding="utf-8"))
    else:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise SystemExit("Expected JSON object with 'packet' and 'result' on stdin.")
        packet_obj = payload.get("packet")
        result_obj = payload.get("result")
    if not isinstance(packet_obj, dict) or not isinstance(result_obj, dict):
        raise SystemExit("Both 'packet' and 'result' must be JSON objects.")
    return packet_obj, result_obj


def main() -> None:
    parser = argparse.ArgumentParser(description="Helium offline batch lyrics & song-facts export/apply.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export", help="Export priority lyrics and song facts packet as JSON.")
    p_exp.add_argument("--lyrics-limit", type=int, default=12)
    p_exp.add_argument("--facts-limit", type=int, default=4)
    p_exp.add_argument("--no-probe-facts", action="store_true")
    p_exp.add_argument("--exclude-tracks", default="")
    p_exp.add_argument("--exclude-facts-json", default="[]")

    p_app = sub.add_parser("apply", help="Apply Helium translation result JSON back to PostgreSQL.")
    p_app.add_argument("--packet", default=None)
    p_app.add_argument("--result", default=None)

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "export":
        payload = asyncio.run(_run_export(
            args.lyrics_limit, args.facts_limit, not args.no_probe_facts,
            exclude_track_ids=_parse_exclude_tracks(args.exclude_tracks),
            exclude_fact_keys=_parse_exclude_facts(args.exclude_facts_json),
        ))
        print(json.dumps(payload, ensure_ascii=False))
        return

    packet_obj, result_obj = _load_apply_payload(args.packet, args.result)
    summary = asyncio.run(_run_apply(packet_obj, result_obj))
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
