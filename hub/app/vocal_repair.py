"""Cut/edit label helpers and repair of full-length tracks falsely truncated by earlier chorus jumps."""

from __future__ import annotations

import re
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.lyrics import archive
from app.mixes import embedder
from app.models.library import SongTrack, Track
from app.models.lyrics import Lyrics, LyricsVariant
from app.models.tidy import TidyProposal

TRUNCATED_DURATION_TOL_S = 8.0
SINGLE_MUTE_MIN_CONFIDENCE = 0.85
MULTI_MUTE_MIN_CONFIDENCE = 0.75
BLEEP_MIN_CONFIDENCE = 0.72
MIN_CENSOR_SPAN_MS = 160
MAX_CENSOR_SPAN_MS = 2500
OUTRO_GUARD_MS = 3000
_NON_CENSOR_WORDS = frozenset({
    "molly", "damn", "goddamn", "hell", "drugs", "drug", "codeine", "xanax", "percocet", "weed",
    "smoke", "drunk", "alcohol", "kill", "dead", "die", "gun", "blood", "sex", "sexy",
    "секс", "кайф", "дурь", "водка", "вино", "кровь", "смерть", "убить", "черт", "чёрт", "блин",
})
_CLEAN_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)
_INTENTIONAL_CUT_RE = re.compile(
    r"\b(?:cut|short(?:\s+ver(?:sion)?)?|tv\s*size|tv\s*ver(?:sion)?|radio\s*edit|single\s*edit"
    r"|edit|snippet|preview|intro|outro|interlude|skit|demo|teaser|excerpt|abridged|sped\s*up|tiktok)\b"
    r"|(?:обрез\w*|коротк\w*|укороч\w*|интро|аутро|сниппет|отрывок|фрагмент|радио[\s-]*верси\w*)",
    re.I,
)


def is_intentional_cut(title: str, version: str | None = None, label: str | None = None) -> bool:
    """True when the track's title, version tag, or song-version label already marks it as a cut/short/edit."""
    return any(bool(part and _INTENTIONAL_CUT_RE.search(part)) for part in (title, version, label))


def matches_catalog_duration(track: Track) -> bool:
    """True when the track's actual file duration agrees with its catalog duration within `±8 s` (full-length)."""
    cat = track.catalog if isinstance(track.catalog, dict) else {}
    cat_dur = cat.get("duration_s")
    if isinstance(cat_dur, (int, float)) and cat_dur > 0 and track.duration_s and track.duration_s > 0:
        return abs(float(track.duration_s) - float(cat_dur)) <= TRUNCATED_DURATION_TOL_S
    return False


def filter_censor_hits(
    hits: Sequence[embedder.VocalCensorHit],
    *,
    duration_ms: int | None = None,
    whisper_words: Sequence[embedder.VocalWord] = (),
) -> list[embedder.VocalCensorHit]:
    """Filter false-alarm vocal censor hits: non-profanity words, micro-glitches (<160 ms), long beat-drop silences
    (>2.5 s), final 3 s outro fades, low-confidence mute dips, and words Whisper clearly heard uncensored."""
    if not hits:
        return []
    kept: list[embedder.VocalCensorHit] = []
    for h in hits:
        word_norm = _CLEAN_WORD_RE.sub("", (h.word or "").casefold()).replace("ё", "е")
        if word_norm in _NON_CENSOR_WORDS:
            continue
        if 0 <= h.at_ms < 700 and h.kind == "mute":
            continue
        if duration_ms and duration_ms > 6000 and h.at_ms >= duration_ms - OUTRO_GUARD_MS:
            continue
        if h.end_ms and h.end_ms > h.at_ms:
            span = h.end_ms - h.at_ms
            if span < MIN_CENSOR_SPAN_MS or span > MAX_CENSOR_SPAN_MS:
                continue
        conf = float(h.confidence)
        if h.kind == "bleep":
            if conf < BLEEP_MIN_CONFIDENCE:
                continue
        elif conf < MULTI_MUTE_MIN_CONFIDENCE:
            continue
        if h.kind != "bleep" and len(word_norm) >= 3 and whisper_words:
            end_ref = h.end_ms if (h.end_ms and h.end_ms > h.at_ms) else (h.at_ms + 400)
            heard_uncensored = any(
                vw.end_ms >= h.at_ms - 600
                and vw.start_ms <= end_ref + 600
                and _CLEAN_WORD_RE.sub("", vw.w.casefold()).replace("ё", "е") == word_norm
                for vw in whisper_words
            )
            if heard_uncensored:
                continue
        kept.append(h)
    if len(kept) == 1 and kept[0].kind != "bleep" and float(kept[0].confidence) < SINGLE_MUTE_MIN_CONFIDENCE:
        return []
    return kept


