"""Normalized search and grouping keys stored on library rows for indexed SQL queries."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from app.library.credits import main_artist
from app.matching.normalize import (
    _clean,
    _prep,
    clean_edition_marker,
    normalize_title,
    to_latin,
    version_signature,
)

_SPLIT_SEP = "\x1f"
_SPLIT_REMIX_LP_RE = re.compile(r"\b(?:the\s+remixes|remixes|remixed|reworks)\b|ремиксы", re.I)
_SPLIT_LIVE_LP_RE = re.compile(r"\b(?:live|unplugged)\b|концерт|лайв", re.I)
_SPLIT_SPEED_LP_RE = re.compile(r"\b(?:slowed|sped\s*up|nightcore)\b", re.I)
_OST_QUAL_RE = re.compile(
    r"\b(?:s\d{1,2}(?:e\d{1,2})?|season\s*\d+|vol(?:ume)?\.?\s*\d+|part\s*\d+|pt\.?\s*\d+|disc\s*\d+|ost\s*\d+)\b",
    re.I,
)
_EN_LAYOUT = "qwertyuiop[]asdfghjkl;'zxcvbnm,./`"
_RU_LAYOUT = "йцукенгшщзхъфывапролджэячсмитьбю.ё"
_EN_TO_RU = str.maketrans(_EN_LAYOUT, _RU_LAYOUT)
_RU_TO_EN = str.maketrans(_RU_LAYOUT, _EN_LAYOUT)


def fold_text(text: str | None) -> str:
    """A name as it reads in Latin letters, without punctuation: «Деньги не проблема» and «Den'gi ne problema»,
    «ЛСП» and «LSP» fold to the same."""
    return to_latin(_clean(_prep(text)))


def normalize_lyrics_search(text: str | None) -> str:
    """Case-folded, `ё → е`, single-spaced per line — for `Lyrics.search_text` and `/api/lyrics/search`."""
    if not text:
        return ""
    return "\n".join(" ".join(ln.casefold().replace("ё", "е").split()) for ln in text.splitlines())


def swap_keyboard_layout(raw: str) -> str | None:
    """Swaps pure-Latin or pure-Cyrillic text between QWERTY and ЙЦУКЕН layouts."""
    low = (raw or "").strip().lower()
    if not low:
        return None
    has_lat = any("a" <= ch <= "z" for ch in low)
    has_cyr = any("а" <= ch <= "я" or ch == "ё" for ch in low)
    if has_lat == has_cyr:
        return None
    return low.translate(_EN_TO_RU if has_lat else _RU_TO_EN)


def damerau_distance(a: str, b: str, max_dist: int) -> int:
    """Bounded Optimal String Alignment (Damerau-Levenshtein) distance; returns > max_dist when exceeded."""
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    if a == b:
        return 0
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev2 = [0] * (lb + 1)
    prev1 = list(range(lb + 1))
    curr = [0] * (lb + 1)
    for i in range(1, la + 1):
        curr[0] = i
        ca = a[i - 1]
        lo = max(1, i - max_dist)
        hi = min(lb, i + max_dist)
        if lo > 1:
            curr[lo - 1] = max_dist + 1
        row_min = max_dist + 1
        for j in range(lo, hi + 1):
            cb = b[j - 1]
            val = prev1[j - 1] + (0 if ca == cb else 1)
            d = prev1[j] + 1
            if d < val:
                val = d
            ins = curr[j - 1] + 1
            if ins < val:
                val = ins
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                tr = prev2[j - 2] + 1
                if tr < val:
                    val = tr
            curr[j] = val
            if val < row_min:
                row_min = val
        if hi < lb:
            curr[hi + 1] = max_dist + 1
        if row_min > max_dist:
            return max_dist + 1
        prev2, prev1, curr = prev1, curr, prev2
    return prev1[lb]


def fuzzy_word_edits(query_word: str, target_words: Sequence[str]) -> int | None:
    """Minimum edits to match `query_word` against any word in `target_words` (0 = exact/prefix/substring)."""
    qlen = len(query_word)
    for tw in target_words:
        if tw == query_word or tw.startswith(query_word) or (qlen >= 2 and query_word in tw):
            return 0
    limit = 0 if qlen <= 3 else (1 if qlen <= 6 else 2)
    if limit == 0:
        return None
    best = limit + 1
    for tw in target_words:
        d = damerau_distance(query_word, tw, min(limit, best - 1))
        if d < best:
            best = d
        if best > 0 and len(tw) > qlen:
            p0 = damerau_distance(query_word, tw[:qlen], min(limit, best - 1))
            if p0 < best:
                best = p0
            if best > 1 and len(tw) >= qlen + 1:
                p1 = damerau_distance(query_word, tw[: qlen + 1], min(limit, best - 1))
                if p1 < best:
                    best = p1
        if best == 0:
            return 0
    return best if best <= limit else None


def catalog_title_of(catalog: Mapping[str, object] | None) -> str | None:
    if not isinstance(catalog, Mapping):
        return None
    title = catalog.get("title")
    return title if isinstance(title, str) and title else None


def track_search_folded(
    artist: str | None,
    title: str | None,
    album: str | None = None,
    catalog: Mapping[str, object] | None = None,
) -> str:
    shown = fold_text(f"{artist or ''} {title or ''} {album or ''}")
    cat = fold_text(catalog_title_of(catalog))
    if cat and cat not in shown:
        return f"{shown} {cat}".strip()
    return shown


def album_search_folded(album_artist: str | None, title: str | None) -> str:
    return fold_text(f"{album_artist or ''} {title or ''}")


def album_split_key(title: str | None, album_artist: str | None) -> str | None:
    nt = normalize_title(title)
    norm_title = nt.latin or nt.text
    main = fold_text(main_artist(album_artist))
    if not (norm_title and main):
        return None
    qualifiers: list[str] = []
    v_kind, v_mod = version_signature(nt.version)
    if v_kind is not None:
        qualifiers.append(f"v:{v_kind}:{v_mod}" if v_mod else f"v:{v_kind}")
    else:
        raw_title = title or ""
        if _SPLIT_REMIX_LP_RE.search(raw_title):
            qualifiers.append("lp:remixes")
        if _SPLIT_LIVE_LP_RE.search(raw_title):
            qualifiers.append("lp:live")
        if _SPLIT_SPEED_LP_RE.search(raw_title):
            qualifiers.append("lp:speed")
    if clean_edition_marker(title) is False:
        qualifiers.append("clean")
    if nt.version:
        for marker in _OST_QUAL_RE.findall(nt.version):
            qualifiers.append(f"q:{''.join(marker.casefold().split())}")
    key_title = f"{norm_title}|{'|'.join(qualifiers)}" if qualifiers else norm_title
    return f"{key_title}{_SPLIT_SEP}{main}"
