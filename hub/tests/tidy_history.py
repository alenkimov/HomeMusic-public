"""Read-only inventory of saved Tidy decisions and the evidence still available."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime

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
from app.tidy import areas, kind_common, kinds
from tests.tidy_text_replay import mask_evidence, removal_evidence

SPLIT_CUTOFF = datetime(2026, 12, 3, 0, 0, 0)  # T1_early (< cutoff) vs T2_recent (>= cutoff)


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


def _temporal_split_summary(journal: list[TidyProposal]) -> dict[str, object]:
    """Out-of-sample temporal replay metrics (`T1_early` vs `T2_recent`) by AREA and overall."""
    splits: dict[str, dict[str, dict[str, int]]] = {
        "T1_early": defaultdict(lambda: {"auto_acc": 0, "auto_rev": 0, "man_acc": 0, "man_rej": 0, "man_rev": 0, "no_undo": 0}),
        "T2_recent": defaultdict(lambda: {"auto_acc": 0, "auto_rev": 0, "man_acc": 0, "man_rej": 0, "man_rev": 0, "no_undo": 0}),
    }
    for p in journal:
        if p.state == "open":
            continue
        ts = p.decided_at or p.created_at
        bucket = "T2_recent" if ts is not None and ts >= SPLIT_CUTOFF else "T1_early"
        area = areas.AREA_OF.get(p.kind, f"other:{p.kind}")
        stats = splits[bucket][area]
        if p.auto and p.state == "accepted":
            stats["auto_acc"] += 1
            if p.undo_json is None:
                stats["no_undo"] += 1
        elif p.auto and p.state == "reverted":
            stats["auto_rev"] += 1
        elif not p.auto and p.state == "accepted":
            stats["man_acc"] += 1
        elif not p.auto and p.state == "rejected":
            stats["man_rej"] += 1
        elif not p.auto and p.state == "reverted":
            stats["man_rev"] += 1

    out: dict[str, object] = {}
    for split_name, by_area in splits.items():
        area_out: dict[str, dict[str, object]] = {}
        tot_acc = tot_rev = tot_no_undo = 0
        for area, st in sorted(by_area.items()):
            denom = st["auto_acc"] + st["auto_rev"]
            prec = round(st["auto_acc"] / denom, 6) if denom else None
            area_out[area] = {**st, "auto_precision": prec}
            tot_acc += st["auto_acc"]
            tot_rev += st["auto_rev"]
            tot_no_undo += st["no_undo"]
        denom_all = tot_acc + tot_rev
        out[split_name] = {
            "auto_accepted": tot_acc,
            "auto_reverted": tot_rev,
            "auto_no_undo": tot_no_undo,
            "auto_precision": round(tot_acc / denom_all, 6) if denom_all else None,
            "by_area": area_out,
        }
    return out


async def history_report() -> dict:
    db_engine = engine()
    async with db_engine.connect() as conn, conn.begin():
        await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        async with AsyncSession(bind=conn) as s:
            journal = list(await s.scalars(select(TidyProposal).order_by(TidyProposal.id)))
            counts = Counter((p.kind, p.state, p.by, p.auto) for p in journal)
            open_props = [p for p in journal if p.state == "open"]
            valid_map = await kinds.holds_batch(s, open_props)
            open_cases = []
            text_cases = []
            for proposal in journal:
                if proposal.state == "open":
                    holds = valid_map.get(proposal.id, False)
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
                "temporal_replay": _temporal_split_summary(journal),
                "text_cases": text_cases,
            }
