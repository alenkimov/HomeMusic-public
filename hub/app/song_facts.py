"""Genius song facts, creation stories, samples, credits, and verified annotations with Russian translation."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import urllib.parse
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import httpx
import openai
from rapidfuzz import fuzz
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import llm as ai_llm
from app.catalog import track_records
from app.config import Settings, get_settings
from app.errors import EXTERNAL_ERRORS
from app.identity.recordings import SAME_RECORDING_S, Recording, compare
from app.lyrics.service import track_of
from app.matching.normalize import normalize_artist, normalize_title
from app.models.base import utcnow
from app.models.enrichment import SongFactsCache
from app.models.library import Track
from app.net import RateLimiter, make_client

log = logging.getLogger(__name__)

FOUND_TTL = timedelta(days=180)
EMPTY_TTL = timedelta(days=14)

GENIUS_SEARCH_URL = "https://genius.com/api/search/song"
GENIUS_SONG_URL = "https://genius.com/api/songs/{song_id}"
GENIUS_REFERENTS_URL = "https://genius.com/api/referents"

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
}

_GENIUS_LIMITER = RateLimiter(1.0)
_SKIP_ARTISTS = (
    "genius romanizations",
    "genius translations",
    "genius english translations",
    "genius russian translations",
)
_PAREN_RE = re.compile(r"\s*\([^)]*\)")
_ARTIST_SPLIT_RE = re.compile(r"(?:,|&|\band\b|\bft\.?\b|\bfeat\.?\b|\bx\b)", re.IGNORECASE)
_MULTI_BLANK_RE = re.compile(r"\n{3,}")
_NON_RU_CYRILLIC_RE = re.compile(r"[іїєґўәңғүұқөһ]", re.IGNORECASE)
_REL_TYPES = frozenset(("samples", "interpolates", "cover_of"))

CYRILLIC_SHARE_THRESHOLD = 0.55
MIN_ABOUT_ALPHA_CHARS = 20
MAX_FRAGMENT_CHARS = 320
MIN_ANNOTATION_BODY_CHARS = 25
MAX_ANNOTATION_BODY_CHARS = 850
MAX_ANNOTATIONS = 3
MAX_RELATIONS = 6
MAX_CREDITS = 4
MIN_COMMUNITY_VOTES = 3
TRANSLATION_TIMEOUT_CAP_S = 22.0
CLOUD_DEAD_COOLDOWN_S = 1800.0

_TRANSLATE_SYSTEM = (
    "You are a Russian music journalist and literary editor.\n"
    "Translate the Genius song background (`about`) and lyric annotation explanations (`annotations`) "
    "into natural, engaging, idiomatic Russian.\n"
    "Rules:\n"
    "- always use proper Russian letter «ё» where it belongs;\n"
    "- preserve artist quotes, slang/wordplay explanations, album/song titles, and proper names clearly "
    "(keep key quoted English phrases in quotes when explaining a pun or double meaning);\n"
    "- preserve raw honesty, humor, and profanity from artist quotes without sanitizing them;\n"
    "- return `annotations` as a JSON array of the exact same length and order as the input annotations, "
    "translating each explanation `body` (do NOT include or translate the lyric `fragment` itself);\n"
    "- if the input `about` is empty, return `\"\"` for `about`."
)

_TRANSLATE_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "about": {
            "type": "string",
            "description": "Natural Russian translation of the song's About section, or empty string if empty.",
        },
        "annotations": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Russian translations of each annotation explanation body, in exact input order.",
        },
    },
    "required": ["about", "annotations"],
}


@dataclass(slots=True)
class _KeyLock:
    lock: asyncio.Lock
    refs: int = 0


_LOCKS: dict[str, _KeyLock] = {}
_TRANSLATE_FAIL_UNTIL: dict[str, float] = {}
_DEAD_LLM_UNTIL: dict[tuple[str, str], float] = {}


def make_lookup_key(artist: str, title: str) -> str:
    """Build normalized `SongFactsCache.lookup_key` or empty string if either side is empty."""
    primary = artist.split(",")[0].strip() or artist
    na, nt = normalize_artist(primary).text, normalize_title(title).text
    return f"genius:{na}|{nt}"[:256] if na and nt else ""


def sanitize_http_url(value: object, *, max_len: int = 512) -> str | None:
    """Allow only `http`/`https` URLs with a non-empty network location."""
    s = _as_str(value)
    if not s:
        return None
    try:
        parts = urllib.parse.urlsplit(s)
    except ValueError:
        return None
    return s[:max_len] if parts.scheme in ("http", "https") and bool(parts.netloc) else None


def _record_translate_fail(lookup_key: str) -> None:
    if len(_TRANSLATE_FAIL_UNTIL) >= 2048:
        _TRANSLATE_FAIL_UNTIL.clear()
    _TRANSLATE_FAIL_UNTIL[lookup_key] = time.monotonic() + 900.0


@asynccontextmanager
async def _key_lock(key: str) -> AsyncGenerator[None]:
    entry = _LOCKS.get(key)
    if entry is None:
        entry = _KeyLock(asyncio.Lock())
        _LOCKS[key] = entry
    entry.refs += 1
    try:
        async with entry.lock:
            yield
    finally:
        entry.refs -= 1
        if entry.refs == 0 and _LOCKS.get(key) is entry:
            _LOCKS.pop(key, None)


@dataclass(frozen=True, slots=True)
class SongFactAnnotation:
    fragment: str
    body: str
    verified: bool = False
    author: str | None = None
    votes: int = 0


@dataclass(frozen=True, slots=True)
class SongFactRelation:
    kind: str
    title: str
    artist: str
    url: str | None = None


@dataclass(frozen=True, slots=True)
class SongFactsResult:
    found: bool = False
    genius_url: str | None = None
    title: str | None = None
    artist: str | None = None
    about: str | None = None
    annotations: list[SongFactAnnotation] = field(default_factory=list)
    relations: list[SongFactRelation] = field(default_factory=list)
    sampled_in_count: int = 0
    producers: list[str] = field(default_factory=list)
    writers: list[str] = field(default_factory=list)
    recording_location: str | None = None
    release_date: str | None = None
    language: str | None = None
    translated: bool = False


@dataclass(frozen=True, slots=True)
class _FetchedFacts:
    genius_song_id: int | None
    genius_url: str | None
    source_lang: str | None
    has_facts: bool
    payload: dict[str, object]


def _as_str(value: object) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _as_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return 0
    return 0


def _as_str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        s = _as_str(item)
        if s:
            out.append(s)
    return out


def _clean_text(text: str) -> str:
    return _MULTI_BLANK_RE.sub("\n\n", text.replace("\r\n", "\n")).strip()


def _trim_clean(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    chunk = text[:limit]
    nl = chunk.rfind("\n")
    if nl >= int(limit * 0.5):
        return chunk[:nl].rstrip() + "…"
    ws = chunk.rfind(" ")
    if ws >= int(limit * 0.5):
        return chunk[:ws].rstrip() + "…"
    return chunk[: limit - 1].rstrip() + "…"


def _trim_sentence(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    chunk = text[:limit]
    min_pos = int(limit * 0.5)
    best_end = -1
    for i in range(len(chunk) - 1, min_pos - 1, -1):
        if chunk[i] in ".!?…" and (i + 1 == len(chunk) or chunk[i + 1].isspace()):
            best_end = i + 1
            break
    if best_end != -1:
        return chunk[:best_end].rstrip()
    return _trim_clean(text, limit)


def _cyrillic_share(text: str) -> float:
    alpha = 0
    cyr = 0
    for ch in text:
        if ch.isalpha():
            alpha += 1
            if "\u0400" <= ch <= "\u04ff":
                cyr += 1
    return cyr / alpha if alpha else 0.0


def _matches_genius_hit(artist: str, title: str, hit: dict[str, object]) -> bool:
    """Strictly verify that a Genius search result corresponds to `(artist, title)`."""
    hit_title = _as_str(hit.get("title") or hit.get("title_with_featured")) or ""
    primary = hit.get("primary_artist")
    primary_name = _as_str(primary.get("name")) if isinstance(primary, dict) else None
    artist_str = _as_str(hit.get("artist_names")) or primary_name or ""
    if not hit_title or not artist_str:
        return False
    if artist_str.casefold() in _SKIP_ARTISTS or (primary_name and primary_name.casefold() in _SKIP_ARTISTS):
        return False

    # Genius appends English translations/transliterations in parens: "КИНО (KINO)", "Группа крови (Blood Type)".
    clean_title = _PAREN_RE.sub("", hit_title).strip() or hit_title
    artists_raw = [a.strip() for a in _ARTIST_SPLIT_RE.split(artist_str) if a.strip()]
    artists = list(dict.fromkeys([*artists_raw, *(_PAREN_RE.sub("", a).strip() for a in artists_raw if "(" in a)]))

    evidence = compare(
        Recording(title, (artist,)),
        Recording(clean_title, tuple(artists or [artist_str])),
        tolerance=SAME_RECORDING_S,
    )
    want_versioned = bool(normalize_title(title).version)
    if evidence.conflicts or (want_versioned and not evidence.title_matches):
        return False

    if max(
        fuzz.token_set_ratio(title.casefold(), hit_title.casefold()),
        fuzz.token_set_ratio(title.casefold(), clean_title.casefold()),
    ) < 85:
        return False

    want = normalize_artist(artist)
    for cand in [artist_str, _PAREN_RE.sub("", artist_str).strip(), *artists]:
        if not cand:
            continue
        got = normalize_artist(cand)
        if fuzz.ratio(want.text, got.text) >= 80 or (
            want.latin and got.latin and fuzz.ratio(want.latin, got.latin) >= 80
        ):
            return True
    return False


def _parse_about(song: dict[str, object]) -> str:
    desc = song.get("description")
    raw = _clean_text(str(desc.get("plain") or "")) if isinstance(desc, dict) else ""
    if not raw or raw in ("?", "…", "..."):
        return ""
    if sum(1 for ch in raw if ch.isalpha()) < MIN_ABOUT_ALPHA_CHARS:
        return ""
    return raw


def _parse_annotations(
    song: dict[str, object],
    referents: list[object],
    *,
    song_artist: str,
) -> list[dict[str, object]]:
    verified_ids: set[int] = set()
    verified_names: dict[int, str] = {}
    raw_verified = song.get("verified_annotations_by")
    if isinstance(raw_verified, list):
        for item in raw_verified:
            if not isinstance(item, dict):
                continue
            uid_raw = item.get("id")
            if uid_raw is not None and str(uid_raw).isdigit():
                uid = int(str(uid_raw))
                verified_ids.add(uid)
                name = _as_str(item.get("name"))
                if name:
                    verified_names[uid] = name

    collected: list[dict[str, object]] = []
    for ref_item in referents:
        if not isinstance(ref_item, dict):
            continue
        if ref_item.get("is_description") or ref_item.get("is_image"):
            continue
        fragment = _clean_text(str(ref_item.get("fragment") or ""))
        if not fragment:
            continue
        if len(fragment) > MAX_FRAGMENT_CHARS:
            fragment = _trim_clean(fragment, MAX_FRAGMENT_CHARS)

        anns = ref_item.get("annotations")
        if not isinstance(anns, list) or not anns or not isinstance(anns[0], dict):
            continue
        ann = anns[0]
        body_obj = ann.get("body")
        body = _clean_text(str(body_obj.get("plain") or "")) if isinstance(body_obj, dict) else ""
        if len(body) < MIN_ANNOTATION_BODY_CHARS or body in ("?", "…", "..."):
            continue
        body = _trim_sentence(body, MAX_ANNOTATION_BODY_CHARS)

        verified_by_id = False
        matched_author: str | None = None
        first_author: str | None = None
        raw_authors = ann.get("authors")
        if isinstance(raw_authors, list):
            for au in raw_authors:
                if not isinstance(au, dict):
                    continue
                user_obj = au.get("user")
                if not isinstance(user_obj, dict):
                    continue
                u_name = _as_str(user_obj.get("name"))
                if first_author is None and u_name:
                    first_author = u_name
                uid_raw = user_obj.get("id")
                if uid_raw is not None and str(uid_raw).isdigit():
                    uid = int(str(uid_raw))
                    if uid in verified_ids:
                        verified_by_id = True
                        if matched_author is None:
                            matched_author = u_name or verified_names.get(uid)

        cosigned_raw = ann.get("cosigned_by")
        cosigned = isinstance(cosigned_raw, list) and len(cosigned_raw) > 0
        # Never trust user.role_for_display alone: another verified artist commenting on this song is not its author.
        verified = bool(ann.get("verified")) or cosigned or verified_by_id
        votes = _as_int(ann.get("votes_total"))
        if not verified and votes < MIN_COMMUNITY_VOTES:
            continue

        author: str | None = None
        if verified:
            cosigned_name = (
                next(
                    (n for c in cosigned_raw if isinstance(c, dict) and (n := _as_str(c.get("name")))),
                    None,
                )
                if isinstance(cosigned_raw, list)
                else None
            )
            author = matched_author or first_author or cosigned_name or (song_artist if ann.get("verified") else None)

        collected.append({
            "fragment": fragment, "body": body, "verified": verified, "author": author, "votes": votes,
        })

    collected.sort(key=lambda item: (bool(item["verified"]), _as_int(item["votes"])), reverse=True)
    return collected[:MAX_ANNOTATIONS]


def _parse_relations(song: dict[str, object]) -> tuple[list[dict[str, object]], int]:
    relations: list[dict[str, object]] = []
    sampled_in_count = 0
    raw_rels = song.get("song_relationships")
    if not isinstance(raw_rels, list):
        return relations, sampled_in_count
    for rel in raw_rels:
        if not isinstance(rel, dict):
            continue
        rel_type = _as_str(rel.get("relationship_type") or rel.get("type")) or ""
        songs = rel.get("songs")
        if not isinstance(songs, list):
            continue
        if rel_type == "sampled_in":
            sampled_in_count += sum(1 for rs in songs if isinstance(rs, dict))
            continue
        if rel_type not in _REL_TYPES:
            continue
        for rs in songs:
            if len(relations) >= MAX_RELATIONS:
                break
            if not isinstance(rs, dict):
                continue
            r_title = _as_str(rs.get("title"))
            if not r_title:
                continue
            r_primary = rs.get("primary_artist")
            r_primary_name = _as_str(r_primary.get("name")) if isinstance(r_primary, dict) else None
            r_artist = _as_str(rs.get("artist_names")) or r_primary_name or ""
            r_url = sanitize_http_url(rs.get("url"))
            relations.append({"kind": rel_type, "title": r_title, "artist": r_artist, "url": r_url})
    return relations, sampled_in_count


def _parse_credits(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        name = _as_str(item.get("name"))
        if name and name not in out:
            out.append(name)
            if len(out) >= MAX_CREDITS:
                break
    return out


def _parse_youtube_url(song: dict[str, object]) -> str | None:
    if direct := sanitize_http_url(song.get("youtube_url")):
        return direct
    media = song.get("media")
    if isinstance(media, list):
        for m in media:
            if isinstance(m, dict) and m.get("provider") == "youtube":
                if url := sanitize_http_url(m.get("url")):
                    return url
    return None


def _build_payload(
    song: dict[str, object],
    referents: list[object],
    *,
    fallback_artist: str,
    fallback_title: str,
) -> tuple[dict[str, object], str, bool]:
    primary = song.get("primary_artist")
    primary_name = _as_str(primary.get("name")) if isinstance(primary, dict) else None
    song_artist = _as_str(song.get("artist_names")) or primary_name or fallback_artist
    song_title = _as_str(song.get("title")) or fallback_title

    about = _parse_about(song)
    annotations = _parse_annotations(song, referents, song_artist=song_artist)
    relations, sampled_in_count = _parse_relations(song)
    producers = _parse_credits(song.get("producer_artists"))
    writers = _parse_credits(song.get("writer_artists"))
    recording_location = _as_str(song.get("recording_location"))
    release_date = _as_str(song.get("release_date_for_display"))
    youtube_url = _parse_youtube_url(song)

    has_facts = bool(about or annotations or relations or recording_location or producers)

    combined_text = f"{about} {' '.join(str(a['body']) for a in annotations)}".strip()
    raw_lang = (_as_str(song.get("language")) or "").casefold() or None
    is_ru_cyr = (
        raw_lang in (None, "", "en")
        and _cyrillic_share(combined_text) >= CYRILLIC_SHARE_THRESHOLD
        and not _NON_RU_CYRILLIC_RE.search(combined_text)
    )
    source_lang = "ru" if (raw_lang == "ru" or is_ru_cyr) else (raw_lang or "en")

    payload: dict[str, object] = {
        "title": song_title, "artist": song_artist, "about": about, "annotations": annotations,
        "relations": relations, "sampled_in_count": sampled_in_count, "producers": producers,
        "writers": writers, "recording_location": recording_location, "release_date": release_date,
        "youtube_url": youtube_url,
    }
    return payload, source_lang, has_facts


async def _genius_get_json(client: httpx.AsyncClient, url: str, *, params: dict[str, str | int]) -> tuple[int, dict[str, object] | None]:
    await _GENIUS_LIMITER.wait()
    r = await client.get(url, params=params)
    if r.status_code != 200:
        return r.status_code, None
    data = r.json()
    return 200, data if isinstance(data, dict) else None


async def _fetch_genius_facts(artist: str, title: str) -> _FetchedFacts | None:
    """Fetch and parse song facts from Genius (`http2=False` required to bypass Cloudflare 403).

    Returns `None` on transient upstream/network errors so callers do not poison the negative cache.
    """
    query = " ".join(f"{artist} {title}".split())
    if not query:
        return _FetchedFacts(None, None, None, False, {})

    try:
        # http2=False is mandatory: genius.com Cloudflare blocks Python httpx HTTP/2 with 403.
        async with make_client(headers=BROWSER_HEADERS, timeout=18, http2=False) as client:
            status, search_data = await _genius_get_json(
                client, GENIUS_SEARCH_URL, params={"per_page": 5, "q": query}
            )
            if status == 404:
                return _FetchedFacts(None, None, None, False, {})
            if status != 200 or search_data is None:
                log.warning("genius search HTTP %s for %s - %s", status, artist, title)
                return None

            resp_obj = search_data.get("response")
            sections = resp_obj.get("sections") if isinstance(resp_obj, dict) else None
            hits = [
                h["result"]
                for sec in (sections if isinstance(sections, list) else [])
                if isinstance(sec, dict)
                for h in (sec.get("hits") if isinstance(sec.get("hits"), list) else [])
                if isinstance(h, dict) and h.get("type") == "song" and isinstance(h.get("result"), dict)
            ]
            picked = next((h for h in hits if _matches_genius_hit(artist, title, h)), None)
            if picked is None:
                return _FetchedFacts(None, None, None, False, {})

            song_id = _as_int(picked.get("id"))
            if song_id <= 0:
                return _FetchedFacts(None, None, None, False, {})

            song_status, song_data = await _genius_get_json(
                client, GENIUS_SONG_URL.format(song_id=song_id), params={"text_format": "plain"}
            )
            picked_url = sanitize_http_url(picked.get("url"))
            if song_status == 404:
                return _FetchedFacts(song_id, picked_url, None, False, {})
            if song_status != 200 or song_data is None:
                log.warning("genius song %s HTTP %s", song_id, song_status)
                return None

            song_resp = song_data.get("response")
            song = song_resp.get("song") if isinstance(song_resp, dict) else None
            if not isinstance(song, dict):
                return _FetchedFacts(song_id, picked_url, None, False, {})

            referents: list[object] = []
            ref_failed = False
            try:
                ref_status, ref_data = await _genius_get_json(
                    client, GENIUS_REFERENTS_URL, params={"song_id": song_id, "text_format": "plain", "per_page": 40}
                )
                if ref_status == 200 and ref_data is not None:
                    ref_resp = ref_data.get("response")
                    raw_refs = ref_resp.get("referents") if isinstance(ref_resp, dict) else None
                    if isinstance(raw_refs, list):
                        referents = raw_refs
                elif ref_status != 404:
                    ref_failed = True
                    log.warning("genius referents %s HTTP %s", song_id, ref_status)
            except (*EXTERNAL_ERRORS, ValueError, KeyError) as exc:
                ref_failed = True
                log.warning("genius referents %s failed: %r", song_id, exc)

            payload, source_lang, has_facts = _build_payload(song, referents, fallback_artist=artist, fallback_title=title)
            if not has_facts and ref_failed:
                return None

            genius_url = sanitize_http_url(song.get("url")) or picked_url
            return _FetchedFacts(song_id, genius_url, source_lang, has_facts, payload)
    except (*EXTERNAL_ERRORS, ValueError, KeyError) as exc:
        log.warning("genius fetch failed for %s - %s: %r", artist, title, exc)
        return None


def _translation_llm_candidates(settings: Settings | None = None) -> list[tuple[Settings, str, str, str, float]]:
    """Ordered `(settings, base_url, api_key, model, timeout_s)` candidates (cloud first, then `lyrics_config`)."""
    s = settings or get_settings()
    now = time.monotonic()
    out: list[tuple[Settings, str, str, str, float]] = []
    seen: set[tuple[str, str]] = set()
    if ai_llm.configured(s) and s.llm_model.strip():
        base1, key1, mod1 = s.llm_base_url.rstrip("/"), s.llm_api_key.strip(), s.llm_model.strip()
        if _DEAD_LLM_UNTIL.get((base1, mod1), 0.0) <= now:
            t1 = max(60.0, float(s.llm_timeout_s)) if ai_llm.is_local(base1) else min(TRANSLATION_TIMEOUT_CAP_S, float(s.llm_timeout_s))
            out.append((s, base1, key1, mod1, t1))
            seen.add((base1, mod1))
    if ai_llm.lyrics_configured(s):
        base2, key2, mod2, t2 = ai_llm.lyrics_config(s)
        if (base2, mod2) not in seen and _DEAD_LLM_UNTIL.get((base2, mod2), 0.0) <= now:
            eff = s.model_copy(update={"llm_base_url": base2, "llm_api_key": key2, "llm_model": mod2})
            t2_eff = max(60.0, float(t2)) if ai_llm.is_local(base2) else min(TRANSLATION_TIMEOUT_CAP_S, float(t2))
            out.append((eff, base2, key2, mod2, t2_eff))
    return out


def _is_dead_cloud_error(exc: Exception) -> bool:
    for err in (exc, exc.__cause__):
        if isinstance(err, (openai.AuthenticationError, openai.PermissionDeniedError, openai.NotFoundError)):
            return True
        if isinstance(err, openai.APIStatusError) and err.status_code in (401, 403, 404):
            return True
    low = str(exc).casefold()
    return any(tok in low for tok in ("401", "403", "404", "permission denied", "permissiondenied", "отказал в доступе", "неверный llm_api_key"))


def _validate_translation(
    got: dict[str, object],
    *,
    about: str,
    annotations: list[dict[str, object]],
) -> dict[str, object] | None:
    raw_anns = got.get("annotations")
    if not isinstance(raw_anns, list) or len(raw_anns) != len(annotations):
        return None
    ru_anns = [str(item or "").strip() for item in raw_anns]
    if any(not ru for ru in ru_anns):
        return None
    ru_about = str(got.get("about") or "").strip() if about else ""
    if about and not ru_about:
        return None
    if not ru_about and not ru_anns:
        return None
    return {"about": ru_about, "annotations": ru_anns}


async def _translate_facts_to_ru(
    payload: dict[str, object],
    *,
    artist: str,
    title: str,
) -> tuple[dict[str, object] | None, str | None]:
    """Translate `about` and annotation bodies into natural Russian prose; returns `(None, None)` on skip/error."""
    about = _as_str(payload.get("about")) or ""
    raw_anns = payload.get("annotations")
    anns = [a for a in (raw_anns if isinstance(raw_anns, list) else []) if isinstance(a, dict)]
    if not about and not anns:
        return None, None

    candidates = _translation_llm_candidates()
    if not candidates:
        return None, None

    user_content = json.dumps({
        "artist": _as_str(payload.get("artist")) or artist,
        "title": _as_str(payload.get("title")) or title,
        "about": about,
        "annotations": [{"fragment": _as_str(a.get("fragment")) or "", "body": _as_str(a.get("body")) or ""} for a in anns],
    }, ensure_ascii=False)

    for idx, (eff_settings, base_url, api_key, model, timeout_s) in enumerate(candidates):
        has_next = idx + 1 < len(candidates)
        try:
            async with ai_llm.LLMClient(
                settings=eff_settings, base_url=base_url, api_key=api_key, model=model, timeout_s=timeout_s
            ) as client:
                if ai_llm.is_local(base_url):
                    resp = await client._client.chat.completions.create(
                        model=client.model,
                        extra_body={"reasoning_effort": "none", "temperature": 0.35},
                        max_tokens=2500,
                        response_format={"type": "json_object"},
                        messages=[
                            {"role": "system", "content": _TRANSLATE_SYSTEM + '\nAnswer with JSON only: {"about": "...", "annotations": ["..."]}'},
                            {"role": "user", "content": user_content},
                        ],
                    )
                    raw_text = (resp.choices[0].message.content or "") if getattr(resp, "choices", None) else ""
                    got = ai_llm.extract_json_object(raw_text) or {}
                else:
                    got, _ = await client.call_tool(
                        system=_TRANSLATE_SYSTEM,
                        user_content=user_content,
                        tool_name="save_russian_song_facts",
                        tool_description="Return natural Russian translations of the song background and annotation bodies.",
                        parameters=_TRANSLATE_SCHEMA,
                        max_tokens=2500,
                    )
                ru_json = _validate_translation(got, about=about, annotations=anns)
                if ru_json is not None:
                    return ru_json, client.model
                log.warning("song_facts translation returned mismatched shape for %s - %s (model=%s)", artist, title, model)
        except (ai_llm.LLMError, *EXTERNAL_ERRORS, openai.APIError, ValueError, KeyError) as exc:
            if has_next and not ai_llm.is_local(base_url) and _is_dead_cloud_error(exc):
                _DEAD_LLM_UNTIL[(base_url, model)] = time.monotonic() + CLOUD_DEAD_COOLDOWN_S
            log.warning("song_facts translation failed for %s - %s (model=%s): %r", artist, title, model, exc)
        if not has_next:
            return None, None
    return None, None


def _is_fresh(row: SongFactsCache) -> bool:
    ttl = FOUND_TTL if row.status == "found" else EMPTY_TTL
    return utcnow() - row.fetched_at < ttl


def _result_from_row(
    row: SongFactsCache,
    *,
    fallback_artist: str,
    fallback_title: str,
) -> SongFactsResult:
    if row.status != "found":
        return SongFactsResult(found=False)

    payload = row.payload_json if isinstance(row.payload_json, dict) else {}
    ru = row.ru_json if isinstance(row.ru_json, dict) else None

    raw_about = _as_str(payload.get("about"))
    ru_about = _as_str(ru.get("about")) if ru else None
    about = ru_about or raw_about

    ru_ann_bodies: list[str] = []
    raw_ru_anns = ru.get("annotations") if ru else None
    if isinstance(raw_ru_anns, list):
        ru_ann_bodies = [str(x or "").strip() for x in raw_ru_anns]

    annotations: list[SongFactAnnotation] = []
    raw_anns = payload.get("annotations")
    if isinstance(raw_anns, list):
        for idx, item in enumerate(raw_anns):
            if not isinstance(item, dict):
                continue
            fragment = _as_str(item.get("fragment"))
            orig_body = _as_str(item.get("body"))
            if not fragment or not orig_body:
                continue
            ru_body = ru_ann_bodies[idx] if idx < len(ru_ann_bodies) and ru_ann_bodies[idx] else None
            annotations.append(SongFactAnnotation(
                fragment=fragment, body=ru_body or orig_body,
                verified=bool(item.get("verified")), author=_as_str(item.get("author")), votes=_as_int(item.get("votes")),
            ))

    relations: list[SongFactRelation] = []
    raw_rels = payload.get("relations")
    if isinstance(raw_rels, list):
        for item in raw_rels:
            if not isinstance(item, dict):
                continue
            kind, r_title = _as_str(item.get("kind")), _as_str(item.get("title"))
            if not kind or not r_title:
                continue
            relations.append(SongFactRelation(
                kind=kind, title=r_title, artist=_as_str(item.get("artist")) or "", url=sanitize_http_url(item.get("url")),
            ))

    translated = bool(row.source_lang != "ru" and ru is not None and (bool(ru_about) or any(bool(b) for b in ru_ann_bodies)))
    return SongFactsResult(
        found=True, genius_url=sanitize_http_url(row.genius_url),
        title=_as_str(payload.get("title")) or fallback_title, artist=_as_str(payload.get("artist")) or fallback_artist,
        about=about, annotations=annotations, relations=relations,
        sampled_in_count=_as_int(payload.get("sampled_in_count")),
        producers=_as_str_list(payload.get("producers")), writers=_as_str_list(payload.get("writers")),
        recording_location=_as_str(payload.get("recording_location")), release_date=_as_str(payload.get("release_date")),
        language=row.source_lang, translated=translated,
    )


async def _upsert_cache(
    s: AsyncSession, *, lookup_key: str, track_id: int | None, status: str, genius_song_id: int | None,
    genius_url: str | None, source_lang: str | None, payload_json: dict[str, object],
    ru_json: dict[str, object] | None, translated_model: str | None, fetched_at: datetime | None = None,
) -> None:
    now = utcnow()
    stmt = pg_insert(SongFactsCache).values(
        lookup_key=lookup_key, track_id=track_id, status=status, genius_song_id=genius_song_id,
        genius_url=genius_url, source_lang=source_lang, payload_json=payload_json, ru_json=ru_json,
        translated_model=translated_model, fetched_at=fetched_at or now, updated_at=now,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[SongFactsCache.lookup_key],
        set_={
            "track_id": func.coalesce(stmt.excluded.track_id, SongFactsCache.track_id),
            "status": stmt.excluded.status, "genius_song_id": stmt.excluded.genius_song_id,
            "genius_url": stmt.excluded.genius_url, "source_lang": stmt.excluded.source_lang,
            "payload_json": stmt.excluded.payload_json, "ru_json": stmt.excluded.ru_json,
            "translated_model": stmt.excluded.translated_model, "fetched_at": stmt.excluded.fetched_at,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    await s.execute(stmt)
    await s.commit()


async def _resolve_target(
    s: AsyncSession, *, track_id: int | None, nd_song_id: str | None, ref: str | None, artist: str | None, title: str | None,
) -> tuple[int | None, str, str]:
    track = await s.get(Track, track_id) if track_id is not None else await track_of(s, nd_song_id=nd_song_id, ref=ref)
    eff_artist = (track.artist if track is not None else artist or "").strip()
    eff_title = (track.title if track is not None else title or "").strip()
    resolved_track_id = track.id if track is not None else None
    if (not eff_artist or not eff_title) and ref:
        await s.commit()
        cat = await track_records.catalog_track(ref)
        if cat is not None:
            eff_artist = eff_artist or cat.artist.strip()
            eff_title = eff_title or cat.title.strip()
    return resolved_track_id, eff_artist, eff_title


async def get_song_facts(
    s: AsyncSession, *, track_id: int | None = None, nd_song_id: str | None = None,
    ref: str | None = None, artist: str | None = None, title: str | None = None, force: bool = False,
) -> SongFactsResult:
    """Resolve a track or query, return cached Genius facts, or fetch & translate on miss."""
    resolved_track_id, eff_artist, eff_title = await _resolve_target(
        s, track_id=track_id, nd_song_id=nd_song_id, ref=ref, artist=artist, title=title
    )
    if not eff_artist or not eff_title:
        return SongFactsResult(found=False)

    primary_artist = eff_artist.split(",")[0].strip() or eff_artist
    lookup_key = make_lookup_key(primary_artist, eff_title)
    if not lookup_key:
        return SongFactsResult(found=False)

    await s.commit()
    async with _key_lock(lookup_key):
        cached = await s.get(SongFactsCache, lookup_key, populate_existing=True)
        if not force and cached is not None and _is_fresh(cached):
            if cached.status == "found" and cached.source_lang != "ru" and cached.ru_json is None:
                if _TRANSLATE_FAIL_UNTIL.get(lookup_key, 0.0) <= time.monotonic():
                    payload_copy = dict(cached.payload_json) if isinstance(cached.payload_json, dict) else {}
                    song_id, song_url, lang, fetched_at = (
                        cached.genius_song_id, cached.genius_url, cached.source_lang, cached.fetched_at,
                    )
                    await s.commit()
                    ru_json, used_model = await _translate_facts_to_ru(payload_copy, artist=primary_artist, title=eff_title)
                    if ru_json is not None:
                        _TRANSLATE_FAIL_UNTIL.pop(lookup_key, None)
                        await _upsert_cache(
                            s, lookup_key=lookup_key, track_id=resolved_track_id, status="found",
                            genius_song_id=song_id, genius_url=song_url, source_lang=lang,
                            payload_json=payload_copy, ru_json=ru_json, translated_model=used_model,
                            fetched_at=fetched_at,
                        )
                        cached = await s.get(SongFactsCache, lookup_key, populate_existing=True)
                    else:
                        _record_translate_fail(lookup_key)
            if cached is not None:
                return _result_from_row(cached, fallback_artist=primary_artist, fallback_title=eff_title)

        await s.commit()
        fetched = await _fetch_genius_facts(primary_artist, eff_title)
        if fetched is None:
            if not force and cached is not None and cached.status == "found":
                return _result_from_row(cached, fallback_artist=primary_artist, fallback_title=eff_title)
            return SongFactsResult(found=False)

        if not fetched.has_facts:
            await _upsert_cache(
                s, lookup_key=lookup_key, track_id=resolved_track_id, status="empty",
                genius_song_id=fetched.genius_song_id, genius_url=fetched.genius_url,
                source_lang=fetched.source_lang, payload_json={}, ru_json=None, translated_model=None,
            )
            return SongFactsResult(found=False)

        ru_json: dict[str, object] | None = None
        translated_model: str | None = None
        if fetched.source_lang != "ru" and (force or _TRANSLATE_FAIL_UNTIL.get(lookup_key, 0.0) <= time.monotonic()):
            ru_json, translated_model = await _translate_facts_to_ru(fetched.payload, artist=primary_artist, title=eff_title)
            if ru_json is not None:
                _TRANSLATE_FAIL_UNTIL.pop(lookup_key, None)
            else:
                _record_translate_fail(lookup_key)

        await _upsert_cache(
            s, lookup_key=lookup_key, track_id=resolved_track_id, status="found",
            genius_song_id=fetched.genius_song_id, genius_url=fetched.genius_url,
            source_lang=fetched.source_lang, payload_json=fetched.payload,
            ru_json=ru_json, translated_model=translated_model,
        )
        saved = await s.get(SongFactsCache, lookup_key, populate_existing=True)
        if saved is None:
            return SongFactsResult(found=False)
        return _result_from_row(saved, fallback_artist=primary_artist, fallback_title=eff_title)
