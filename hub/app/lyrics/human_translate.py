"""Tier-1 human literary song translation lookup and alignment (Amalgama-Lab & Genius Translations).

Checks Amalgama-Lab (Russian only, `windows-1251`) and Genius `translation_songs` politely via `app.net.make_client`.
When an Amalgama translation matches the active karaoke lines deterministically (0 LLM tokens), returns it directly;
when line breaks differ or only a poetic Genius page exists, asks the LLM to align the human wording onto exact
karaoke lines (`provider='llm_human'`).
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import unicodedata

from rapidfuzz import fuzz
from selectolax.lexbor import LexborHTMLParser, LexborNode

from app.ai import llm as ai_llm
from app.errors import EXTERNAL_ERRORS
from app.lyrics import translate
from app.lyrics.base import Query
from app.lyrics.sources_extra import BROWSER_HEADERS, _clean_genius_html, _genius_matches
from app.net import RateLimiter, make_client

log = logging.getLogger(__name__)

HUMAN_PROVIDERS: tuple[str, ...] = ("amalgama", "genius", "llm_human")

_AMALGAMA_LIMITER = RateLimiter(1.0)
_GENIUS_LIMITER = RateLimiter(1.0)
_AMALGAMA_SEM = asyncio.Semaphore(1)
_GENIUS_SEM = asyncio.Semaphore(1)

_CYR_RE = re.compile(r"[\u0400-\u04FF]")
_FEAT_PAREN_RE = re.compile(r"\s*[\(\[]\s*(?:feat\.?|ft\.?|with|prod\.?)\b[^)\]]*[\)\]]", re.I)
_EDITION_PAREN_RE = re.compile(
    r"\s*[\(\[]\s*(?:\d{4}\s+)?(?:remaster(?:ed)?|deluxe|bonus(?:\s+track)?|expanded|anniversary|special|"
    r"radio\s+edit|single\s+version|album\s+version|explicit|clean|acoustic|live|demo|mono|stereo|"
    r"original\s+mix|extended(?:\s+mix)?)(?:\s+\d{4})?\b[^)\]]*[\)\]]",
    re.I,
)
_EDITION_DASH_RE = re.compile(
    r"\s+[-–—]\s+(?:\d{4}\s+)?(?:remaster(?:ed)?|deluxe|bonus(?:\s+track)?|expanded|anniversary|"
    r"radio\s+edit|single\s+version|album\s+version|explicit|clean|acoustic|live|demo|mono|stereo|"
    r"original\s+mix|extended(?:\s+mix)?)(?:\s+\d{4})?.*$",
    re.I,
)
_FEAT_TAIL_RE = re.compile(r"\s+(?:feat\.?|ft\.?)\s+.*$", re.I)
_NON_ALNUM_RUN_RE = re.compile(r"[^a-z0-9]+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_APOSTROPHE_RE = re.compile(r"['’`]")
_STRIP_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_HEADER_WORDS = ("перевод", "вариант")
_FOOTER_WORDS = ("перевод", "прислал", "источник")
_COLUMN_ORIG_LABELS = frozenset(("original", "оригинал"))
_COLUMN_RU_LABELS = frozenset(("translate", "translation", "перевод"))

ALIGN_SYSTEM = """You are aligning an existing human literary song translation onto exact karaoke lines.
Preserve the human translator's poetic {language} wording, idioms, rhymes and tone as closely as possible, splitting or merging phrases only where needed so every numbered line 1..N translates that exact karaoke line.
Rules:
- keep grammatical gender, speaker perspective, slang and profanity faithful to the human translation and the original;
- preserve exact 1-to-1 alignment in the same order: never merge, split, drop or add lines;
- translate every foreign line fully — do NOT leave English or foreign sentences untranslated;
- keep a line unchanged ONLY if it is already in {language}, a proper name, or a pure vocalization/interjection ("la la la", "oh", "yeah", "ooh");
- no explanations, no transliteration, no quotes or line numbers inside the strings.
Answer with JSON only: {{"lines": ["...", "..."]}} — strictly as many strings as there are numbered lines."""


def _strip_edition_suffixes(text: str) -> str:
    cleaned = _FEAT_PAREN_RE.sub("", text)
    cleaned = _EDITION_PAREN_RE.sub("", cleaned)
    cleaned = _EDITION_DASH_RE.sub("", cleaned)
    cleaned = _FEAT_TAIL_RE.sub("", cleaned)
    return " ".join(cleaned.split()).strip()


def _to_ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if ord(ch) < 128).lower()


def _slug_from_text(text: str) -> str:
    return _NON_ALNUM_RUN_RE.sub("_", text).strip("_")


def _slug_variants(raw: str) -> list[str]:
    """Return 1–2 clean Amalgama URL slug variants (handling apostrophes and stylized `!` like `P!nk`)."""
    base = _to_ascii(_strip_edition_suffixes(raw))
    if not base:
        return []
    out: list[str] = []
    if "!" in base:
        exclam_i = _slug_from_text(base.replace("!", "i"))
        if exclam_i:
            out.append(exclam_i)
    plain_sep = _slug_from_text(base)
    if plain_sep and plain_sep not in out:
        out.append(plain_sep)
    if _APOSTROPHE_RE.search(base):
        no_apos = _slug_from_text(_APOSTROPHE_RE.sub("", base))
        if no_apos and no_apos not in out:
            out.append(no_apos)
    return out[:2]


def _amalgama_urls(artist: str, title: str) -> list[tuple[str, str, str]]:
    """Build up to 3 candidate `(url, artist_slug, title_slug)` tuples for Amalgama-Lab."""
    primary_artist = artist.split(",")[0].strip()
    artist_slugs = _slug_variants(primary_artist)
    if artist_slugs and artist_slugs[0].startswith("the_") and len(artist_slugs[0]) > 4:
        stripped = artist_slugs[0][4:]
        if stripped not in artist_slugs:
            artist_slugs.append(stripped)
    title_slugs = _slug_variants(title)
    if not artist_slugs or not title_slugs:
        return []
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for a_slug in artist_slugs[:2]:
        first = a_slug[0]
        if "a" <= first <= "z":
            bucket = first
        elif first.isdigit():
            bucket = "0-9"
        else:
            continue
        for t_slug in title_slugs[:2]:
            url = f"https://www.amalgama-lab.com/songs/{bucket}/{a_slug}/{t_slug}.html"
            if url not in seen:
                seen.add(url)
                out.append((url, a_slug, t_slug))
                if len(out) >= 3:
                    return out
    return out


def _norm_lyric(text: str) -> str:
    lowered = _APOSTROPHE_RE.sub("'", text.casefold())
    cleaned = _STRIP_PUNCT_RE.sub(" ", lowered)
    return " ".join(cleaned.split())


def _is_inside_string_container(node: LexborNode) -> bool:
    parent = node.parent
    while parent is not None:
        cls = parent.attributes.get("class") or ""
        if parent.tag == "div" and "string_container" in cls.split():
            return True
        if parent.attributes.get("id") == "click_area":
            return False
        parent = parent.parent
    return False


def _clean_cell_text(node: LexborNode | None) -> str:
    if node is None:
        return ""
    return " ".join(html.unescape(_HTML_TAG_RE.sub(" ", node.html or "")).split())


def _is_variant_boundary(
    *,
    is_h2: bool,
    orig_norm: str,
    ru_norm: str,
    ru_low: str,
    ru_len: int,
    title_norm: str,
    header_orig_norm: str,
    header_ru_norm: str,
    title_is_header_not_lyric: bool,
) -> bool:
    if is_h2:
        return True
    is_title_like = bool(orig_norm and title_norm and (orig_norm == title_norm or fuzz.ratio(orig_norm, title_norm) >= 85))
    has_variant_word = any(w in ru_low for w in _HEADER_WORDS) and ru_len < 80
    if has_variant_word and (is_title_like or not orig_norm or orig_norm == header_orig_norm):
        return True
    same_as_row0_ru = bool(ru_norm and header_ru_norm and fuzz.ratio(ru_norm, header_ru_norm) >= 80)
    if is_title_like and (title_is_header_not_lyric or same_as_row0_ru):
        return True
    if header_orig_norm and orig_norm == header_orig_norm and same_as_row0_ru and title_is_header_not_lyric:
        return True
    return not orig_norm and any(w in ru_low for w in _FOOTER_WORDS)


def parse_amalgama_html(
    html_bytes: bytes,
    *,
    title: str = "",
    source_lines: list[str] | None = None,
    content_type: str = "",
) -> list[tuple[str, str]]:
    """Parse the first translation variant `(original, russian)` pairs inside Amalgama's `div#click_area`."""
    encoding = "utf-8" if "utf-8" in content_type.casefold() else "windows-1251"
    tree = LexborHTMLParser(html_bytes.decode(encoding, errors="replace"))
    area = tree.css_first("div#click_area")
    if area is None:
        return []

    title_norm = _norm_lyric(_strip_edition_suffixes(title)) if title else ""
    src_norms = [_norm_lyric(x) for x in (source_lines or []) if x.strip()]
    first_src_norm = src_norms[0] if src_norms else ""
    title_is_header_not_lyric = bool(title_norm and not any(fuzz.ratio(sn, title_norm) >= 88 for sn in src_norms))

    pairs: list[tuple[str, str]] = []
    header_orig_norm = ""
    header_ru_norm = ""

    for node in area.css("h2.translate, h2.original, div.string_container"):
        if node.tag == "h2":
            if _is_inside_string_container(node):
                continue
            if len(pairs) >= 6:
                break
            continue

        orig = _clean_cell_text(node.css_first("div.original"))
        ru = _clean_cell_text(node.css_first("div.translate"))
        orig_norm = _norm_lyric(orig)
        ru_norm = _norm_lyric(ru)
        ru_low = ru.casefold()
        is_h2 = node.css_first("h2") is not None

        if orig_norm in _COLUMN_ORIG_LABELS and ru_norm in _COLUMN_RU_LABELS:
            continue

        if len(pairs) >= 6 and _is_variant_boundary(
            is_h2=is_h2,
            orig_norm=orig_norm,
            ru_norm=ru_norm,
            ru_low=ru_low,
            ru_len=len(ru),
            title_norm=title_norm,
            header_orig_norm=header_orig_norm,
            header_ru_norm=header_ru_norm,
            title_is_header_not_lyric=title_is_header_not_lyric,
        ):
            break

        if not pairs:
            is_title_like = bool(
                orig_norm and title_norm and (orig_norm == title_norm or fuzz.ratio(orig_norm, title_norm) >= 85)
            )
            has_variant_word = any(w in ru_low for w in _HEADER_WORDS) and len(ru) < 80
            row0_is_header = (
                is_h2
                or has_variant_word
                or (is_title_like and (title_is_header_not_lyric or not first_src_norm or fuzz.ratio(first_src_norm, title_norm) < 85))
            )
            if row0_is_header:
                header_orig_norm = orig_norm
                header_ru_norm = ru_norm
                continue

        if orig and ru:
            pairs.append((orig, ru))
    return pairs


