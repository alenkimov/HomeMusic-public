"""Deterministic stripping of ad lines, watermarks, URLs, and edge credit blocks from lyrics."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

_WORD_RE = re.compile(r"[\w']+", re.UNICODE)

STRONG_JUNK_RE = re.compile(
    r"https?://|www\.|\bt\.me/|\b(?:vk\.com|vk\.cc|youtu\.be|youtube\.com|instagram\.com|tiktok\.com|boosty\.to|patreon\.com|genius\.com)\b"
    r"|\b[\w-]{2,}\.(?:com|ru|net|org|me|io|su|рф|fm|to|cc)(?:/\S*)?(?=\s|$)"
    r"|^\s*\d+\s*contributors?\b|\bembed\s*$|^\s*you might also like\s*$|\bget tickets\b|^\s*see .{2,40} live\s*$"
    r"|lyrics (?:provided|powered|licensed) by|^\s*(?:paroles|текст песни|перевод песни)\b.{0,80}$"
    r"|\b(?:musixmatch|lyricfind|megalyrics|amalgama-lab)\b|^\s*translations?\s*$"
    r"|^\s*(?:synced|synchronized|synchronised|lrc|timed|subtitles?|тайминг|синхронизаци\w*|текст\s+добавил\w*|источник)\s*(?:by|от|[:：—–-])\s*\S.{0,80}$",
    re.I,
)

_ROLE = (
    r"lyrics?|words|music|vocals?|vo|composed|composer|compositor|composition|arranged|arrangement|arranger|arr"
    r"|written|writer|writers|songwriters?|produced|producers?|production|prod\.?|beat|mix(?:ed)?|mixing"
    r"|mastered|mastering|recorded|recording|engineer(?:ed)?|guitars?|bass|drums|piano|keyboards?"
    r"|synth(?:esizer)?s?|strings|programming|illust(?:ration)?|art(?:work)?|movie|video|mv|animation|original"
    r"|tuning|lyric(?:ist|st)|translat(?:ion|ed)|autor|author|artist|title|album|by"
    r"|作\s*[词詞曲]|编\s*曲|編\s*曲|制\s*作\s*人|混\s*音|母\s*带|歌|唄|ボーカル|イラスト|動画|調声"
    r"|слова|музыка|автор(?:\s+текста)?|вокал|аранжировка|сведение|мастеринг|продюсер|бит"
)
_COLON_CREDIT_PAT = (
    rf"\s*(?:{_ROLE})(?:\s*(?:,|&|/|and|и)\s*(?:{_ROLE}))*(?:\s+by)?\s*[:：]\s*\S.{{0,320}}"
)
_PHRASE_CREDIT_PAT = (
    r"\s*(?:автор\s+текста(?:\s+и\s+музыки)?|слова\s+и\s+музыка|музыка\s+и\s+слова|текст\s+и\s+музыка)\s*[-–—:：]\s*\S.{0,320}"
)
_BY_CREDIT_PAT = (
    r"\s*(?i:(?:lyrics?|written|composed|produced|prod\.?|arranged|mixed|mastered)\s+by)\b(?:\s*[-–—:：]\s*|\s+)[A-ZА-ЯЁ]\S.{0,320}"
)
_COLON_CREDIT_RE = re.compile(rf"^{_COLON_CREDIT_PAT}$", re.I)
_PHRASE_CREDIT_RE = re.compile(rf"^{_PHRASE_CREDIT_PAT}$", re.I)
_BY_CREDIT_RE = re.compile(rf"^{_BY_CREDIT_PAT}$")
CREDIT_LINE_RE = re.compile(
    rf"^(?:(?i:{_COLON_CREDIT_PAT})|(?i:{_PHRASE_CREDIT_PAT})|{_BY_CREDIT_PAT})$"
)

_SECTION_WORD = (
    r"(?:verse|chorus|hook|bridge|intro|outro|pre-?chorus|post-?chorus|refrain|interlude|skit|solo|instrumental|part|strophe"
    r"|куплет|припев|интро|аутро|бридж|проигрыш|вступление|концовка)"
)
SECTION_HEADER_RE = re.compile(
    rf"^\s*(?:[\[\(（【]\s*{_SECTION_WORD}(?:\s*[\d#№ivx]+)?(?:\s*[:：\-–—]\s*[^\]\)）】]{{1,50}})?\s*[\]\)）】]"
    rf"|{_SECTION_WORD}(?:\s*[\d#№ivx]+)?\s*[:：])\s*$",
    re.I,
)

_TITLE_BANNER_SEP_RE = re.compile(r"\s+[-–—]\s+")
_SPACED_DASH_RE = re.compile(r"\s+[-–—]\s*|\s*[-–—]\s+")
_CONCAT_TITLE_RE = re.compile(r"[A-Z][a-z]*[A-Z][a-z]+")
_BANNER_TAG_RE = re.compile(
    r"[\(（\[].*(?:remix|remaster|soundtrack|explicit|version|edit|ost|live|acoustic|instrumental|from\s+[\"“]|feat\.|[\u4e00-\u9fff\u3040-\u30ff])",
    re.I,
)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_ALNUM_RE = re.compile(r"[^\W_]+", re.UNICODE)
_PAREN_CUT_RE = re.compile(r"[\(（\[]")
_SLASH_BLOCK_BRACKETS = "《》「」【】"
_PASCAL_PAIR_RE = re.compile(r"[A-ZА-ЯЁ][a-zа-яё]+[A-ZА-ЯЁ][a-zа-яё]+")
_DIGITS_ONLY_RE = re.compile(r"[\d\s.,\-]+")
_NAME_PARTICLES = frozenset({
    "van", "der", "den", "de", "la", "le", "da", "di", "del", "dos", "du",
    "von", "zu", "al", "el", "bin", "ibn", "mc", "mac", "o", "st", "jr", "sr", "and", "&",
})

EDGE_PROMO_RE = re.compile(
    r"(?:@\w{3,}"
    r"|\bподпиш(?:ись|итесь)\b|\bподписывай(?:ся|тесь)\b"
    r"|\bнаш\s+(?:телеграм|telegram|тг|канал|паблик|чат)\b"
    r"|\bбольше\s+(?:текстов|треков|музыки)\s+(?:в|на)\b"
    r"|\bsubscribe\s+to\b|\blike\s+and\s+subscribe\b|\bfollow\s+@"
    r"|^\s*\[?\s*реклама\b.*\]?\s*$"
    r"|\bпромокод\b|\bpromo\s*code\b|\bспонсор\s+(?:выпуска|трека|канала)\b)",
    re.I,
)


@dataclass(frozen=True)
class CleanedLyrics:
    lines_json: list[dict[str, object]] | None
    plain: str | None
    lines_text: list[str]
    stripped_ads: list[str]


def _norm(text: str) -> str:
    return " ".join(_WORD_RE.findall(text.casefold().replace("ё", "е")))


def _alnum_key(text: str) -> str:
    return "".join(_ALNUM_RE.findall(text.casefold().replace("ё", "е")))


def _is_credit_line(text: str) -> bool:
    if not text or len(text) > 360:
        return False
    if _PHRASE_CREDIT_RE.match(text):
        parts = re.split(r"[-–—:：]", text, maxsplit=1)
    elif _COLON_CREDIT_RE.match(text):
        parts = re.split(r"[:：]", text, maxsplit=1)
    elif _BY_CREDIT_RE.match(text):
        parts = re.split(r"\bby\b(?:\s*[-–—:：]\s*|\s+)", text, maxsplit=1, flags=re.I)
    else:
        return False
    if len(parts) < 2:
        return False
    val = parts[1].strip()
    return bool(val) and len(val) <= 320 and len(val.split()) <= 35 and not val.endswith(("?", "!"))


def _is_name_token(tok: str) -> tuple[bool, bool]:
    core = tok.strip("\"'«»„“”()[].,")
    if not core:
        return False, False
    if core.casefold().rstrip(".") in _NAME_PARTICLES:
        return True, False
    if "." in core:
        subparts = [p for p in core.split(".") if p]
        if subparts and all(p[0].isalpha() and p[0].isupper() for p in subparts):
            return True, True
        return False, False
    if core[0] in ("!", "$") and len(core) >= 2 and any(ch.isalpha() for ch in core):
        return True, any(ch.isupper() for ch in core)
    if core[0].isalpha() and core[0].isupper():
        return True, True
    return False, False


def _analyze_name_segment(seg: str) -> tuple[bool, bool]:
    if not (2 <= len(seg) <= 60) or _DIGITS_ONLY_RE.fullmatch(seg):
        return False, False
    tokens = seg.split()
    if not (1 <= len(tokens) <= 6):
        return False, False
    cap_count = 0
    for tok in tokens:
        valid, is_cap = _is_name_token(tok)
        if not valid:
            return False, False
        if is_cap:
            cap_count += 1
    is_pascal = len(tokens) == 1 and bool(_PASCAL_PAIR_RE.search(seg))
    return True, (cap_count >= 2 or is_pascal)


def _is_songwriter_slash_list(text: str) -> bool:
    if not text or len(text) > 260 or text.endswith(("?", "!")) or "://" in text:
        return False
    if any(ch in text for ch in _SLASH_BLOCK_BRACKETS):
        return False
    segments = [seg.strip() for seg in text.split("/") if seg.strip()]
    if len(segments) < 3 or text.count("/") < 2:
        return False
    norm_segs = {seg.strip("\"'«»„“”.").casefold() for seg in segments}
    if len(norm_segs) < 2:
        return False
    multi_or_pascal = 0
    for seg in segments:
        valid, is_strong = _analyze_name_segment(seg)
        if not valid:
            return False
        if is_strong:
            multi_or_pascal += 1
    return multi_or_pascal >= 2


def _looks_like_artist_slash_tail(right: str) -> bool:
    parts = [p.strip() for p in right.split("/") if p.strip()]
    if len(parts) < 2:
        return False
    for part in parts:
        if len(part.split()) > 6 or part.endswith(("?", "!")):
            return False
        first = part.lstrip("\"'«»„“”([")
        if not first:
            return False
        if not (first[0].isupper() or first[0] in "!$" or _CJK_RE.match(first[0])):
            return False
    return True


def _banner_splits(text: str) -> list[tuple[str, str]]:
    spaced = [
        (text[: m.start()].strip(), text[m.end() :].strip())
        for m in _SPACED_DASH_RE.finditer(text)
    ]
    spaced = [(left, right) for left, right in spaced if left and right]
    if spaced:
        return spaced
    raw = [
        (text[: m.start()].strip(), text[m.end() :].strip())
        for m in re.finditer(r"[-–—]", text)
    ]
    return [(left, right) for left, right in raw if left and right]


def _is_title_artist_banner(
    text: str,
    *,
    track_title: str | None = None,
    track_artist: str | None = None,
) -> bool:
    if not text or len(text) > 200 or text.endswith(("?", "!")):
        return False
    splits = _banner_splits(text)
    if not splits:
        return False

    t_full = _alnum_key(track_title) if track_title else ""
    t_core = _alnum_key(_PAREN_CUT_RE.split(track_title, maxsplit=1)[0]) if track_title else ""
    a_full = _alnum_key(track_artist) if track_artist else ""
    artist_parts = (
        [_alnum_key(p) for p in re.split(r"[/,&]|\bfeat\.?\b|\bft\.?\b", track_artist, flags=re.I) if _alnum_key(p)]
        if track_artist
        else []
    )

    for left, right in splits:
        if t_core and a_full:
            left_full = _alnum_key(left)
            left_core = _alnum_key(_PAREN_CUT_RE.split(left, maxsplit=1)[0])
            right_full = _alnum_key(right)
            right_parts = [_alnum_key(_PAREN_CUT_RE.split(p, maxsplit=1)[0]) for p in re.split(r"[/,&]", right)]
            title_ok = bool(
                left_core
                and (
                    left_core in (t_core, t_full)
                    or left_full in (t_core, t_full)
                    or (len(t_core) >= 4 and (t_core in left_full or left_core in t_full))
                )
            )
            artist_ok = bool(
                right_full
                and (
                    a_full in right_full
                    or right_full in a_full
                    or any(ap in right_full or rp == ap for ap in artist_parts if len(ap) >= 2 for rp in right_parts if rp)
                )
            )
            if title_ok and artist_ok:
                return True

        left_head = _PAREN_CUT_RE.split(left, maxsplit=1)[0].strip()
        if (
            " " not in left_head
            and _CONCAT_TITLE_RE.search(left_head)
            and ("(" in left or "（" in left or "/" in right or _CJK_RE.search(right))
            and 1 <= len(right.split()) <= 10
        ):
            return True

        if len(right.split()) <= 16 and (_BANNER_TAG_RE.search(left) or ("/" in right and _looks_like_artist_slash_tail(right))):
            return True
    return False


def is_section_header(text: str) -> bool:
    return bool(SECTION_HEADER_RE.match(text.strip()))


def find_junk_indices(
    lines: list[str],
    *,
    track_title: str | None = None,
    track_artist: str | None = None,
) -> list[int]:
    """Return sorted 0-based indices of strong junk, edge credits/banners, and non-repeated edge promo lines."""
    if not lines:
        return []

    drop: set[int] = set()
    non_empty = [i for i, raw in enumerate(lines) if raw.strip()]
    if not non_empty:
        return []

    for i in non_empty:
        if STRONG_JUNK_RE.search(lines[i].strip()):
            drop.add(i)

    head_indices = non_empty[:6]
    first_idx = head_indices[0]
    first_txt = lines[first_idx].strip()
    if (
        len(non_empty) >= 3
        and first_idx not in drop
        and not is_section_header(first_txt)
        and not _is_credit_line(first_txt)
    ):
        first_norm = _norm(first_txt)
        repeats = sum(1 for j in non_empty[1:] if _norm(lines[j]) == first_norm)
        if repeats == 0 and (
            _is_title_artist_banner(first_txt, track_title=track_title, track_artist=track_artist)
            or (
                len(head_indices) >= 2
                and _is_credit_line(lines[head_indices[1]].strip())
                and len(first_txt) <= 80
                and _TITLE_BANNER_SEP_RE.search(first_txt)
            )
        ):
            drop.add(first_idx)

    # Leading credit & slash-list block (stop on first real sung line so middle lines like `Music: ...` stay intact)
    for pos, i in enumerate(head_indices):
        if i in drop:
            continue
        txt = lines[i].strip()
        if is_section_header(txt):
            continue
        if _is_credit_line(txt) or (pos < 2 and _is_songwriter_slash_list(txt)):
            drop.add(i)
            continue
        break

    # Trailing credit & slash-list block
    for tail_pos, i in enumerate(reversed(non_empty[-4:])):
        if i in drop:
            continue
        txt = lines[i].strip()
        if is_section_header(txt):
            continue
        if _is_credit_line(txt) or (tail_pos < 2 and _is_songwriter_slash_list(txt)):
            drop.add(i)
            continue
        break

    remaining = [i for i in non_empty if i not in drop]
    if len(remaining) >= 3:
        for i in remaining[:2] + remaining[-2:]:
            if _is_songwriter_slash_list(lines[i].strip()):
                drop.add(i)
        remaining = [i for i in non_empty if i not in drop]

    if len(remaining) >= 4:
        norm_counts = Counter(_norm(lines[i]) for i in remaining if _norm(lines[i]))
        edge_candidates = set(remaining[:2] + remaining[-2:])
        for i in edge_candidates:
            txt = lines[i].strip()
            norm = _norm(txt)
            if EDGE_PROMO_RE.search(txt) and norm_counts.get(norm, 0) <= 1:
                drop.add(i)

    # Never wipe out the entire text if a 1-2 line stub matched everything
    if len(drop) >= len(non_empty):
        return []
    return sorted(drop)


def clean_lyrics_payload(
    lines_json: list[dict[str, object]] | None,
    plain: str | None,
    *,
    track_title: str | None = None,
    track_artist: str | None = None,
) -> CleanedLyrics:
    """Strip ad watermarks, URLs, and edge credits/promos from either timed `lines_json` or `plain` text."""
    if lines_json:
        raw_texts = [str(item.get("text") or "") for item in lines_json]
        drop_set = set(find_junk_indices(raw_texts, track_title=track_title, track_artist=track_artist))
        kept_json: list[dict[str, object]] = []
        kept_texts: list[str] = []
        stripped: list[str] = []
        for idx, item in enumerate(lines_json):
            txt = str(item.get("text") or "").strip()
            if idx in drop_set:
                if txt:
                    stripped.append(txt)
                continue
            if txt and is_section_header(txt):
                continue
            kept_json.append(item)
            if txt:
                kept_texts.append(txt)
        out_plain = "\n".join(kept_texts) if kept_texts else None
        return CleanedLyrics(
            lines_json=kept_json if kept_json else None,
            plain=out_plain,
            lines_text=kept_texts,
            stripped_ads=stripped,
        )

    raw_lines = (plain or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    drop_set = set(find_junk_indices(raw_lines, track_title=track_title, track_artist=track_artist))
    kept_raw: list[str] = []
    stripped_plain: list[str] = []
    for idx, line in enumerate(raw_lines):
        if idx in drop_set:
            if line.strip():
                stripped_plain.append(line.strip())
            continue
        if line.strip() and is_section_header(line):
            continue
        kept_raw.append(line)

    cleaned_str = "\n".join(kept_raw).strip()
    non_empty_texts = [ln.strip() for ln in cleaned_str.splitlines() if ln.strip()]
    return CleanedLyrics(
        lines_json=None,
        plain=cleaned_str or None,
        lines_text=non_empty_texts,
        stripped_ads=stripped_plain,
    )
