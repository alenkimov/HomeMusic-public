"""Lyrics formats → one shape: lines `{"t": ms, "text": str, "end"?: ms, "words"?: [{"t": ms, "text": str}]}`.

`t` is the start of the line; `words` are there only when the source times the parts of a line (a word-synced
text). A text without timings is kept as a plain string, not as lines.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

from app.lyrics.parse_rich import (
    _finalize_words,
    _is_opposite_agent,
    _normalize_opposite,
    parse_krc,
    parse_musixmatch_richsync,
    parse_spicy,
    parse_spotify,
    parse_ttml,
)
from app.models.lyrics import LyricsKind

__all__ = [
    "Line",
    "drop_credits",
    "has_timestamps",
    "is_instrumental",
    "kind_of",
    "load_lyricsfile",
    "parse_krc",
    "parse_lrc",
    "parse_lyricsfile",
    "parse_lyricsplus",
    "parse_musixmatch_richsync",
    "parse_spicy",
    "parse_spotify",
    "parse_ttml",
    "parse_yrc",
    "plain_of",
]

Line = dict[str, Any]

_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_WORD_RE = re.compile(r"<(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?>")
_META_RE = re.compile(r"^\[(ar|ti|al|by|offset|length|re|ve|la|au|id|tool|#)[^\]]*\]\s*$", re.I)
# NetEase heads its texts with the credits as timed lines: «作词 : …», «作曲 : …»
_CREDIT_RE = re.compile(r"^\s*(作词|作詞|作曲|编曲|編曲|制作人|混音|母带|词|曲|lyrics? by|composed by|arranged by|produced by)\s*[:：]", re.I)
_YRC_LINE_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
_YRC_WORD_RE = re.compile(r"\((\d+),(\d+),-?\d+\)([^(]*)")
# NetEase and other providers sometimes serve a 1-2 line placeholder instead of marking a track instrumental.
_INSTRUMENTAL_CJK = ("纯音乐", "純音樂", "没有填词", "沒有填詞", "无歌词", "無歌詞", "暂无歌词", "暫無歌詞", "纯伴奏", "純伴奏")
_INSTRUMENTAL_EXACT = frozenset({
    "instrumental", "instrumental track", "instrumental version", "instrumental music",
    "instrumental only", "instrumental break", "instrumental interlude",
    "this track is instrumental", "this song is instrumental",
    "no lyrics", "music only", "no vocals",
    "инструментал", "инструментальная музыка", "без слов", "без текста",
})
_HEADER_LINE_RE = re.compile(r"^[\[\(【《]\s*(текст песни|lyrics\b|song lyrics\b).+[\]\)】》]$", re.I)
_DECOR_RE = re.compile(r"[\[\]\(\)（）【】《》「」『』♪♫🎵🎶\*~_—–\-.,!?;:：，。！？\"'«»]+")


def _ms(m: str, s: str, frac: str | None) -> int:
    f = int((frac or "0").ljust(3, "0")[:3])
    return int(m) * 60_000 + int(s) * 1000 + f


def has_timestamps(text: str) -> bool:
    return bool(_TAG_RE.search(text or ""))


def parse_lrc(text: str) -> list[Line]:
    """LRC, with several stamps on a line and the enhanced `<mm:ss.xx>word` stamps."""
    out: list[Line] = []
    for raw in (text or "").splitlines():
        raw = raw.strip()
        if not raw or _META_RE.match(raw) or raw.startswith("{"):  # NetEase puts JSON credit lines in its LRC
            continue
        stamps = []
        pos = 0
        while (m := _TAG_RE.match(raw, pos)) is not None:
            stamps.append(_ms(*m.groups()))
            pos = m.end()
        if not stamps:
            continue
        body = raw[pos:].strip()
        words: list[dict[str, Any]] = []
        if _WORD_RE.search(body):
            parts = _WORD_RE.split(body)  # [before, m, s, f, text, m, s, f, text, ...]
            for i in range(1, len(parts) - 3, 4):
                w = parts[i + 3]
                if w.strip():
                    words.append({"t": _ms(parts[i], parts[i + 1], parts[i + 2]), "text": w})
            body = "".join(w["text"] for w in words).strip() or _WORD_RE.sub("", body).strip()
        for t in stamps:
            line: Line = {"t": t, "text": body}
            if len(words) > 1:
                line["words"] = words
            out.append(line)
    out.sort(key=lambda x: x["t"])
    return drop_credits(out)


def drop_credits(lines: list[Line]) -> list[Line]:
    """The credit lines a text starts with are not sung."""
    i = 0
    while i < len(lines) and i < 12 and _CREDIT_RE.match(lines[i]["text"]):
        i += 1
    return lines[i:]


def parse_yrc(text: str) -> list[Line]:
    """NetEase's word-timed format: `[start,dur](start,dur,0)word(start,dur,0)word…`."""
    out: list[Line] = []
    for raw in (text or "").splitlines():
        m = _YRC_LINE_RE.match(raw.strip())
        if not m:
            continue
        start, dur, body = int(m[1]), int(m[2]), m[3]
        raw_words: list[tuple[int, int | None, str, bool]] = []
        for wt_s, wdur_s, chunk in _YRC_WORD_RE.findall(body):
            if not chunk:
                continue
            wt, wdur = int(wt_s), int(wdur_s)
            if not chunk.strip():
                if raw_words:
                    pt, pe, ptxt, _ = raw_words[-1]
                    raw_words[-1] = (pt, pe, ptxt, True)
                continue
            raw_words.append((wt, wt + wdur if wdur > 0 else None, chunk, chunk.endswith((" ", "\t"))))
        words, text_ = _finalize_words(raw_words)
        if not text_:
            continue
        line: Line = {"t": start, "end": start + dur, "text": text_}
        if len(words) > 1 or any(w.get("end") for w in words):
            line["words"] = words
        out.append(line)
    return drop_credits(out)


