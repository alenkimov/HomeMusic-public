"""Translating lyrics, line for line, into the language a listener asks for.

Powered solely by the Hub's configured LLM (`LLM_*` in .env — local Ollama or cloud model: it understands song
structure, imagery, and slang). A song's lines repeat, so only the unique ones are sent; the result is verified
line for line. What language a text is in is told by its letters (`detect`) — a song already in the listener's
language is not sent anywhere.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any

import openai

from app.ai import llm as ai_llm
from app.errors import ExternalError

log = logging.getLogger(__name__)

# code -> (the name shown, the name a model is told)
LANGS: dict[str, tuple[str, str]] = {
    "ru": ("Русский", "Russian"), "en": ("English", "English"), "uk": ("Українська", "Ukrainian"),
    "be": ("Беларуская", "Belarusian"), "kk": ("Қазақша", "Kazakh"), "de": ("Deutsch", "German"),
    "fr": ("Français", "French"), "es": ("Español", "Spanish"), "it": ("Italiano", "Italian"),
    "pt": ("Português", "Portuguese"), "pl": ("Polski", "Polish"), "tr": ("Türkçe", "Turkish"),
    "ja": ("日本語", "Japanese"), "ko": ("한국어", "Korean"), "zh": ("中文", "Chinese (Simplified)"),
}
PROVIDERS = ("llm",)
TITLES = {"llm": "ИИ Хаба"}
LEGACY_TITLES = {"google": "Google Translate", "mymemory": "MyMemory"}

LLM_BATCH = 20  # lines per request: a small model loses count on more

_EN = frozenset("the and you that for with are this have not but what all your from they will one when there can "
                "love know just like don't it's i'm me my we be to of in is on so no oh".split())
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")


class TranslateError(ExternalError):
    """A translator failed (the message is user-facing, Russian)."""


def detect(text: str) -> str | None:
    """The language of a text by its letters: ja / ko / zh / ru / uk / en, or None when it cannot be told (a Latin
    text that is not English: French, Spanish, romaji...). A few foreign lines in a song do not change it."""
    counts = {"kana": 0, "hangul": 0, "han": 0, "cyr": 0, "latin": 0}
    for ch in text:
        if not ch.isalpha():
            continue
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF or 0xFF66 <= o <= 0xFF9D:
            counts["kana"] += 1
        elif 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF:
            counts["hangul"] += 1
        elif 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
            counts["han"] += 1
        elif 0x0400 <= o <= 0x04FF:
            counts["cyr"] += 1
        elif "LATIN" in unicodedata.name(ch, ""):
            counts["latin"] += 1
    total = sum(counts.values())
    if not total:
        return None
    # Japanese is written with Chinese characters too: some kana among them is enough
    if counts["kana"] >= 0.08 * total:
        return "ja"
    top = max(counts, key=lambda k: counts[k])
    if counts[top] < 0.6 * total:
        return None
    if top == "hangul":
        return "ko"
    if top == "han":
        return "zh"
    if top == "cyr":
        return "uk" if sum(text.count(c) for c in "іїєґІЇЄҐ") >= 3 else "ru"
    if top == "latin":
        words = [w.lower() for w in _WORD.findall(text)]
        known = sum(1 for w in words if w in _EN)
        return "en" if words and known >= 0.18 * len(words) else None
    return None


LANG_SHARE = 0.15  # of a song's lines: less is a borrowed phrase, not a language of the song
LANG_LINES = 3


def languages(text: str) -> list[str]:
    """Every language a song is sung in, the main one first: a Japanese song with English verses is both. A line
    is told by its letters; the Latin lines together are English or (other languages are not told) nothing."""
    lines = [x for x in text.splitlines() if any(ch.isalpha() for ch in x)]
    if not lines:
        return []
    kinds: dict[str, list[str]] = {}
    for line in lines:
        c = {"kana": 0, "hangul": 0, "han": 0, "cyr": 0, "latin": 0}
        for ch in line:
            if not ch.isalpha():
                continue
            o = ord(ch)
            if 0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF or 0xFF66 <= o <= 0xFF9D:
                c["kana"] += 1
            elif 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF:
                c["hangul"] += 1
            elif 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
                c["han"] += 1
            elif 0x0400 <= o <= 0x04FF:
                c["cyr"] += 1
            elif "a" <= ch.lower() <= "z" or "LATIN" in unicodedata.name(ch, ""):
                c["latin"] += 1
        top = "kana" if c["kana"] else max(c, key=lambda k: c[k])
        if c[top]:
            kinds.setdefault(top, []).append(line)
    if "kana" in kinds and "han" in kinds:  # lines of kanji alone, in a Japanese song, are Japanese
        kinds["kana"] += kinds.pop("han")
    found: list[tuple[int, str]] = []
    for kind, got in kinds.items():
        if len(got) < LANG_LINES or len(got) < LANG_SHARE * len(lines):
            continue
        joined = "\n".join(got)
        if kind == "kana":
            code: str | None = "ja"
        elif kind == "hangul":
            code = "ko"
        elif kind == "han":
            code = "zh"
        elif kind == "cyr":
            code = "uk" if sum(joined.count(ch) for ch in "іїєґІЇЄҐ") >= 3 else "ru"
        else:
            words = [w.lower() for w in _WORD.findall(joined)]
            code = "en" if words and sum(1 for w in words if w in _EN) >= 0.18 * len(words) else None
        if code:
            found.append((len(got), code))
    return [code for _, code in sorted(found, reverse=True)]


def _same_shape(got: list[str] | None, want: int) -> bool:
    return isinstance(got, list) and len(got) == want and all(isinstance(x, str) for x in got)


SYSTEM = """You translate song lyrics into {language}.
You are given the lines of a song as a numbered list. Translate every line into {language}:
- by meaning, in natural {language}, the way a good subtitle would: keep the mood, the imagery and the slang;
- one line in, one line out, in the same order: never merge, split, drop or add lines;
- a line that is already {language}, a name, or a sound («la la la», «oh») stays as it is;
- no notes, no transliteration, no quotes around the lines.
Answer with JSON only: {{"lines": ["...", "..."]}} — exactly as many strings as there are numbered lines."""


async def llm(lines: list[str], target: str, *, artist: str = "", title: str = "") -> list[str]:
    """The Hub's LLM, a batch of lines at a time; each batch knows the song and the lines just before it.
    A local reasoning model is told not to reason: thinking a translation over takes it minutes and the whole
    answer, where the plain translation takes seconds and reads the same."""
    if not ai_llm.configured():
        raise TranslateError("ИИ не настроен в Хабе (LLM_BASE_URL / LLM_API_KEY в .env)")
    language = LANGS[target][1]
    out: list[str] = []
    try:
        async with ai_llm.LLMClient() as client:
            extra = {"reasoning_effort": "none"} if ai_llm.is_local(client.base_url) else None
            async def ask(start: int, count: int) -> list[str]:
                """`count` lines from `start`, translated. An answer that is not line for line with them — a
                wrong number of lines, a line left empty — is asked for once more; still wrong, the lines are
                halved and each half asked for on its own, down to a single line: one stubborn line does not
                cost the whole song its translation."""
                batch = lines[start:start + count]
                before = "\n".join(lines[max(0, start - 4):start])
                user = (f"Song: {artist} — {title}\n"
                        + (f"The lines just before these (for context only, do not translate them):\n{before}\n\n" if before else "")
                        + f"Translate these {len(batch)} lines:\n"
                        + "\n".join(f"{i + 1}. {x}" for i, x in enumerate(batch)))
                got: Any = None
                for _ in range(2):  # a miscount is usually a one-off
                    resp = await client._client.chat.completions.create(
                        model=client.model, extra_body=extra, **ai_llm.completion_limit(client.base_url, 4000),
                        response_format={"type": "json_object"},
                        messages=[{"role": "system", "content": SYSTEM.format(language=language)},
                                  {"role": "user", "content": user}])
                    got = (ai_llm.extract_json_object(resp.choices[0].message.content or "") or {}).get("lines")
                    if _same_shape(got, len(batch)) and all(x.strip() for x in got):
                        return [re.sub(r"^\d+\.\s*", "", x).strip() for x in got]
                if count == 1:
                    if _same_shape(got, 1):
                        return [re.sub(r"^\d+\.\s*", "", got[0]).strip() or batch[0]]  # a sound the model left alone
                    raise TranslateError("ИИ вернул не столько строк, сколько в тексте")
                half = count // 2
                log.info("lyrics: the model miscounted %d lines, asking for them in halves", count)
                return await ask(start, half) + await ask(start + half, count - half)

            for start in range(0, len(lines), LLM_BATCH):
                out.extend(await ask(start, min(LLM_BATCH, len(lines) - start)))
    except openai.APITimeoutError as e:
        raise TranslateError("ИИ не ответил вовремя") from e
    except openai.APIConnectionError as e:
        raise TranslateError("Нет связи с ИИ Хаба — запущен ли он?") from e
    except openai.APIError as e:
        raise TranslateError(f"ИИ ответил ошибкой ({type(e).__name__})") from e
    return out


async def translate(lines: list[str], target: str, providers: list[str] | None = None, *, artist: str = "", title: str = "",
                    source: str | None = None) -> tuple[list[str], str]:
    """The lines in `target`, translated by the Hub's LLM: (translations, 'llm'). Empty lines stay empty; a line
    that repeats is translated once."""
    unique = list(dict.fromkeys(x.strip() for x in lines if x.strip()))
    if not unique:
        return ["" for _ in lines], "llm"
    if providers is not None and "llm" not in providers:
        raise TranslateError("Перевод через ИИ выключен")
    got = await llm(unique, target, artist=artist, title=title)
    if _same_shape(got, len(unique)):
        done = dict(zip(unique, got, strict=True))
        return [done.get(x.strip(), "") for x in lines], "llm"
    raise TranslateError("Переводчик вернул не столько строк, сколько в тексте")
