"""Pure math comparison of stored lyrics against Whisper vocal transcripts (zero DB / Tidy dependencies)."""

from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from typing import Literal

import pykakasi

SIMILARITY_SAME = 0.40
SIMILARITY_WRONG = 0.14
MIN_WHISPER_TOKENS = 12
MIN_WHISPER_UNIQUE = 6
MIN_VOCAL_RATIO_WRONG = 0.12

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_JP_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_CYR_ALPHA_RE = re.compile(r"[Ѐ-ӿ]")
_LAT_ALPHA_RE = re.compile(r"[a-z]")
_WORD_RE = re.compile(r"[\w']+", re.UNICODE)
_ALNUM_WORD_RE = re.compile(r"\w+", re.UNICODE)
_CYR_TO_PHONETIC_LAT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "",
    "э": "e", "ю": "yu", "я": "ya", "і": "i", "ї": "yi", "є": "ye", "ґ": "g", "ў": "u",
    "ә": "a", "ғ": "g", "қ": "k", "ң": "ng", "ө": "o", "ұ": "u", "ү": "u", "һ": "h",
})
_EN_TRANSLATION_MARKERS = frozenset({
    "the", "and", "you", "your", "that", "with", "from", "this", "have", "what", "when", "where",
    "dont", "cant", "will", "into", "just", "know", "like", "never", "about", "there", "their",
})
_VOCAL_STOPWORDS = frozenset({
    "the", "and", "you", "your", "for", "with", "that", "this", "from", "are", "was", "were", "have", "has",
    "had", "not", "but", "all", "can", "will", "just", "dont", "cant", "wont", "im", "ive", "its", "out",
    "what", "when", "where", "who", "how", "why", "yeah", "oh", "ooh", "baby", "love", "like", "know", "now",
    "меня", "тебя", "себя", "тебе", "мне", "мной", "тобой", "нами", "вами", "него", "неё", "них", "этот",
    "эта", "это", "эти", "того", "тому", "этом", "быть", "были", "была", "было", "будет", "буду", "есть",
    "если", "когда", "чтобы", "потому", "только", "даже", "уже", "еще", "ещё", "все", "всё", "всех", "всем",
    "как", "так", "там", "тут", "где", "кто", "что", "чем", "или", "для", "без", "под", "над", "при", "про",
    "через", "между", "снова", "опять", "просто", "очень", "может", "надо", "нужно", "знаю", "хочу",
})
_HALLUCINATION_RE = re.compile(
    r"(?:"
    r"субтитр\w*\s+(?:с?делал|создавал|подготовил|добавил)\w*"
    r"|редактор\s+субтитр\w*"
    r"|dimatorzok"
    r"|продолжение\s+следует"
    r"|подписывайтесь\s+на\s+(?:мой\s+)?канал"
    r"|спасибо\s+за\s+просмотр"
    r"|thanks?\s+for\s+watching"
    r"|please\s+subscribe"
    r"|like\s+and\s+subscribe"
    r"|ご\s*視\s*聴\s*あ\s*り\s*が\s*と\s*う"
    r"|チャンネル登録(?:よろしく)?(?:お願いします)?"
    r"|作詞作曲編曲[^\s]*"
    r"|mbc\s*뉴스"
    r")",
    re.I,
)

MatchBucket = Literal["same", "grey", "wrong", "unusable"]


@lru_cache(maxsize=1)
def _kakasi() -> pykakasi.kakasi:
    return pykakasi.kakasi()


def _to_romaji(text: str) -> str:
    """Convert Japanese Hiragana/Katakana/Kanji text to space-separated Hepburn Romaji via `pykakasi`."""
    if not _JP_RE.search(text):
        return text
    parts = [str(item.get("hepburn") or "") for item in _kakasi().convert(text)]
    return " ".join(p.strip() for p in parts if p.strip())


