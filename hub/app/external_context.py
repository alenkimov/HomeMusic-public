"""External Track Context API (`GET /api/ext/v1/track-context`, scope `ext:audio`).

Combines stored lyrics (`Lyrics`), cached Russian translation (`LyricsTranslation`, zero on-demand LLM calls),
and Genius song story, annotations, sample/cover relations, and credits (`song_facts.get_song_facts`)
with zero listener side-effects and zero `Track` creation for ephemeral catalog references.
"""

from __future__ import annotations

import asyncio
import logging
import re

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import listen, social_share, song_facts
from app.catalog.models import STREAMING_CATALOGS, CatalogNotFound, split_ref
from app.catalog.track_records import catalog_track, remembered_track
from app.errors import EXTERNAL_ERRORS
from app.external_api import normalize_ref, parse_lib_track_id
from app.lyrics import service as lyrics_service
from app.lyrics import translate as lyrics_translate
from app.lyrics import translations as lyrics_translations
from app.models.library import Track
from app.models.lyrics import Lyrics, LyricsTranslation
from app.schema import Schema

log = logging.getLogger(__name__)

LYRICS_EXCERPT_MAX_CHARS = 1500
MAX_CONTEXT_ANNOTATIONS = 4
_CATALOG_META_TIMEOUT_S = 3.0
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_BAD_LOCAL_MODELS = ("gemma", "ollama")


class ExtTrackAnnotationOut(Schema):
    fragment: str
    body: str
    verified: bool = False
    votes: int = 0


class ExtTrackRelationOut(Schema):
    kind: str
    artist: str
    title: str


class ExtTrackContextOut(Schema):
    found: bool = False
    ref: str | None = None
    artist: str | None = None
    title: str | None = None
    lyrics_excerpt: str | None = None
    translation_ru_excerpt: str | None = None
    about_ru: str | None = None
    annotations: list[ExtTrackAnnotationOut] = []
    relations: list[ExtTrackRelationOut] = []
    release_date: str | None = None
    writers: list[str] = []
    producers: list[str] = []