def _pair_sim(src_norm: str, pair_norm: str) -> float:
    if not src_norm or not pair_norm:
        return 0.0
    if src_norm == pair_norm:
        return 100.0
    len_a, len_b = len(src_norm), len(pair_norm)
    if (2.0 * min(len_a, len_b)) / (len_a + len_b) * 100.0 < 55.0:
        return 0.0
    return float(fuzz.ratio(src_norm, pair_norm))


def _valid_pair_target(src: str, dst: str, target: str) -> bool:
    if not dst.strip():
        return False
    if translate.is_vocal_or_short(src):
        return True
    if target in ("ru", "uk", "be", "kk"):
        return bool(_CYR_RE.search(dst))
    return True


def _monotonic_align(src_norms: list[str], pair_norms: list[str], valid_pair_mask: list[list[bool]]) -> dict[int, tuple[int, float]]:
    m, n = len(src_norms), len(pair_norms)
    if m == 0 or n == 0:
        return {}
    skip_src = -10.0
    skip_pair = -5.0
    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    bt = [[0] * (n + 1) for _ in range(m + 1)]  # 1: up (skip src), 2: left (skip pair), 3: diag (match)
    sim_cache: list[list[float]] = [[0.0] * n for _ in range(m)]
    for i in range(1, m + 1):
        dp[i][0] = dp[i - 1][0] + skip_src
        bt[i][0] = 1
    for j in range(1, n + 1):
        dp[0][j] = dp[0][j - 1] + skip_pair
        bt[0][j] = 2
    for i in range(1, m + 1):
        sn = src_norms[i - 1]
        for j in range(1, n + 1):
            best = dp[i - 1][j] + skip_src
            move = 1
            left = dp[i][j - 1] + skip_pair
            if left > best:
                best = left
                move = 2
            if valid_pair_mask[i - 1][j - 1]:
                sim = _pair_sim(sn, pair_norms[j - 1])
                sim_cache[i - 1][j - 1] = sim
                if sim >= 72.0:
                    gain = sim + (15.0 if sim >= 95.0 else 0.0)
                    diag = dp[i - 1][j - 1] + gain
                    if diag > best:
                        best = diag
                        move = 3
            dp[i][j] = best
            bt[i][j] = move

    matched: dict[int, tuple[int, float]] = {}
    i, j = m, n
    while i > 0 or j > 0:
        move = bt[i][j]
        if move == 3:
            matched[i - 1] = (j - 1, sim_cache[i - 1][j - 1])
            i -= 1
            j -= 1
        elif move == 1:
            i -= 1
        else:
            j -= 1
    return matched