def _cjk_ratio(text: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    return len(_CJK_RE.findall(text)) / len(letters)


def _script_ratios(text: str) -> tuple[float, float]:
    """Return `(cyrillic_ratio, latin_ratio)` among alphabetic characters in lowercased `text`."""
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0, 0.0
    n = len(letters)
    return len(_CYR_ALPHA_RE.findall(text)) / n, len(_LAT_ALPHA_RE.findall(text)) / n


def _to_phonetic_latin(text: str) -> str:
    folded = text.translate(_CYR_TO_PHONETIC_LAT)
    for src, dst in (("shch", "sch"), ("kh", "h"), ("zh", "j"), ("q", "k"), ("x", "ks")):
        folded = folded.replace(src, dst)
    return folded


def is_whisper_auto_translation(lyrics_lines: list[str], cleaned_w: list[str]) -> bool:
    """True when stored lyrics are Cyrillic/Russian while Whisper output is an English auto-translation."""
    l_raw = " ".join(lyrics_lines).casefold().replace("ё", "е")
    w_raw = " ".join(cleaned_w).casefold().replace("ё", "е")
    l_cyr, l_lat = _script_ratios(l_raw)
    w_cyr, w_lat = _script_ratios(w_raw)
    if l_cyr >= 0.60 and l_lat < 0.20 and w_lat >= 0.75 and w_cyr < 0.05:
        w_toks = {t.replace("'", "") for t in _WORD_RE.findall(w_raw)}
        if len(w_toks & _EN_TRANSLATION_MARKERS) >= 2:
            return True
    return False


def distinctive_word_overlap(
    lyrics_lines: list[str],
    whisper_lines: list[str],
    *,
    title: str = "",
    cleaned_w: list[str] | None = None,
) -> tuple[float, int]:
    """Stopword-free and title-free distinctive content-word overlap `(ratio, matched_words)`.

    Distinguishes the right song with an intro/preview offset from another song by the same artist.
    """
    cleaned_w = cleaned_w if cleaned_w is not None else strip_whisper_hallucinations(whisper_lines)
    if not is_whisper_usable(whisper_lines, cleaned=cleaned_w):
        return 0.0, 0
    l_raw = " ".join(lyrics_lines).casefold().replace("ё", "е")
    w_raw = " ".join(cleaned_w).casefold().replace("ё", "е")
    if _cjk_ratio(l_raw) >= 0.25 or _cjk_ratio(w_raw) >= 0.25:
        score, _ = vocal_lyrics_similarity(lyrics_lines, whisper_lines, cleaned_w=cleaned_w)
        return score, 0
    l_cyr, l_lat = _script_ratios(l_raw)
    w_cyr, w_lat = _script_ratios(w_raw)
    if (l_cyr >= 0.25 and w_lat >= 0.25 and w_cyr < 0.15) or (w_cyr >= 0.25 and l_lat >= 0.25 and l_cyr < 0.15):
        l_raw = _to_phonetic_latin(l_raw)
        w_raw = _to_phonetic_latin(w_raw)
    title_words = {t.replace("'", "") for t in _WORD_RE.findall(title.casefold().replace("ё", "е")) if len(t) >= 3}
    excluded = _VOCAL_STOPWORDS | title_words
    l_words = {w for raw in _WORD_RE.findall(l_raw) if len(w := raw.replace("'", "")) >= 4 and w not in excluded}
    w_words = {w for raw in _WORD_RE.findall(w_raw) if len(w := raw.replace("'", "")) >= 4 and w not in excluded}
    if not l_words or not w_words:
        return 0.0, 0
    l_stems = {w[:5] for w in l_words if len(w) >= 6}
    matched = 0
    for ww in w_words:
        if ww in l_words or (len(ww) >= 6 and ww[:5] in l_stems):
            matched += 1
    denom = min(len(l_words), len(w_words))
    return round(matched / denom, 4), matched


def _ngrams(text: str, n: int) -> set[str]:
    if len(text) < n:
        return {text} if text else set()
    return {text[i : i + n] for i in range(len(text) - n + 1)}


def is_hallucination_line(text: str) -> bool:
    """True for known Whisper YouTube-subtitle boilerplate hallucinations."""
    return bool(_HALLUCINATION_RE.search(text))


def strip_whisper_hallucinations(lines: list[str]) -> list[str]:
    """Remove boilerplate Whisper hallucination segments and collapse 3+ consecutive identical loop lines."""
    out: list[str] = []
    prev_norm = ""
    streak = 0
    for line in lines:
        cleaned = _HALLUCINATION_RE.sub("", line).strip(" -–—.,:;!?/\\")
        if not cleaned:
            continue
        norm = " ".join(_WORD_RE.findall(cleaned.casefold()))
        if norm and norm == prev_norm:
            streak += 1
            if streak >= 2:
                continue
        else:
            prev_norm = norm
            streak = 0
        out.append(cleaned)
    return out


def is_looping_hallucination(whisper_lines: list[str]) -> bool:
    """True when Whisper got stuck repeating a short phrase (low lexical diversity or dominant n-gram loop)."""
    raw = " ".join(whisper_lines).casefold().replace("ё", "е")
    if _cjk_ratio(raw) >= 0.25:
        chars = [ch for ch in raw if ch.isalnum()]
        if len(chars) >= 24 and len(set(chars)) / len(chars) < 0.18:
            return True
        bigrams = ["".join(chars[i : i + 2]) for i in range(len(chars) - 1)]
        if len(bigrams) >= 20:
            top_count = Counter(bigrams).most_common(1)[0][1]
            if top_count >= 10 and top_count / len(bigrams) >= 0.35:
                return True
        return False
    toks = _WORD_RE.findall(raw)
    if len(toks) < MIN_WHISPER_TOKENS:
        return False
    if len(set(toks)) / len(toks) < 0.22:
        return True
    if len(toks) >= 16:
        for n in (2, 3):
            grams = [tuple(toks[i : i + n]) for i in range(len(toks) - n + 1)]
            top_count = Counter(grams).most_common(1)[0][1]
            if top_count >= 6 and top_count / len(grams) >= 0.40:
                return True
    return False


def is_whisper_usable(whisper_lines: list[str], *, cleaned: list[str] | None = None) -> bool:
    """True when the cleaned Whisper transcript has enough real, non-repetitive content to judge stored lyrics."""
    if is_looping_hallucination(whisper_lines):
        return False
    cleaned = cleaned if cleaned is not None else strip_whisper_hallucinations(whisper_lines)
    if cleaned != whisper_lines and is_looping_hallucination(cleaned):
        return False
    raw = " ".join(cleaned).casefold().replace("ё", "е")
    if _cjk_ratio(raw) >= 0.25:
        chars = [ch for ch in raw if ch.isalnum()]
        return len(chars) >= 16 and len(set(chars)) >= 6
    toks = _WORD_RE.findall(raw)
    return len(toks) >= MIN_WHISPER_TOKENS and len(set(toks)) >= MIN_WHISPER_UNIQUE


def vocal_lyrics_similarity(
    lyrics_lines: list[str],
    whisper_lines: list[str],
    *,
    cleaned_w: list[str] | None = None,
) -> tuple[float, bool]:
    """Return `(containment_score, cross_script_cjk)` between stored lyrics and Whisper transcript."""
    cleaned_w = cleaned_w if cleaned_w is not None else strip_whisper_hallucinations(whisper_lines)
    l_raw = " ".join(lyrics_lines).casefold().replace("ё", "е")
    w_raw = " ".join(cleaned_w).casefold().replace("ё", "е")
    l_cjk, w_cjk = _cjk_ratio(l_raw), _cjk_ratio(w_raw)
    cross_script_cjk = (l_cjk >= 0.25) != (w_cjk >= 0.25)
    if l_cjk >= 0.25 and w_cjk >= 0.25:
        l_clean = "".join(_ALNUM_WORD_RE.findall(l_raw))
        w_clean = "".join(_ALNUM_WORD_RE.findall(w_raw))
        g_l, g_w = _ngrams(l_clean, 2), _ngrams(w_clean, 2)
    else:
        if cross_script_cjk:
            if w_cjk >= 0.25 and _JP_RE.search(w_raw):
                w_raw = _to_romaji(w_raw).casefold()
            elif l_cjk >= 0.25 and _JP_RE.search(l_raw):
                l_raw = _to_romaji(l_raw).casefold()
        else:
            l_cyr, l_lat = _script_ratios(l_raw)
            w_cyr, w_lat = _script_ratios(w_raw)
            if (l_cyr >= 0.25 and w_lat >= 0.25 and w_cyr < 0.15) or (w_cyr >= 0.25 and l_lat >= 0.25 and l_cyr < 0.15):
                cross_script_cjk = True
                l_raw = _to_phonetic_latin(l_raw)
                w_raw = _to_phonetic_latin(w_raw)
        l_clean = " ".join(_WORD_RE.findall(l_raw))
        w_clean = " ".join(_WORD_RE.findall(w_raw))
        g_l, g_w = _ngrams(l_clean, 4), _ngrams(w_clean, 4)
    denom = min(len(g_l), len(g_w))
    if denom == 0:
        return 0.0, cross_script_cjk
    return round(len(g_l & g_w) / denom, 4), cross_script_cjk


def classify_match(
    lyrics_lines: list[str],
    whisper_lines: list[str],
    *,
    vocal_ratio: float | None = None,
    cleaned_w: list[str] | None = None,
) -> tuple[MatchBucket, float]:
    """Classify a `(lyrics, whisper)` pair into `same`, `grey`, `wrong`, or `unusable` plus its similarity score."""
    if not lyrics_lines or (vocal_ratio is not None and vocal_ratio < 0.08):
        return "unusable", 0.0
    cleaned_w = cleaned_w if cleaned_w is not None else strip_whisper_hallucinations(whisper_lines)
    if not is_whisper_usable(whisper_lines, cleaned=cleaned_w):
        return "unusable", 0.0
    if is_whisper_auto_translation(lyrics_lines, cleaned_w):
        return "unusable", 0.0
    score, cross_script = vocal_lyrics_similarity(lyrics_lines, whisper_lines, cleaned_w=cleaned_w)
    if score >= SIMILARITY_SAME:
        return "same", score
    if score < SIMILARITY_WRONG and not cross_script:
        if vocal_ratio is not None and (
            vocal_ratio < MIN_VOCAL_RATIO_WRONG
            or (vocal_ratio < 0.20 and len(cleaned_w) <= 8)
        ):
            return "grey", score
        return "wrong", score
    return "grey", score
