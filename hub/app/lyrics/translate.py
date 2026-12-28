"""Translating lyrics, line for line, into the language a listener asks for.

Powered by the Hub's configured LLM (cloud LLM when preferred for interactive requests with automatic fallback to
local Ollama, or dedicated `LYRICS_LLM_*` in background batches). Keeps exact song order and stanza breaks across
all non-empty lines so verses, choruses, and duet perspectives stay coherent.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata

import openai

from app.ai import llm as ai_llm
from app.config import get_settings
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
TITLES = {
    "amalgama": "Amalgama-Lab",
    "genius": "Genius (перевод)",
    "llm_human": "Литературный перевод",
    "llm": "ИИ Хаба",
}
LEGACY_TITLES = {"google": "Google Translate", "mymemory": "MyMemory"}

PROMPT_VERSION = 3
LLM_BATCH = 90
LOCAL_TEMPERATURE = 0.45
CLOUD_DEAD_COOLDOWN_S = 1800.0
_DEAD_CLOUD_UNTIL: dict[tuple[str, str], float] = {}

_EN = frozenset("the and you that for with are this have not but what all your from they will one when there can "
                "love know just like don't it's i'm me my we be to of in is on so no oh".split())
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")
_VOCALIZATIONS = frozenset(
    "oh ooh oooh ooooh ah aah aaah uh uhh huh yeah yea yay hey yo woah whoa la na da ba ha mm mmm hm hmm "
    "ay ayy ayyy skrrt brr eh ey oho aha o a i ya ye".split()
)
_CYR_TARGETS = frozenset(("ru", "uk", "be", "kk"))
_CYR_RE = re.compile(r"[\u0400-\u04FF]")
_FOREIGN_SCRIPT_RE = re.compile(r"[A-Za-z\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]")
_CJK_RE = re.compile(r"[\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]")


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
    """Every language a song is sung in, the main one first: a Japanese song with English verses is both."""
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
    if "kana" in kinds and "han" in kinds:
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


def _llm_candidates(*, prefer_cloud: bool = False) -> list[tuple[str, str, str, float]]:
    s = get_settings()
    candidates: list[tuple[str, str, str, float]] = []
    local_cfg = ai_llm.lyrics_config(s) if ai_llm.lyrics_configured(s) else None
    if prefer_cloud and ai_llm.configured(s) and s.llm_model.strip() and not ai_llm.is_local(s.llm_base_url):
        cloud_base = s.llm_base_url.rstrip("/")
        cloud_model = s.llm_model.strip()
        cloud_cfg = (cloud_base, s.llm_api_key.strip(), cloud_model, s.llm_timeout_s)
        has_fallback = local_cfg is not None and (local_cfg[0], local_cfg[2]) != (cloud_base, cloud_model)
        if not (has_fallback and _DEAD_CLOUD_UNTIL.get((cloud_base, cloud_model), 0.0) > time.monotonic()):
            candidates.append(cloud_cfg)
    if local_cfg is not None and local_cfg not in candidates:
        candidates.append(local_cfg)
    return candidates


def pick_llm_config(*, prefer_cloud: bool = False) -> tuple[str, str, str, float]:
    """Effective `(base_url, api_key, model, timeout_s)` preferring cloud LLM when `prefer_cloud=True`."""
    candidates = _llm_candidates(prefer_cloud=prefer_cloud)
    if not candidates:
        raise TranslateError("ИИ для перевода не настроен (LYRICS_LLM_* или LLM_* в .env)")
    return candidates[0]


def active_model() -> str:
    """Configured model id for background lyrics translation (empty if LLM is not configured)."""
    if not ai_llm.lyrics_configured():
        return ""
    return ai_llm.lyrics_config()[2]


def _same_shape(got: list[str] | None, want: int) -> bool:
    return isinstance(got, list) and len(got) == want and all(isinstance(x, str) for x in got)


def _norm_words(line: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(line)]


def _norm_compare(line: str) -> str:
    return "".join(ch.lower() for ch in line if unicodedata.category(ch)[0] not in ("P", "Z", "S"))


def is_translatable_foreign(line: str, target: str) -> bool:
    """True when `line` contains meaningful foreign-language text that should be translated into `target`."""
    if not line.strip():
        return False
    if target not in _CYR_TARGETS:
        return any(ch.isalpha() for ch in line)
    if _CYR_RE.search(line) and not _FOREIGN_SCRIPT_RE.search(line):
        return False
    if not _FOREIGN_SCRIPT_RE.search(line):
        return False
    if _CJK_RE.search(line):
        return len(_norm_compare(line)) >= 2
    words = [w for w in _norm_words(line) if w not in _VOCALIZATIONS]
    return bool(words)


def is_vocal_or_short(line: str) -> bool:
    """True for pure vocalizations/interjections or short 1–2 word proper-name-like phrases."""
    if not line.strip() or not _FOREIGN_SCRIPT_RE.search(line):
        return True
    if _CJK_RE.search(line) and len(_norm_compare(line)) >= 2:
        return False
    words = [w for w in _norm_words(line) if w not in _VOCALIZATIONS]
    return len(words) < 3


def _needs_retranslate(src: str, dst: str, target: str) -> bool:
    """True when `dst` looks like a foreign sentence accidentally left untranslated."""
    if target not in _CYR_TARGETS:
        return False
    if _CYR_RE.search(dst):
        return False
    if not _FOREIGN_SCRIPT_RE.search(src):
        return False
    src_norm = _norm_compare(src)
    dst_norm = _norm_compare(dst)
    if not dst_norm:
        return True
    if _CJK_RE.search(src) and len(src_norm) >= 2 and src_norm == dst_norm:
        return True
    src_words = [w for w in _norm_words(src) if w not in _VOCALIZATIONS]
    if len(src_words) < 3:
        return False
    dst_words = _norm_words(dst)
    if not dst_words:
        return True
    if " ".join(src_words) == " ".join(w for w in dst_words if w not in _VOCALIZATIONS):
        return True
    overlap = sum(1 for w in src_words if w in set(dst_words))
    return overlap >= 0.75 * len(src_words)


def strip_untranslated(src_lines: list[str], dst_lines: list[str], target: str, *, edited: set[int] | frozenset[int] = frozenset()) -> list[str]:
    """Blank out untranslated copies of foreign lines returned by the LLM, preserving manual edits."""
    return [
        "" if i not in edited and _needs_retranslate(src, dst, target) else dst
        for i, (src, dst) in enumerate(zip(src_lines, dst_lines, strict=True))
    ]


SYSTEM = """You are an experienced literary translator adapting song lyrics into natural, living, idiomatic {language}.
You are given the complete song as numbered lines (blank lines mark stanza breaks).
First decide the song's voice in one short sentence (`tone`: narrator gender, duet speaker shifts, register, key idioms or slang).
Then translate EVERY numbered line into {language}:
- write idiomatic, emotional, singable {language} that a native listener would actually feel — NEVER stiff word-for-word calques (for example, never render "Caught in a landslide" literally as "Зажат в оползне" when a poetic Russian image fits better);
- convey imagery, metaphors, humor, slang and profanity honestly without censoring or softening harsh words;
- keep grammatical gender, narrator perspective, and formal/informal address ("ты" vs "вы") consistent across verses, choruses, and duet voices;
- preserve exact 1-to-1 line alignment in the same order: never merge, split, drop or add lines;
- translate every foreign line fully — do NOT leave English or foreign sentences untranslated;
- keep a line unchanged ONLY if it is already in {language}, a proper name, or a pure vocalization/interjection ("la la la", "oh", "yeah", "ooh", "na na");
- no explanations, no transliteration, no quotes or line numbers inside the strings.
Answer with JSON only: {{"tone": "...", "lines": ["...", "..."]}} — strictly as many strings in "lines" as there are numbered lines."""

FIX_SYSTEM = """You translate missed song lyric lines into natural, idiomatic {language}.
These lines were accidentally left untranslated in a previous pass. Translate EVERY numbered line into {language}
naturally (preserving slang, emotion and profanity, no literal calques).
Keep exact 1-to-1 order and count. Answer with JSON only: {{"lines": ["...", "..."]}}."""


def _format_numbered_batch(batch: list[str], start: int, stanza_breaks: frozenset[int]) -> str:
    parts: list[str] = []
    for i, line in enumerate(batch):
        if i > 0 and (start + i) in stanza_breaks:
            parts.append("")
        parts.append(f"{i + 1}. {line}")
    return "\n".join(parts)


async def _run_on_config(
    config: tuple[str, str, str, float],
    lines: list[str],
    target: str,
    *,
    artist: str,
    title: str,
    system_prompt: str,
    reference_text: str,
    stanza_breaks: frozenset[int],
) -> tuple[list[str], str]:
    base_url, api_key, model, timeout_s = config
    language = LANGS[target][1]
    reference_text = reference_text[:8000]
    out: list[str] = []
    async with ai_llm.LLMClient(base_url=base_url, api_key=api_key, model=model, timeout_s=timeout_s) as client:
        local = ai_llm.is_local(client.base_url)
        extra: dict[str, object] | None = {"reasoning_effort": "none", "temperature": LOCAL_TEMPERATURE} if local else None

        async def _call(sys_text: str, user_prompt: str, want: int, max_tokens: int) -> list[str] | None:
            resp = await client._client.chat.completions.create(
                model=client.model,
                extra_body=extra,
                **ai_llm.completion_limit(client.base_url, max_tokens),
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": sys_text},
                    {"role": "user", "content": user_prompt},
                ],
            )
            if not resp.choices:
                return None
            got = (ai_llm.extract_json_object(resp.choices[0].message.content or "") or {}).get("lines")
            if isinstance(got, list) and _same_shape(got, want) and all(x.strip() for x in got):
                return [re.sub(r"^\d+\.\s*", "", x).strip() for x in got]
            return None

        async def _fix_missed(batch: list[str], translated: list[str]) -> list[str]:
            missed = [i for i, (s, d) in enumerate(zip(batch, translated, strict=True)) if _needs_retranslate(s, d, target)]
            if not missed:
                return translated
            user = (
                f"Song: {artist} — {title}\n"
                f"Translate these {len(missed)} missed lines into {language}:\n"
                + "\n".join(f"{k + 1}. {batch[idx]}" for k, idx in enumerate(missed))
            )
            fixed = await _call(FIX_SYSTEM.format(language=language), user, len(missed), min(8192, max(1500, len(missed) * 90)))
            if fixed is None:
                return translated
            merged = list(translated)
            for idx, line in zip(missed, fixed, strict=True):
                if line.strip():
                    merged[idx] = line
            return merged

        async def ask(start: int, count: int) -> list[str]:
            batch = lines[start:start + count]
            before = "\n".join(lines[max(0, start - 6):start])
            ref_block = f"Human literary translation reference:\n{reference_text}\n\n" if reference_text else ""
            user = (
                f"Song: {artist} — {title}\n"
                + ref_block
                + (f"Previous lines (for context only, do not translate them):\n{before}\n\n" if before else "")
                + f"Translate these {len(batch)} lines into {language}:\n"
                + _format_numbered_batch(batch, start, stanza_breaks)
            )
            budget = min(8192, max(4500, len(batch) * 85))
            for _ in range(2):
                got = await _call(system_prompt, user, len(batch), budget)
                if got is not None:
                    return await _fix_missed(batch, got)
            if count == 1:
                resp = await client._client.chat.completions.create(
                    model=client.model,
                    extra_body=extra,
                    **ai_llm.completion_limit(client.base_url, 600),
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user},
                    ],
                )
                if resp.choices:
                    raw = (ai_llm.extract_json_object(resp.choices[0].message.content or "") or {}).get("lines")
                    if isinstance(raw, list) and _same_shape(raw, 1):
                        return [re.sub(r"^\d+\.\s*", "", raw[0]).strip() or batch[0]]
                raise TranslateError("ИИ вернул не столько строк, сколько в тексте")
            half = count // 2
            log.info("lyrics: the model miscounted %d lines, asking for them in halves", count)
            return await ask(start, half) + await ask(start + half, count - half)

        for start in range(0, len(lines), LLM_BATCH):
            out.extend(await ask(start, min(LLM_BATCH, len(lines) - start)))
    return out, model


async def llm_with_model(
    lines: list[str],
    target: str,
    *,
    artist: str = "",
    title: str = "",
    prefer_cloud: bool = False,
    system_prompt: str | None = None,
    reference_text: str = "",
    stanza_breaks: frozenset[int] = frozenset(),
) -> tuple[list[str], str]:
    """Translate or align `lines` returning `(translated_lines, used_model)`.

    When `prefer_cloud=True` and a non-local cloud LLM is configured, tries cloud first and automatically falls
    back to `ai_llm.lyrics_config()` on any OpenAI API/connection/timeout error.
    """
    candidates = _llm_candidates(prefer_cloud=prefer_cloud)
    if not candidates:
        raise TranslateError("ИИ для перевода не настроен (LYRICS_LLM_* или LLM_* в .env)")
    sys_text = system_prompt if system_prompt is not None else SYSTEM.format(language=LANGS[target][1])
    last_err: Exception | None = None
    for idx, cfg in enumerate(candidates):
        has_fallback = idx + 1 < len(candidates)
        try:
            return await _run_on_config(
                cfg,
                lines,
                target,
                artist=artist,
                title=title,
                system_prompt=sys_text,
                reference_text=reference_text,
                stanza_breaks=stanza_breaks,
            )
        except openai.APITimeoutError as e:
            last_err = TranslateError("ИИ не ответил вовремя")
            last_err.__cause__ = e
        except openai.APIConnectionError as e:
            last_err = TranslateError("Нет связи с ИИ для перевода — запущен ли он?")
            last_err.__cause__ = e
        except openai.APIError as e:
            if has_fallback and not ai_llm.is_local(cfg[0]) and isinstance(
                e, (openai.PermissionDeniedError, openai.AuthenticationError, openai.NotFoundError)
            ):
                _DEAD_CLOUD_UNTIL[(cfg[0], cfg[2])] = time.monotonic() + CLOUD_DEAD_COOLDOWN_S
            last_err = TranslateError(f"ИИ ответил ошибкой ({type(e).__name__})")
            last_err.__cause__ = e
        except TranslateError as e:
            last_err = e
        if has_fallback:
            log.warning("lyrics: LLM %s failed (%s), falling back to %s", cfg[2], last_err, candidates[idx + 1][2])
            continue
        raise last_err
    raise last_err if last_err is not None else TranslateError("ИИ для перевода не настроен (LYRICS_LLM_* или LLM_* в .env)")


async def llm(lines: list[str], target: str, *, artist: str = "", title: str = "", prefer_cloud: bool = False) -> list[str]:
    """Translate `lines` with the Hub's LLM, preserving exact order."""
    got, _ = await llm_with_model(lines, target, artist=artist, title=title, prefer_cloud=prefer_cloud)
    return got