def align_amalgama_exact(lines: list[str], pairs: list[tuple[str, str]], target: str) -> list[str] | None:
    """Deterministically align Amalgama `(orig, ru)` pairs onto `lines` with zero LLM tokens.

    Returns an exact `len(lines)` list when `>= 88%` of translatable foreign lines match with ratio `>= 82`
    and any remaining `<= 12%` lines either match with ratio `>= 72` or are pure vocalizations/short names.
    """
    if not pairs:
        return None
    non_empty_idx, non_empty_texts, _ = translate.split_non_empty(lines)
    if not non_empty_texts:
        return None
    foreign_pos = [k for k, text in enumerate(non_empty_texts) if translate.is_translatable_foreign(text, target)]
    if not foreign_pos:
        return None

    src_norms = [_norm_lyric(text) for text in non_empty_texts]
    pair_norms = [_norm_lyric(orig) for orig, _ in pairs]
    valid_mask = [
        [_valid_pair_target(non_empty_texts[k], ru, target) for _, ru in pairs]
        for k in range(len(non_empty_texts))
    ]
    matched = _monotonic_align(src_norms, pair_norms, valid_mask)

    for k in range(len(non_empty_texts)):
        if k in matched:
            continue
        best_j = -1
        best_sim = 81.99
        for j, pn in enumerate(pair_norms):
            if not valid_mask[k][j]:
                continue
            sim = _pair_sim(src_norms[k], pn)
            if sim > best_sim:
                best_sim = sim
                best_j = j
        if best_j >= 0:
            matched[k] = (best_j, best_sim)

    high_conf = 0
    for k in foreign_pos:
        hit = matched.get(k)
        if hit is not None and hit[1] >= 82.0:
            high_conf += 1
            continue
        if hit is not None and hit[1] >= 72.0:
            continue
        if not translate.is_vocal_or_short(non_empty_texts[k]):
            return None

    if high_conf / len(foreign_pos) < 0.88:
        return None

    out = ["" for _ in lines]
    for k, line_idx in enumerate(non_empty_idx):
        hit = matched.get(k)
        if hit is not None:
            out[line_idx] = pairs[hit[0]][1].strip()
        elif translate.is_vocal_or_short(non_empty_texts[k]):
            out[line_idx] = non_empty_texts[k]
    return out