def _parse_ms(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        raw = value.strip()
        if not raw or raw.lower() in {"null", "~"}:
            return None
        try:
            return int(raw)
        except ValueError:
            try:
                return int(float(raw))
            except ValueError:
                return None
    return None


def load_lyricsfile(text: str) -> list[Line]:
    """Load and parse LRCLIB / lrc.red YAML Lyricsfile keeping all scalars as strings.

    `yaml.BaseLoader` avoids YAML 1.1 implicit typing (`on`/`yes` → `True`, `off`/`no` → `False`, `null` → `None`).
    """
    return parse_lyricsfile(yaml.load(text, Loader=yaml.BaseLoader))


def parse_lyricsfile(doc: Any) -> list[Line]:
    """LRCLIB's Lyricsfile (YAML, already loaded): lines with `start_ms`, `end_ms` and `words`."""
    if not isinstance(doc, dict):
        return []
    out: list[Line] = []
    for ln in doc.get("lines") or []:
        if not isinstance(ln, dict):
            continue
        start_ms = _parse_ms(ln.get("start_ms"))
        raw_line_text = ln.get("text")
        line_text = "" if raw_line_text is None else str(raw_line_text).strip()
        if start_ms is None or not line_text:
            continue
        line: Line = {"t": start_ms, "text": line_text}
        if (end_ms := _parse_ms(ln.get("end_ms"))) is not None:
            line["end"] = end_ms
        raw_words: list[tuple[int, int | None, str, bool]] = []
        for w in ln.get("words") or []:
            if not isinstance(w, dict):
                continue
            st = _parse_ms(w.get("start_ms"))
            raw_word = w.get("text")
            if st is None or raw_word is None:
                continue
            txt = str(raw_word)
            if not txt.strip():
                continue
            en = _parse_ms(w.get("end_ms"))
            raw_words.append((st, en, txt, txt.endswith((" ", "\t"))))
        words, _ = _finalize_words(raw_words)
        if len(words) > 1 or any(w.get("end") for w in words):
            line["words"] = words
        out.append(line)
    out.sort(key=lambda x: x["t"])
    return out


def parse_lyricsplus(rows: Any) -> list[Line]:
    """LyricsPlus: lines `{time, duration, text, element: {singer}, syllabus: [{time, duration, text, isBackground}]}`."""
    out: list[Line] = []
    for ln in rows or []:
        if not isinstance(ln, dict) or not isinstance(ln.get("time"), (int, float)):
            continue
        fallback_text = str(ln.get("text") or "").strip()
        if not fallback_text:
            continue
        lead_raw: list[tuple[int, int | None, str, bool]] = []
        bg_raw: list[tuple[int, int | None, str, bool]] = []
        for w in ln.get("syllabus") or []:
            if not isinstance(w, dict) or not isinstance(w.get("time"), (int, float)) or not w.get("text"):
                continue
            txt = str(w["text"])
            if not txt.strip():
                continue
            st = int(w["time"])
            dur = w.get("duration")
            en = int(st + dur) if isinstance(dur, (int, float)) and dur > 0 else None
            entry = (st, en, txt, txt.endswith((" ", "\t")))
            if w.get("isBackground"):
                bg_raw.append(entry)
            else:
                lead_raw.append(entry)

        lead_words, lead_text = _finalize_words(lead_raw) if lead_raw else ([], fallback_text)
        text = lead_text or fallback_text
        line: Line = {"t": int(ln["time"]), "text": text}
        if isinstance(ln.get("duration"), (int, float)) and ln["duration"] > 0:
            line["end"] = int(ln["time"] + ln["duration"])
        if len(lead_words) > 1 or any(w.get("end") for w in lead_words):
            line["words"] = lead_words

        el = ln.get("element")
        singer = el.get("singer") if isinstance(el, dict) else None
        if _is_opposite_agent(str(singer) if singer else None):
            line["opposite"] = True

        if bg_raw:
            bg_words, bg_text = _finalize_words(bg_raw)
            if bg_text:
                bg_entry: Line = {"t": bg_words[0]["t"], "text": bg_text}
                bg_ends = [e for w in bg_words if isinstance(e := w.get("end"), int)]
                if bg_ends:
                    bg_entry["end"] = max(bg_ends)
                if len(bg_words) > 1 or any(w.get("end") for w in bg_words):
                    bg_entry["words"] = bg_words
                line["bg"] = [bg_entry]
        out.append(line)
    out.sort(key=lambda x: x["t"])
    return _normalize_opposite(out)


def kind_of(lines: list[Line] | None, plain: str | None) -> LyricsKind:
    if lines:
        return "word" if any(ln.get("words") for ln in lines) else "synced"
    return "plain" if (plain or "").strip() else "none"


def plain_of(lines: list[Line] | None, plain: str | None) -> str:
    """The text as a reader sees it (for a message, a search)."""
    if lines:
        return "\n".join(ln["text"] for ln in lines)
    return (plain or "").strip()


def _is_instrumental_line(text: str) -> bool:
    if any(mark in text for mark in _INSTRUMENTAL_CJK):
        return True
    cleaned = " ".join(_DECOR_RE.sub(" ", text).split()).casefold()
    return cleaned in _INSTRUMENTAL_EXACT


def is_instrumental(lines: list[Line] | None, plain: str | None) -> bool:
    """True when the whole parsed text is just an instrumental placeholder (e.g. NetEase «纯音乐，请欣赏»,
    «[Instrumental]»), not actual song lyrics."""
    parts = ([str(ln.get("text") or "").strip() for ln in lines if str(ln.get("text") or "").strip()]
             if lines else [ln.strip() for ln in (plain or "").splitlines() if ln.strip()])
    if not parts or len(parts) > 2 or sum(len(p) for p in parts) > 120:
        return False
    if len(parts) == 2 and _HEADER_LINE_RE.match(parts[0]) and _is_instrumental_line(parts[1]):
        return True
    return all(_is_instrumental_line(p) for p in parts)