def make_excerpt(raw: str | None, max_chars: int = LYRICS_EXCERPT_MAX_CHARS) -> str | None:
    if not raw:
        return None
    normalized = _MULTI_NEWLINE_RE.sub("\n\n", raw.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not normalized:
        return None
    if len(normalized) <= max_chars:
        return normalized
    limit = max(1, max_chars - 1)
    window = normalized[:limit]
    cut = window.rfind("\n")
    if cut < limit // 2:
        cut = window.rfind(" ")
    if cut >= limit // 3:
        window = window[:cut]
    return f"{window.rstrip()}…"


def _is_usable_cached_translation(row: LyricsTranslation) -> bool:
    if not row.lines_json or not any(str(x or "").strip() for x in row.lines_json):
        return False
    model_low = (row.model or "").strip().lower()
    if any(bad in model_low for bad in _BAD_LOCAL_MODELS):
        return False
    if lyrics_translations.is_clean_translation(row):
        return True
    if row.provider is None:
        return True
    if row.provider in ("llm", "llm_human") and model_low:
        return int(row.prompt_ver or 0) >= lyrics_translate.PROMPT_VERSION
    return False


def _format_translation_lines(row: LyricsTranslation, src_lines: list[str]) -> str:
    tr_lines = [str(x or "") for x in (row.lines_json or [])]
    if src_lines and len(src_lines) == len(tr_lines):
        edited = frozenset(i for i in (row.edited_json or []) if isinstance(i, int))
        tr_lines = lyrics_translate.strip_untranslated(src_lines, tr_lines, "ru", edited=edited)
    out_lines: list[str] = []
    for line in tr_lines:
        cleaned = line.strip()
        if cleaned:
            out_lines.append(cleaned)
        elif out_lines and out_lines[-1] != "":
            out_lines.append("")
    return "\n".join(out_lines).strip()


async def _read_stored_lyrics_and_ru_translation(
    s: AsyncSession,
    track_id: int,
) -> tuple[str | None, str | None]:
    lyr = await s.get(Lyrics, track_id)
    if lyr is None or lyr.kind == "none":
        return None, None
    lyrics_excerpt = make_excerpt(lyrics_service.text_of(lyr))
    src_lines = lyrics_translations.source_lines(lyr)

    picked: LyricsTranslation | None = None
    if src_lines:
        sig = lyrics_translations.sig_of(src_lines)
        exact = await s.get(LyricsTranslation, (track_id, "ru", sig))
        if exact is not None and _is_usable_cached_translation(exact):
            picked = exact

    if picked is None:
        rows = (
            await s.scalars(
                select(LyricsTranslation)
                .where(LyricsTranslation.track_id == track_id, LyricsTranslation.lang == "ru")
                .order_by(LyricsTranslation.updated_at.desc(), LyricsTranslation.created_at.desc())
            )
        ).all()
        clean_hits = [r for r in rows if lyrics_translations.is_clean_translation(r) and _is_usable_cached_translation(r)]
        picked = clean_hits[0] if clean_hits else next((r for r in rows if _is_usable_cached_translation(r)), None)

    if picked is None:
        return lyrics_excerpt, None
    return lyrics_excerpt, make_excerpt(_format_translation_lines(picked, src_lines))


async def _resolve_ephemeral_meta(
    s: AsyncSession,
    norm_ref: str,
    artist_in: str,
    title_in: str,
) -> tuple[str, str, bool]:
    if artist_in and title_in:
        return artist_in, title_in, False
    if (hit := await remembered_track(norm_ref)) is not None:
        return artist_in or hit.artist.strip(), title_in or hit.title.strip(), True
    try:
        src_prefix, _ = split_ref(norm_ref)
    except ValueError:
        return artist_in, title_in, False

    if src_prefix == "file":
        await s.commit()
        cand = await listen.file_candidate(norm_ref)
        if cand is not None:
            return artist_in or cand.artist.strip(), title_in or cand.title.strip(), True
        return artist_in, title_in, False

    if src_prefix in STREAMING_CATALOGS:
        await s.commit()
        try:
            async with asyncio.timeout(_CATALOG_META_TIMEOUT_S):
                fetched = await catalog_track(norm_ref)
            if fetched is not None:
                return artist_in or fetched.artist.strip(), title_in or fetched.title.strip(), True
        except (*EXTERNAL_ERRORS, CatalogNotFound, TimeoutError, ValueError, TypeError, KeyError) as exc:
            log.debug("external track-context: catalog lookup skipped for %s: %r", norm_ref, exc)
    return artist_in, title_in, False


async def build_track_context(
    s: AsyncSession,
    *,
    raw_ref: str | None = None,
    raw_artist: str | None = None,
    raw_title: str | None = None,
) -> ExtTrackContextOut:
    norm_ref = normalize_ref(raw_ref) if (raw_ref and raw_ref.strip()) else None
    artist_in = (raw_artist or "").strip()
    title_in = (raw_title or "").strip()
    if not norm_ref and not (artist_in and title_in):
        raise HTTPException(400, "Укажите ref трека или пару artist и title")

    track_id = parse_lib_track_id(norm_ref)
    nd_song_id = norm_ref[3:] if (norm_ref and norm_ref.startswith("nd:") and norm_ref[3:]) else None

    track: Track | None = await social_share.resolve_share_track(
        s,
        track_id=track_id,
        nd_song_id=nd_song_id,
        ref=norm_ref,
        artist=artist_in or None,
        title=title_in or None,
    )
    if track is not None and track.personal_only:
        track = None
        if not (artist_in and title_in):
            return ExtTrackContextOut(found=False, ref=norm_ref)

    lyrics_excerpt: str | None = None
    translation_ru_excerpt: str | None = None
    cat_found = False

    if track is not None:
        eff_artist = (track.artist or artist_in).strip()
        eff_title = (track.title or title_in).strip()
        out_ref = norm_ref or f"lib:{track.id}"
        lyrics_excerpt, translation_ru_excerpt = await _read_stored_lyrics_and_ru_translation(s, track.id)
    elif norm_ref:
        eff_artist, eff_title, cat_found = await _resolve_ephemeral_meta(s, norm_ref, artist_in, title_in)
        out_ref = norm_ref
    else:
        eff_artist, eff_title, out_ref = artist_in, title_in, None

    facts = song_facts.SongFactsResult(found=False)
    if eff_artist and eff_title:
        try:
            facts = await song_facts.get_song_facts(
                s,
                track_id=track.id if track is not None else None,
                artist=eff_artist,
                title=eff_title,
                force=False,
                forbid_personal_only=True,
            )
        except SQLAlchemyError as exc:
            await s.rollback()
            log.warning("external track-context: song_facts db error for %s - %s: %r", eff_artist, eff_title, exc)
        except (*EXTERNAL_ERRORS, TimeoutError, ValueError, TypeError, KeyError) as exc:
            log.warning("external track-context: song_facts failed for %s - %s: %r", eff_artist, eff_title, exc)

    found = bool(
        track is not None
        or cat_found
        or facts.found
        or lyrics_excerpt is not None
        or translation_ru_excerpt is not None
    )
    if not found:
        return ExtTrackContextOut(
            found=False,
            ref=out_ref,
            artist=eff_artist or None,
            title=eff_title or None,
        )

    ranked_annotations = sorted(facts.annotations, key=lambda a: (not a.verified, -a.votes))[:MAX_CONTEXT_ANNOTATIONS]
    return ExtTrackContextOut(
        found=True,
        ref=out_ref,
        artist=(eff_artist or facts.artist or None),
        title=(eff_title or facts.title or None),
        lyrics_excerpt=lyrics_excerpt,
        translation_ru_excerpt=translation_ru_excerpt,
        about_ru=facts.about if facts.found else None,
        annotations=[
            ExtTrackAnnotationOut(
                fragment=a.fragment,
                body=a.body,
                verified=a.verified,
                votes=a.votes,
            )
            for a in ranked_annotations
        ]
        if facts.found
        else [],
        relations=[
            ExtTrackRelationOut(
                kind=r.kind,
                artist=r.artist,
                title=r.title,
            )
            for r in facts.relations
        ]
        if facts.found
        else [],
        release_date=facts.release_date if facts.found else None,
        writers=list(facts.writers) if facts.found else [],
        producers=list(facts.producers) if facts.found else [],
    )