_ORIG_LLM = llm


async def _run_llm(
    texts: list[str],
    target: str,
    *,
    artist: str,
    title: str,
    prefer_cloud: bool,
    stanza_breaks: frozenset[int],
) -> tuple[list[str], str]:
    if llm is not _ORIG_LLM:
        return await llm(texts, target, artist=artist, title=title), active_model()
    return await llm_with_model(
        texts,
        target,
        artist=artist,
        title=title,
        prefer_cloud=prefer_cloud,
        stanza_breaks=stanza_breaks,
    )


def split_non_empty(lines: list[str]) -> tuple[list[int], list[str], frozenset[int]]:
    """Extract non-empty line indices, trimmed texts, and indices where a blank stanza break precedes a line."""
    indices: list[int] = []
    texts: list[str] = []
    breaks: set[int] = set()
    saw_blank = False
    for i, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped:
            if indices:
                saw_blank = True
            continue
        if saw_blank:
            breaks.add(len(texts))
            saw_blank = False
        indices.append(i)
        texts.append(stripped)
    return indices, texts, frozenset(breaks)


async def translate_with_model(
    lines: list[str],
    target: str,
    providers: list[str] | None = None,
    *,
    artist: str = "",
    title: str = "",
    source: str | None = None,
    prefer_cloud: bool = False,
) -> tuple[list[str], str, str]:
    """Translate `lines` preserving full song order and stanza breaks: `(translations, 'llm', used_model)`."""
    del source
    indices, texts, breaks = split_non_empty(lines)
    if not texts:
        return ["" for _ in lines], "llm", ""
    if providers is not None and "llm" not in providers:
        raise TranslateError("Перевод через ИИ выключен")
    got, used_model = await _run_llm(
        texts,
        target,
        artist=artist,
        title=title,
        prefer_cloud=prefer_cloud,
        stanza_breaks=breaks,
    )
    if _same_shape(got, len(texts)):
        raw = ["" for _ in lines]
        for idx, translated in zip(indices, got, strict=True):
            raw[idx] = translated
        return strip_untranslated(lines, raw, target), "llm", used_model
    raise TranslateError("Переводчик вернул не столько строк, сколько в тексте")


async def translate(
    lines: list[str],
    target: str,
    providers: list[str] | None = None,
    *,
    artist: str = "",
    title: str = "",
    source: str | None = None,
    prefer_cloud: bool = False,
) -> tuple[list[str], str]:
    """The lines in `target`, translated by the Hub's LLM: `(translations, 'llm')`."""
    got, provider, _ = await translate_with_model(
        lines,
        target,
        providers,
        artist=artist,
        title=title,
        source=source,
        prefer_cloud=prefer_cloud,
    )
    return got, provider
