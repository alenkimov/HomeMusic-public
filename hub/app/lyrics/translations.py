"""Translations of exact ordered lyrics, shared by variants with the same words and line breaks."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.lyrics import archive, service, translate
from app.models.base import utcnow
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsTranslation, LyricsVariant
from app.models.system import AppSetting

SETTINGS_KEY = "lyrics_translate"
DEFAULT_ORDER = ("llm",)

_locks: dict[tuple[int, str, str], asyncio.Lock] = {}


@dataclass
class Result:
    status: str  # ready / same (the song is in that language) / skipped (a language the listener reads) / none
    lang: str
    detected: str | None = None
    provider: str | None = None
    model: str | None = None
    lines: list[str] = field(default_factory=list)
    edited: list[int] = field(default_factory=list)


def source_lines(row: Lyrics | LyricsVariant | None) -> list[str]:
    """The text a translation goes line for line with: the timed lines, or the lines of a plain text."""
    if row is None or row.kind == "none":
        return []
    if row.lines_json:
        return [str(x.get("text") or "") for x in row.lines_json]
    return (row.plain or "").split("\n")


def sig_of(lines: list[str]) -> str:
    return hashlib.sha1("\n".join(lines).encode()).hexdigest()


def _clean(value: dict[str, Any] | None) -> dict[str, Any]:
    seen: set[str] = set()
    out = []
    for x in (value or {}).get("providers") or []:
        pid = x.get("id") if isinstance(x, dict) else None
        if pid in translate.PROVIDERS and pid not in seen:
            seen.add(pid)
            out.append({"id": pid, "on": bool(x.get("on", True))})
    out += [{"id": pid, "on": True} for pid in DEFAULT_ORDER if pid not in seen]
    return {"providers": out}


async def get_settings(s: AsyncSession) -> dict[str, Any]:
    row = await s.get(AppSetting, SETTINGS_KEY)
    return _clean(row.value_json if row else None)


async def save_settings(s: AsyncSession, value: dict[str, Any]) -> dict[str, Any]:
    clean = _clean(value)
    row = await s.get(AppSetting, SETTINGS_KEY)
    if row is None:
        s.add(AppSetting(key=SETTINGS_KEY, value_json=clean))
    else:
        row.value_json = clean
    return clean


def _result(row: LyricsTranslation, detected: str | None, src_lines: list[str] | None = None) -> Result:
    lines = list(row.lines_json or [])
    edited = list(row.edited_json or [])
    if src_lines is not None and len(src_lines) == len(lines):
        lines = translate.strip_untranslated(src_lines, lines, row.lang, edited=frozenset(edited))
    return Result(
        "ready", row.lang, detected, row.provider, row.model, lines, edited,
    )


def is_current(row: LyricsTranslation, model: str) -> bool:
    """True if `row` was produced by the active LLM `model` with the current prompt version."""
    return (
        row.provider == "llm"
        and bool(model)
        and row.model == model
        and int(row.prompt_ver or 0) >= translate.PROMPT_VERSION
    )


async def _variant(s: AsyncSession, track_id: int, variant_id: int) -> LyricsVariant:
    variant = await s.get(LyricsVariant, variant_id)
    if variant is None or variant.track_id != track_id:
        raise LookupError("Вариант текста не найден")
    return variant


async def _from_parent(s: AsyncSession, variant: LyricsVariant | None, lines: list[str], lang: str,
                       providers: list[str]) -> tuple[list[str], list[int], list[int], str] | None:
    if variant is None or variant.parent_id is None:
        return None
    parent = await s.get(LyricsVariant, variant.parent_id)
    before = source_lines(parent)
    base = await s.get(LyricsTranslation, (variant.track_id, lang, sig_of(before)))
    if base is None or base.provider not in providers or len(base.lines_json or []) != len(before):
        return None
    drop = set((variant.details or {}).get("patch", {}).get("drop", []))
    retained = [i for i in range(len(before)) if i not in drop]
    if len(retained) != len(lines):
        return None
    changed = [i for i, old in enumerate(retained) if lines[i] != before[old]]
    translated = [base.lines_json[old] for old in retained]
    edited = [i for i, old in enumerate(retained) if old in (base.edited_json or []) and i not in changed]
    return translated, edited, changed, base.provider


async def _revise(lines: list[str], translated: list[str], changed: list[int], lang: str, provider: str,
                  *, artist: str, title: str, detected: str | None) -> list[str]:
    spans: list[tuple[int, int]] = []
    for i in changed:
        start, end = max(0, i - 2), min(len(lines), i + 3)
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))
    for start, end in spans:
        context, _ = await translate.translate(lines[start:end], lang, [provider], artist=artist, title=title,
                                               source=detected)
        for i in changed:
            if start <= i < end:
                translated[i] = context[i - start]
    return translated


async def get(s: AsyncSession, track: Track, lang: str, *, skip: frozenset[str] = frozenset(), force: bool = False,
              provider: str | None = None, variant_id: int | None = None) -> Result:
    """The track's lyrics in `lang`: kept, or made now. `skip` — the languages the listener reads (a song in one of
    them is left alone); `force` — translate anyway; `provider` — make it again with this translator."""
    if variant_id is not None:
        lyrics = variant = await _variant(s, track.id, variant_id)
    else:
        lyrics = await service.ensure(s, track)
        variant = await archive.selected(s, lyrics)
    lines = source_lines(lyrics)
    if not any(x.strip() for x in lines):
        await s.commit()
        return Result("none", lang)
    sig = sig_of(lines)
    detected = translate.detect("\n".join(lines))
    track_id, artist, title = track.id, track.artist, track.title
    key = track_id, lang, sig
    kept = await s.get(LyricsTranslation, key)
    if kept is not None and provider is None:
        return _result(kept, detected, lines)
    if not force and provider is None:
        if detected == lang:
            return Result("same", lang, detected)
        if detected in skip:
            return Result("skipped", lang, detected)
    providers = [provider] if provider else [x["id"] for x in (await get_settings(s))["providers"] if x["on"]]
    previous = await _from_parent(s, variant, lines, lang, providers) if provider is None else None
    await s.commit()  # nothing of the database is held while a translator thinks

    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        kept = await s.get(LyricsTranslation, key, populate_existing=True)
        if kept is not None and provider is None:
            return _result(kept, detected, lines)
        await s.commit()
        artist = artist.split(",")[0].strip()
        edited = []
        if previous:
            base, edited, changed, by = previous
            try:
                got = await _revise(lines, base, changed, lang, by, artist=artist, title=title, detected=detected)
            except translate.TranslateError:
                got, by = await translate.translate(lines, lang, providers, artist=artist, title=title, source=detected)
                for i in edited:
                    got[i] = base[i]
        else:
            got, by = await translate.translate(lines, lang, providers, artist=artist, title=title, source=detected)
        used_model = translate.active_model() or None if by == "llm" else None
        pver = translate.PROMPT_VERSION if by == "llm" else 1
        if kept is None:
            stmt = insert(LyricsTranslation).values(
                track_id=track_id, lang=lang, source_sig=sig,
                provider=by, model=used_model, prompt_ver=pver,
                lines_json=got, edited_json=edited,
            )
            await s.execute(stmt.on_conflict_do_nothing())
        kept = await s.get_one(LyricsTranslation, key, populate_existing=True, with_for_update=True)
        if provider is not None:
            old = list(kept.lines_json or [])
            for i in kept.edited_json or []:
                if 0 <= i < min(len(got), len(old)):
                    got[i] = old[i]
            kept.provider, kept.model, kept.prompt_ver = by, used_model, pver
            kept.lines_json, kept.updated_at = got, utcnow()
        await s.commit()
        return _result(kept, detected, lines)


async def edit(s: AsyncSession, track_id: int, lang: str, index: int, text: str, *, variant_id: int | None = None) -> Result:
    """A line corrected by hand."""
    lyrics = await _variant(s, track_id, variant_id) if variant_id is not None else await s.get(Lyrics, track_id)
    row = await s.get(LyricsTranslation, (track_id, lang, sig_of(source_lines(lyrics))), with_for_update=True)
    if row is None or not 0 <= index < len(row.lines_json or []):
        raise LookupError("Такой строки в переводе нет")
    lines = list(row.lines_json)
    lines[index] = text.strip()
    row.lines_json = lines
    row.edited_json = sorted({*(row.edited_json or []), index})
    row.updated_at = utcnow()
    await s.commit()
    return _result(row, None)
