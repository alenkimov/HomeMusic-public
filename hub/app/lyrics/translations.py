"""Translations of exact ordered lyrics, shared by variants with the same words and line breaks."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import EXTERNAL_ERRORS
from app.lyrics import archive, human_translate, service, translate
from app.models.base import utcnow
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsTranslation, LyricsVariant
from app.models.system import AppSetting

log = logging.getLogger(__name__)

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
    return [str(x) for x in (row.plain or "").split("\n")]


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


def is_fresh(row: LyricsTranslation, model: str = "") -> bool:
    """True if `row` is a human-sourced translation or a current-prompt LLM translation (cloud or local)."""
    if row.provider in human_translate.HUMAN_PROVIDERS:
        return True
    if row.provider != "llm" or int(row.prompt_ver or 0) < translate.PROMPT_VERSION:
        return False
    return bool(row.model) or row.model == (model or None)


async def _variant(s: AsyncSession, track_id: int, variant_id: int) -> LyricsVariant:
    variant = await s.get(LyricsVariant, variant_id)
    if variant is None or variant.track_id != track_id:
        raise LookupError("Вариант текста не найден")
    return variant


async def _from_parent(
    s: AsyncSession,
    variant: LyricsVariant | None,
    lines: list[str],
    lang: str,
    providers: list[str],
    active_model: str,
) -> tuple[list[str], list[int], list[int]] | None:
    if variant is None or variant.parent_id is None:
        return None
    parent = await s.get(LyricsVariant, variant.parent_id)
    before = source_lines(parent)
    base = await s.get(LyricsTranslation, (variant.track_id, lang, sig_of(before)))
    allowed = {*providers, *human_translate.HUMAN_PROVIDERS}
    if base is None or base.provider not in allowed or not is_fresh(base, active_model):
        return None
    if len(base.lines_json or []) != len(before):
        return None
    drop = set((variant.details or {}).get("patch", {}).get("drop", []))
    retained = [i for i in range(len(before)) if i not in drop]
    if len(retained) != len(lines):
        return None
    base_lines = base.lines_json or []
    changed = [i for i, old in enumerate(retained) if lines[i] != before[old]]
    translated = [base_lines[old] for old in retained]
    edited = [i for i, old in enumerate(retained) if old in (base.edited_json or []) and i not in changed]
    return translated, edited, changed


async def _revise(
    lines: list[str],
    translated: list[str],
    changed: list[int],
    lang: str,
    *,
    artist: str,
    title: str,
    detected: str | None,
    prefer_cloud: bool,
) -> tuple[list[str], str]:
    spans: list[tuple[int, int]] = []
    for i in changed:
        start, end = max(0, i - 2), min(len(lines), i + 3)
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))
    used_model = ""
    for start, end in spans:
        context, _, used_model = await translate.translate_with_model(
            lines[start:end],
            lang,
            ["llm"],
            artist=artist,
            title=title,
            source=detected,
            prefer_cloud=prefer_cloud,
        )
        for i in changed:
            if start <= i < end:
                translated[i] = context[i - start]
    return translated, used_model


async def _generate(
    lines: list[str],
    lang: str,
    *,
    artist: str,
    title: str,
    detected: str | None,
    provider: str | None,
    providers: list[str],
    previous: tuple[list[str], list[int], list[int]] | None,
    use_cloud: bool,
) -> tuple[list[str], str, str, list[int]]:
    edited: list[int] = []
    if previous is not None:
        base, edited, changed = previous
        try:
            got, used_model = await _revise(
                lines, base, changed, lang, artist=artist, title=title, detected=detected, prefer_cloud=use_cloud,
            )
            return got, "llm", used_model, edited
        except translate.TranslateError:
            got, by, used_model = await translate.translate_with_model(
                lines, lang, providers, artist=artist, title=title, source=detected, prefer_cloud=use_cloud,
            )
            for i in edited:
                got[i] = base[i]
            return got, by, used_model, edited

    if provider is None:
        human = await human_translate.find_human_translation(
            lines, lang, artist=artist, title=title, prefer_cloud_llm=use_cloud,
        )
        if human is not None:
            got, by, model_tag = human
            return got, by, model_tag, edited

    got, by, used_model = await translate.translate_with_model(
        lines, lang, providers, artist=artist, title=title, source=detected, prefer_cloud=use_cloud,
    )
    return got, by, used_model, edited


async def _save_and_clean_orphans(
    s: AsyncSession,
    *,
    track_id: int,
    lang: str,
    sig: str,
    by: str,
    used_model: str | None,
    prompt_ver: int,
    got: list[str],
    edited: list[int],
    replace_existing: bool,
    clean_orphans: bool,
) -> LyricsTranslation:
    key = (track_id, lang, sig)
    stmt = insert(LyricsTranslation).values(
        track_id=track_id,
        lang=lang,
        source_sig=sig,
        provider=by,
        model=used_model,
        prompt_ver=prompt_ver,
        lines_json=got,
        edited_json=edited,
    )
    await s.execute(stmt.on_conflict_do_nothing())
    kept = await s.get_one(LyricsTranslation, key, populate_existing=True, with_for_update=True)
    if replace_existing:
        old = list(kept.lines_json or [])
        merged = list(got)
        for i in kept.edited_json or []:
            if isinstance(i, int) and 0 <= i < min(len(merged), len(old)):
                merged[i] = old[i]
        kept.provider = by
        kept.model = used_model
        kept.prompt_ver = prompt_ver
        kept.lines_json = merged
        kept.updated_at = utcnow()
    if clean_orphans:
        active_lyr = await s.get(Lyrics, track_id)
        variants = (await s.scalars(select(LyricsVariant).where(LyricsVariant.track_id == track_id))).all()
        variants_and_lyrics: list[Lyrics | LyricsVariant] = [
            *(v for v in variants if v.kind != "none"),
            *((active_lyr,) if active_lyr is not None and active_lyr.kind != "none" else ()),
        ]
        keep_sigs = {sig, *(sig_of(source_lines(v)) for v in variants_and_lyrics)}
        await s.execute(
            delete(LyricsTranslation).where(
                LyricsTranslation.track_id == track_id,
                LyricsTranslation.lang == lang,
                LyricsTranslation.source_sig != sig,
                ~LyricsTranslation.source_sig.in_(keep_sigs),
                or_(LyricsTranslation.edited_json.is_(None), LyricsTranslation.edited_json == []),
            )
        )
    await s.commit()
    return kept


async def save_human_exact(
    s: AsyncSession,
    track_id: int,
    lang: str,
    lines: list[str],
    got: list[str],
    provider: str,
    model_tag: str,
) -> Result:
    """Persist a deterministic zero-LLM human translation, preserving hand edits and pruning unedited orphans."""
    sig = sig_of(lines)
    detected = translate.detect("\n".join(lines))
    kept = await _save_and_clean_orphans(
        s,
        track_id=track_id,
        lang=lang,
        sig=sig,
        by=provider,
        used_model=model_tag or None,
        prompt_ver=translate.PROMPT_VERSION,
        got=got,
        edited=[],
        replace_existing=True,
        clean_orphans=True,
    )
    return _result(kept, detected, lines)


async def get(
    s: AsyncSession,
    track: Track,
    lang: str,
    *,
    skip: frozenset[str] = frozenset(),
    force: bool = False,
    provider: str | None = None,
    variant_id: int | None = None,
    prefer_cloud: bool = True,
    background: bool = False,
) -> Result:
    """The track's lyrics in `lang`: kept, upgraded, or made now.

    Interactive calls (`background=False`) prefer fast cloud LLM when configured and automatically upgrade stale
    pre-v3 rows while serving the previous row gracefully if upgrading fails offline. Background calls never hit
    the cloud LLM.
    """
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
    key = (track_id, lang, sig)
    active_model = translate.active_model()
    use_cloud = prefer_cloud and not background

    kept = await s.get(LyricsTranslation, key)
    stale_fallback: Result | None = None
    if kept is not None and provider is None and not force:
        if is_fresh(kept, active_model) or background:
            return _result(kept, detected, lines)
        stale_fallback = _result(kept, detected, lines)
    if kept is None and not force and provider is None:
        if detected == lang:
            return Result("same", lang, detected)
        if detected in skip:
            return Result("skipped", lang, detected)

    providers = [provider] if provider else [x["id"] for x in (await get_settings(s))["providers"] if x["on"]]
    upgrading_stale = kept is not None and not is_fresh(kept, active_model)
    previous = (
        await _from_parent(s, variant, lines, lang, providers, active_model)
        if provider is None and not upgrading_stale
        else None
    )
    await s.commit()  # nothing of the database is held while a translator thinks

    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        kept = await s.get(LyricsTranslation, key, populate_existing=True)
        if kept is not None and provider is None and not force:
            if is_fresh(kept, active_model) or background:
                return _result(kept, detected, lines)
            stale_fallback = _result(kept, detected, lines)
        await s.commit()

        artist_primary = artist.split(",")[0].strip()
        try:
            got, by, used_model, edited = await _generate(
                lines,
                lang,
                artist=artist_primary,
                title=title,
                detected=detected,
                provider=provider,
                providers=providers,
                previous=previous,
                use_cloud=use_cloud,
            )
        except (translate.TranslateError, *EXTERNAL_ERRORS) as e:
            if stale_fallback is not None:
                log.warning("lyrics: upgrade failed for track %d (%s), serving cached row: %s", track_id, lang, e)
                return stale_fallback
            raise

        kept = await _save_and_clean_orphans(
            s,
            track_id=track_id,
            lang=lang,
            sig=sig,
            by=by,
            used_model=used_model or None,
            prompt_ver=translate.PROMPT_VERSION,
            got=got,
            edited=edited,
            replace_existing=True,
            clean_orphans=variant_id is None,
        )
        return _result(kept, detected, lines)


async def edit(s: AsyncSession, track_id: int, lang: str, index: int, text: str, *, variant_id: int | None = None) -> Result:
    """A line corrected by hand."""
    lyrics = await _variant(s, track_id, variant_id) if variant_id is not None else await s.get(Lyrics, track_id)
    row = await s.get(LyricsTranslation, (track_id, lang, sig_of(source_lines(lyrics))), with_for_update=True)
    if row is None or not 0 <= index < len(row.lines_json or []):
        raise LookupError("Такой строки в переводе нет")
    lines = list(row.lines_json or [])
    lines[index] = text.strip()
    row.lines_json = lines
    row.edited_json = sorted({*(row.edited_json or []), index})
    row.updated_at = utcnow()
    await s.commit()
    return _result(row, None)