def trim_where(start_n: int, end_n: int) -> str:
    if start_n > 0 and end_n > 0:
        return "начало и конец"
    if start_n > 0:
        return "начало"
    return "конец"


def trim_phrase(start_n: int, end_n: int) -> str:
    if start_n > 0 and end_n > 0:
        return "обрезаны начало и конец"
    if start_n > 0:
        return "обрезано начало"
    return "обрезан конец"


def fmt_clock(ms: int) -> str:
    sec = max(0, ms // 1000)
    return f"{sec // 60}:{sec % 60:02d}"


def words_to_lines(words: list[embedder.VocalWord]) -> list[dict[str, object]]:
    """Group Whisper word timestamps into readable karaoke lines (break on >= 1.2s pause or ~9 words)."""
    if not words:
        return []
    lines: list[dict[str, object]] = []
    buf: list[embedder.VocalWord] = []

    def flush() -> None:
        if not buf:
            return
        lines.append({
            "t": buf[0].start_ms,
            "text": " ".join(w.w for w in buf),
            "words": [
                {"t": w.start_ms, "end": w.end_ms, "text": f"{w.w} " if i < len(buf) - 1 else w.w}
                for i, w in enumerate(buf)
            ],
        })
        buf.clear()

    for w in words:
        if buf and (w.start_ms - buf[-1].end_ms >= 1200 or len(buf) >= 9):
            flush()
        buf.append(w)
    flush()
    return lines


async def repair_falsely_trimmed_karaoke(s: AsyncSession) -> tuple[int, int]:
    """Safely restore full parent lyrics on full-length tracks whose karaoke was falsely truncated by chorus jumps,
    and drop stale `truncated_audio` proposals on tracks whose duration matches the catalog (`±8 s`)."""
    repaired = 0
    rows = (await s.execute(
        select(Lyrics, LyricsVariant, Track)
        .join(LyricsVariant, LyricsVariant.id == Lyrics.variant_id)
        .join(Track, Track.id == Lyrics.track_id)
        .where(
            LyricsVariant.details["trimmed"].as_boolean().is_(True),
            LyricsVariant.parent_id.is_not(None),
            Lyrics.pinned.is_(False),
        )
    )).all()
    candidates = [(lyr, variant, track) for lyr, variant, track in rows if matches_catalog_duration(track)]
    if candidates:
        cand_tids = list({track.id for _, _, track in candidates})
        parent_ids = list({variant.parent_id for _, variant, _ in candidates if variant.parent_id is not None})
        labels: dict[int, str | None] = {}
        for start in range(0, len(cand_tids), 500):
            labels.update((await s.execute(
                select(SongTrack.track_id, SongTrack.label).where(SongTrack.track_id.in_(cand_tids[start : start + 500]))
            )).all())
        parents: dict[int, LyricsVariant] = {}
        for start in range(0, len(parent_ids), 500):
            for pv in await s.scalars(select(LyricsVariant).where(LyricsVariant.id.in_(parent_ids[start : start + 500]))):
                parents[pv.id] = pv
        for lyr, variant, track in candidates:
            if is_intentional_cut(track.title, track.version, labels.get(track.id)):
                continue
            parent = parents.get(variant.parent_id) if variant.parent_id is not None else None
            if parent is None or parent.track_id != track.id:
                continue
            archive.activate(lyr, parent)
            audit.record(
                s,
                "track",
                track.id,
                category="lyrics",
                kind="lyrics.repaired",
                diff={"variant_id": [variant.id, parent.id]},
                meta={"repaired_from_trimmed": True, "duration_s": track.duration_s},
                reason="Восстановлен полный текст караоке (ошибочная обрезка на полноразмерном треке)",
                actor_kind="rule",
                actor_label="Правило · Наведение порядка",
                ref_type="lyrics_variant",
                ref_id=parent.id,
            )
            repaired += 1
    dropped = 0
    trunc_rows = (await s.execute(
        select(TidyProposal, Track).join(Track, Track.id == TidyProposal.subject_id)
        .where(TidyProposal.kind == "truncated_audio", TidyProposal.state == "open")
    )).all()
    for prop, track in trunc_rows:
        if matches_catalog_duration(track):
            await s.delete(prop)
            dropped += 1
    if repaired or dropped:
        await s.flush()
    return repaired, dropped