async def fetch_amalgama_pairs(
    artist: str,
    title: str,
    *,
    source_lines: list[str] | None = None,
) -> tuple[list[tuple[str, str]], str] | None:
    """Fetch and parse Amalgama-Lab `(orig, ru)` pairs, returning `(pairs, 'artist_slug/title_slug')` or None."""
    urls = _amalgama_urls(artist, title)
    if not urls:
        return None
    try:
        async with _AMALGAMA_SEM, make_client(headers=BROWSER_HEADERS, timeout=15, http2=False) as client:
            for url, a_slug, t_slug in urls:
                await _AMALGAMA_LIMITER.wait()
                resp = await client.get(url)
                if resp.status_code == 404:
                    continue
                if resp.status_code in (403, 429) or resp.status_code >= 500:
                    log.debug("amalgama: %s returned HTTP %d", url, resp.status_code)
                    return None
                if resp.status_code != 200:
                    continue
                pairs = parse_amalgama_html(
                    resp.content,
                    title=title,
                    source_lines=source_lines,
                    content_type=resp.headers.get("content-type", ""),
                )
                if pairs:
                    return pairs, f"{a_slug}/{t_slug}"
    except EXTERNAL_ERRORS as e:
        log.debug("amalgama fetch failed for %s - %s: %r", artist, title, e)
    return None


