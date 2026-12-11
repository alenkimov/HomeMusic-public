"""Stored lyric variants and the selection shared by the player's read paths."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.lyrics import parse
from app.matching.search_keys import normalize_lyrics_search
from app.models.base import utcnow
from app.models.lyrics import Lyrics, LyricsTranslation, LyricsVariant

HUB_SOURCE = "hub"
MANUAL_SOURCE = "manual"


def digest_of(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def keep(
    s: AsyncSession, track_id: int, source: str, kind: str, lines: list | None, plain: str | None,
    *, parent_id: int | None = None, details: dict | None = None, taken_at: datetime | None = None,
    original_id: int | None = None,
) -> LyricsVariant:
    digest = digest_of([kind, lines, plain, parent_id, details])
    key = dict(track_id=track_id, source=source, digest=digest)
    stmt = insert(LyricsVariant).values(**key, kind=kind, lines_json=lines, plain=plain, parent_id=parent_id,
                                        details=details, created_at=taken_at or utcnow())
    if original_id is not None:
        stmt = stmt.values(id=original_id)
    variant = await s.scalar(stmt.on_conflict_do_nothing(constraint="uq_lyrics_variant_content").returning(LyricsVariant))
    return variant if variant is not None else (await s.scalars(select(LyricsVariant).filter_by(**key))).one()


async def selected(s: AsyncSession, row: Lyrics) -> LyricsVariant | None:
    if row.kind == "none":
        return None
    if row.variant_id is not None:
        return await s.get(LyricsVariant, row.variant_id)
    return await keep(s, row.track_id, row.source or "library", row.kind, row.lines_json, row.plain,
                      taken_at=row.fetched_at)


def activate(row: Lyrics, variant: LyricsVariant | None, *, empty_source: str | None = None) -> None:
    row.variant_id = variant.id if variant else None
    row.kind = variant.kind if variant else "none"
    row.source = variant.source if variant else empty_source
    row.lines_json = variant.lines_json if variant else None
    row.plain = variant.plain if variant else None
    row.search_text = normalize_lyrics_search(parse.plain_of(row.lines_json, row.plain)) if variant else None
    row.fetched_at = utcnow()


async def snapshot(s: AsyncSession, track_id: int) -> dict[str, Any]:
    row = await s.get(Lyrics, track_id)
    chosen = await selected(s, row) if row else None
    variants = await s.scalars(select(LyricsVariant).where(LyricsVariant.track_id == track_id).order_by(LyricsVariant.id))
    translations = await s.scalars(select(LyricsTranslation).where(LyricsTranslation.track_id == track_id))
    return {
        "track_id": track_id,
        "selection": {"id": chosen.id if chosen else None, "source": row.source, "pinned": row.pinned,
                      "offset_ms": row.offset_ms, "at": row.fetched_at.isoformat()} if row else None,
        "variants": [{"id": v.id, "source": v.source, "kind": v.kind, "lines": v.lines_json, "plain": v.plain,
                      "parent": v.parent_id, "details": v.details, "at": v.created_at.isoformat()} for v in variants],
        "translations": [{"lang": tr.lang, "source_sig": tr.source_sig, "provider": tr.provider, "lines_json": tr.lines_json,
                          "edited_json": tr.edited_json, "updated_at": tr.updated_at.isoformat(),
                          "created_at": tr.created_at.isoformat()} for tr in translations],
    }


async def restore(s: AsyncSession, track_id: int, data: dict[str, Any]) -> None:
    if not (data["selection"] or data["variants"] or data["translations"]):
        return
    variants: dict[int, LyricsVariant] = {}
    for saved in data["variants"]:
        parent = variants.get(saved["parent"])
        details = saved["details"]
        if details and details.get("evidence"):
            evidence = [{**line, "sources": [
                {**source, "variant_id": variants[source["variant_id"]].id}
                if source.get("variant_id") in variants else source for source in line.get("sources", [])
            ]} for line in details["evidence"]]
            details = {**details, "evidence": evidence}
        variants[saved["id"]] = await keep(s, track_id, saved["source"], saved["kind"], saved["lines"], saved["plain"],
                                          parent_id=parent.id if parent else None, details=details,
                                          taken_at=datetime.fromisoformat(saved["at"]),
                                          original_id=saved["id"] if data.get("track_id") == track_id else None)
    row = await s.get(Lyrics, track_id)
    if (choice := data["selection"]) and (row is None or (row.kind == "none" and not row.pinned and choice["id"])):
        if row is None:
            row = Lyrics(track_id=track_id)
            s.add(row)
        activate(row, variants.get(choice["id"]), empty_source=choice["source"])
        row.offset_ms, row.pinned, row.fetched_at = choice["offset_ms"], choice["pinned"], datetime.fromisoformat(choice["at"])
    for saved in data["translations"]:
        values = {**saved, "updated_at": datetime.fromisoformat(saved["updated_at"]),
                  "created_at": datetime.fromisoformat(saved["created_at"])}
        await s.execute(insert(LyricsTranslation).values(track_id=track_id, **values).on_conflict_do_nothing())
    await s.flush()


async def set_no_words(s: AsyncSession, track_ids: list[int], on: bool) -> None:
    """«Без слов» put on tracks by hand, or taken off (app/tags.py). On: they have no text and none is looked for,
    as if the listener said so in the lyrics window. Off: a track without a text is looked for again, as a new one."""
    for i in range(0, len(track_ids), 300):
        part = track_ids[i:i + 300]
        rows = {r.track_id: r for r in (await s.execute(select(Lyrics).where(Lyrics.track_id.in_(part)))).scalars()}
        for tid in part:
            row = rows.get(tid)
            if on:
                if row is None:
                    row = Lyrics(track_id=tid, offset_ms=0, pinned=False)
                    s.add(row)
                activate(row, None)
                row.pinned, row.offset_ms = True, 0
            elif row is not None and row.kind == "none":
                await s.delete(row)  # the scan takes a track without a row as a new one
    await s.flush()
