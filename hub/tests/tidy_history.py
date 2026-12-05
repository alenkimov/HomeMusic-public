"""Read-only inventory of saved Tidy decisions and the evidence still available."""

from __future__ import annotations

from collections import Counter

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import engine
from app.imports.resolve import track_query
from app.library import version_tail
from app.matching.normalize import clean_isrc, normalize_title, same_version
from app.models.imports import ImportItem
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsVariant
from app.models.tidy import TidyProposal
from app.tidy import kind_common, kinds
from tests.tidy_text_replay import mask_evidence, removal_evidence


async def _original_text(s: AsyncSession, proposal: TidyProposal) -> list[str] | None:
    undo = proposal.undo_json or {}
    if "lines" in undo and "plain" in undo:
        saved = Lyrics(kind="plain", lines_json=undo["lines"], plain=undo["plain"])
    elif variant_id := undo.get("variant_id"):
        saved = await s.get(LyricsVariant, variant_id)
    else:
        saved = await s.get(Lyrics, proposal.subject_id)
    if saved is not None and kind_common.text_hash(saved) == proposal.was_json.get("text"):
        return kind_common.text_lines(saved)
    return None


async def _text_report(s: AsyncSession, proposal: TidyProposal) -> dict:
    lines = await _original_text(s, proposal)
    evidence = []
    if lines is not None:
        if proposal.kind == "lyrics":
            positions = proposal.to_json["drop"]
            evidence = [removal_evidence(lines[i]) if 0 <= i < len(lines) else "offset_missing" for i in positions]
        else:
            replacements = {int(i): words for i, words in proposal.to_json["replace"].items()}
            evidence = [mask_evidence(lines[i], words) if 0 <= i < len(lines) else "offset_missing"
                        for i, words in replacements.items()]
    return {
        "id": proposal.id, "kind": proposal.kind, "state": proposal.state, "by": proposal.by,
        "auto": proposal.auto, "exact_original": lines is not None, "line_evidence": dict(Counter(evidence)),
    }


async def _open_signals(s: AsyncSession, proposal: TidyProposal) -> dict[str, str]:
    if proposal.kind not in {"vtail", "import_match"}:
        return {}
    track = await s.get(Track, proposal.subject_id)
    if track is None:
        return {}
    if proposal.kind == "vtail":
        tail = version_tail.asked(track.title)
        if tail is None:
            return {"title_tail": "already_recognized" if version_tail.split(track.title)[1] else "missing"}
        return {"title_tail": "unchanged" if tail == proposal.to_json.get("version") else "changed"}

    item = await s.get(ImportItem, int(proposal.was_json["item"]))
    if item is None:
        return {}
    incoming = track_query(item.raw_json or {})
    incoming_isrc, current_isrc = clean_isrc(incoming.isrc), clean_isrc(track.isrc)
    if not incoming_isrc or not current_isrc:
        isrc = "missing"
    else:
        isrc = "same" if incoming_isrc == current_isrc else "different"
    left, right = normalize_title(incoming.title), normalize_title(track.title)
    return {
        "isrc": isrc,
        "normalized_title": "same" if left.text == right.text else "different",
        "version_label": "compatible" if same_version(left.version, right.version or track.version) else "different",
    }


async def history_report() -> dict:
    db_engine = engine()
    async with db_engine.connect() as conn, conn.begin():
        await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        async with AsyncSession(bind=conn) as s:
            journal = list(await s.scalars(select(TidyProposal).order_by(TidyProposal.id)))
            counts = Counter((p.kind, p.state, p.by, p.auto) for p in journal)
            open_cases = []
            text_cases = []
            for proposal in journal:
                if proposal.state == "open":
                    holds = await kinds.holds(s, proposal)
                    open_cases.append({
                        "id": proposal.id, "kind": proposal.kind, "sure": proposal.sure,
                        "matches_saved_state": holds, "signals": await _open_signals(s, proposal) if holds else {},
                    })
                if proposal.kind in {"lyrics", "uncensor"}:
                    text_cases.append(await _text_report(s, proposal))
            return {
                "total": len(journal), "open_cases": open_cases,
                "counts": [{"kind": kind, "state": state, "by": by, "auto": auto, "count": n}
                           for (kind, state, by, auto), n in sorted(counts.items())],
                "text_cases": text_cases,
            }