async def fetch_genius_translation(artist: str, title: str, target: str) -> tuple[str, str] | None:
    """Fetch a completed human Genius translation in `target`, returning `(text, 'genius:<id>')` or None."""
    query = " ".join(f"{artist} {title}".split())
    if not query:
        return None
    q = Query(artist=artist, title=title)
    try:
        async with _GENIUS_SEM, make_client(headers=BROWSER_HEADERS, timeout=15, http2=False) as client:
            await _GENIUS_LIMITER.wait()
            r = await client.get("https://genius.com/api/search/song", params={"per_page": 5, "q": query})
            if r.status_code != 200:
                return None
            r_json = r.json()
            resp_obj = r_json.get("response") if isinstance(r_json, dict) else None
            sections = resp_obj.get("sections") if isinstance(resp_obj, dict) else None
            if not isinstance(sections, list):
                return None
            hits = [
                h["result"]
                for sec in sections
                if isinstance(sec, dict) and isinstance(sec.get("hits"), list)
                for h in sec["hits"]
                if isinstance(h, dict) and h.get("type") == "song" and isinstance(h.get("result"), dict)
            ]
            picked = next((h for h in hits if _genius_matches(q, h)), None)
            if picked is None:
                return None
            song_id = picked.get("id")
            if not isinstance(song_id, int):
                return None

            await _GENIUS_LIMITER.wait()
            sr = await client.get(f"https://genius.com/api/songs/{song_id}")
            if sr.status_code != 200:
                return None
            sr_json = sr.json()
            sr_resp = sr_json.get("response") if isinstance(sr_json, dict) else None
            song = sr_resp.get("song") if isinstance(sr_resp, dict) else None
            if not isinstance(song, dict):
                return None
            tr_songs = song.get("translation_songs")
            if not isinstance(tr_songs, list):
                return None
            want_lang = target.casefold()
            chosen = next(
                (
                    tr
                    for tr in tr_songs
                    if isinstance(tr, dict)
                    and str(tr.get("language") or "").casefold() == want_lang
                    and tr.get("lyrics_state") == "complete"
                ),
                None,
            )
            if chosen is None:
                return None
            tr_id = chosen.get("id")
            tr_url = str(chosen.get("url") or "").strip()
            if not tr_url and isinstance(tr_id, int):
                await _GENIUS_LIMITER.wait()
                tr_resp = await client.get(f"https://genius.com/api/songs/{tr_id}")
                if tr_resp.status_code == 200:
                    tr_json = tr_resp.json()
                    tr_resp_obj = tr_json.get("response") if isinstance(tr_json, dict) else None
                    tr_song = tr_resp_obj.get("song") if isinstance(tr_resp_obj, dict) else None
                    if isinstance(tr_song, dict):
                        tr_url = str(tr_song.get("url") or "").strip()
            if not tr_url.startswith("https://genius.com/"):
                return None

            await _GENIUS_LIMITER.wait()
            page = await client.get(tr_url)
            if page.status_code != 200:
                return None
            text = _clean_genius_html(page.text)
            if not text:
                return None
            if target in ("ru", "uk", "be", "kk"):
                alpha = sum(1 for ch in text if ch.isalpha())
                cyr = len(_CYR_RE.findall(text))
                if alpha == 0 or cyr < 0.30 * alpha:
                    return None
            ref_id = tr_id if isinstance(tr_id, int) else song_id
            return text, f"genius:{ref_id}"
    except (*EXTERNAL_ERRORS, ValueError, KeyError, TypeError) as e:
        log.debug("genius translation fetch failed for %s - %s (%s): %r", artist, title, target, e)
    return None


async def find_amalgama_exact(
    lines: list[str],
    target: str,
    *,
    artist: str,
    title: str,
) -> tuple[list[str], str, str] | None:
    """Zero-LLM Amalgama-Lab deterministic lookup (safe even when local GPU/LLM is paused)."""
    if target != "ru":
        return None
    found = await fetch_amalgama_pairs(artist, title, source_lines=lines)
    if found is None:
        return None
    pairs, slug_path = found
    aligned = align_amalgama_exact(lines, pairs, target)
    if aligned is None:
        return None
    return aligned, "amalgama", f"amalgama:{slug_path}"[:120]


async def _align_with_llm(
    lines: list[str],
    target: str,
    *,
    artist: str,
    title: str,
    human_source: str,
    reference_text: str,
    prefer_cloud_llm: bool,
) -> tuple[list[str], str, str] | None:
    indices, texts, breaks = translate.split_non_empty(lines)
    if not texts:
        return None
    sys_prompt = ALIGN_SYSTEM.format(language=translate.LANGS[target][1])
    reference_text = reference_text[:8000]
    try:
        got, used_model = await translate.llm_with_model(
            texts,
            target,
            artist=artist,
            title=title,
            prefer_cloud=prefer_cloud_llm,
            system_prompt=sys_prompt,
            reference_text=reference_text,
            stanza_breaks=breaks,
        )
    except translate.TranslateError as e:
        log.warning("human_translate: LLM alignment failed for %s - %s (%s): %s", artist, title, human_source, e)
        return None
    if len(got) != len(texts):
        return None
    raw = ["" for _ in lines]
    for idx, line in zip(indices, got, strict=True):
        raw[idx] = line
    cleaned = translate.strip_untranslated(lines, raw, target)
    return cleaned, "llm_human", f"{human_source}+{used_model}"[:120]


async def find_human_translation(
    lines: list[str],
    target: str,
    *,
    artist: str,
    title: str,
    prefer_cloud_llm: bool,
) -> tuple[list[str], str, str] | None:
    """Search human literary translation sources and return `(aligned_lines, provider, model_tag)` or None."""
    amalgama_pairs: list[tuple[str, str]] | None = None
    if target == "ru":
        found = await fetch_amalgama_pairs(artist, title, source_lines=lines)
        if found is not None:
            pairs, slug_path = found
            aligned = align_amalgama_exact(lines, pairs, target)
            if aligned is not None:
                return aligned, "amalgama", f"amalgama:{slug_path}"[:120]
            if len(pairs) >= 5:
                amalgama_pairs = pairs

    if not ai_llm.cloud_configured():
        return None

    if amalgama_pairs is not None:
        reference = "\n".join(f"{orig} => {ru}" for orig, ru in amalgama_pairs)
        aligned_llm = await _align_with_llm(
            lines,
            target,
            artist=artist,
            title=title,
            human_source="amalgama",
            reference_text=reference,
            prefer_cloud_llm=prefer_cloud_llm,
        )
        if aligned_llm is not None:
            return aligned_llm

    genius = await fetch_genius_translation(artist, title, target)
    if genius is not None:
        genius_text, _ = genius
        return await _align_with_llm(
            lines,
            target,
            artist=artist,
            title=title,
            human_source="genius",
            reference_text=genius_text,
            prefer_cloud_llm=prefer_cloud_llm,
        )
    return None
