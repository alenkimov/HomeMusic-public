"""Per-account appearance: accent palette, custom colors, app icon selection, and custom icon upload."""

from __future__ import annotations

import base64
import io
import re
import uuid
from typing import TypedDict

from PIL import Image, ImageOps
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts
from app.models.system import AppSetting

PRESET_ACCENTS = ("green", "blue", "orange", "lavender", "pink", "mono")
BUILTIN_ICONS = ("plectrum", "crystal", "spirit")
MAX_CUSTOM_ACCENTS = 12
MAX_CUSTOM_ICONS = 8
ICON_UPLOAD_MAX_BYTES = 5 * 1024 * 1024
ICON_RENDER_PX = 256
DEFAULT_ACCENT = "green"
DEFAULT_ICON = "plectrum"
DEFAULT_ICON_LABEL = "Своя иконка"
DEFAULT_TRANSLATE_LYRICS = True
DEFAULT_TRANSLATE_LANG = "ru"
TRANSLATE_MODES = ("below", "replace")
DEFAULT_TRANSLATE_MODE = "below"
MAX_TRANSLATE_SKIP = 16

_HEX3_RE = re.compile(r"^#([0-9a-f]{3})$")
_HEX6_RE = re.compile(r"^#[0-9a-f]{6}$")
_LANG_RE = re.compile(r"^[a-z]{2,8}(?:-[a-z0-9]{2,8})?$")


class CustomIconEntry(TypedDict):
    id: str
    label: str
    tint: bool
    data_url: str


class AppearanceState(TypedDict):
    accent: str
    custom_accents: list[str]
    icon: str
    custom_icons: list[CustomIconEntry]
    translate_lyrics: bool
    translate_lang: str
    translate_mode: str
    translate_skip: list[str]


def normalize_hex_color(raw: str) -> str:
    color = raw.strip().lower()
    m3 = _HEX3_RE.match(color)
    if m3:
        r, g, b = m3.group(1)
        return f"#{r}{r}{g}{g}{b}{b}"
    if _HEX6_RE.match(color):
        return color
    raise ValueError("Некорректный HEX-цвет (пример: #42d675)")


def normalize_accent(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned in PRESET_ACCENTS:
        return cleaned
    return normalize_hex_color(raw)


def normalize_custom_accents(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        color = normalize_hex_color(item)
        if color not in seen:
            seen.add(color)
            result.append(color)
            if len(result) > MAX_CUSTOM_ACCENTS:
                raise ValueError("В палитре можно сохранить не более 12 своих цветов")
    return result


def normalize_translate_lang(raw: str) -> str:
    lang = raw.strip().lower()
    if _LANG_RE.match(lang):
        return lang
    raise ValueError("Некорректный код языка перевода")


def normalize_translate_mode(raw: str) -> str:
    mode = raw.strip().lower()
    if mode in TRANSLATE_MODES:
        return mode
    raise ValueError("Режим перевода должен быть «below» или «replace»")


def normalize_translate_skip(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        lang = normalize_translate_lang(item)
        if lang not in seen:
            seen.add(lang)
            result.append(lang)
            if len(result) > MAX_TRANSLATE_SKIP:
                raise ValueError("Можно выбрать не более 16 знакомых языков")
    return result


def prepare_custom_icon_data_url(raw_bytes: bytes) -> str:
    with Image.open(io.BytesIO(raw_bytes)) as opened:
        if opened.width < 16 or opened.height < 16 or opened.width > 4096 or opened.height > 4096:
            raise ValueError("Размер иконки должен быть от 16×16 до 4096×4096 пикселей")
        transposed = ImageOps.exif_transpose(opened)
        rgba = (transposed or opened).convert("RGBA")
    if rgba.width == rgba.height:
        rendered = rgba.resize((ICON_RENDER_PX, ICON_RENDER_PX), Image.Resampling.LANCZOS)
    else:
        rendered = ImageOps.fit(rgba, (ICON_RENDER_PX, ICON_RENDER_PX), method=Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rendered.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _sanitize_state(raw: dict[str, object] | None) -> AppearanceState:
    accent = DEFAULT_ACCENT
    raw_accent = raw.get("accent") if raw else None
    if isinstance(raw_accent, str):
        try:
            accent = normalize_accent(raw_accent)
        except ValueError:
            accent = DEFAULT_ACCENT

    custom_accents: list[str] = []
    seen_accents: set[str] = set()
    raw_accents = raw.get("custom_accents") if raw else None
    if isinstance(raw_accents, list):
        for item in raw_accents:
            if not isinstance(item, str):
                continue
            try:
                color = normalize_hex_color(item)
            except ValueError:
                continue
            if color not in seen_accents:
                seen_accents.add(color)
                custom_accents.append(color)
                if len(custom_accents) >= MAX_CUSTOM_ACCENTS:
                    break

    custom_icons: list[CustomIconEntry] = []
    seen_ids: set[str] = set()
    raw_icons = raw.get("custom_icons") if raw else None
    if isinstance(raw_icons, list):
        for entry in raw_icons:
            if not isinstance(entry, dict):
                continue
            icon_id = entry.get("id")
            data_url = entry.get("data_url")
            if not isinstance(icon_id, str) or not isinstance(data_url, str):
                continue
            clean_id = icon_id.strip()
            if not clean_id or clean_id in seen_ids or not data_url.startswith("data:image/"):
                continue
            raw_label = entry.get("label")
            clean_label = raw_label.strip()[:24] if isinstance(raw_label, str) and raw_label.strip() else DEFAULT_ICON_LABEL
            raw_tint = entry.get("tint")
            clean_tint = raw_tint if isinstance(raw_tint, bool) else False
            seen_ids.add(clean_id)
            custom_icons.append({
                "id": clean_id,
                "label": clean_label,
                "tint": clean_tint,
                "data_url": data_url,
            })
            if len(custom_icons) >= MAX_CUSTOM_ICONS:
                break

    icon = DEFAULT_ICON
    raw_icon = raw.get("icon") if raw else None
    if isinstance(raw_icon, str):
        candidate = raw_icon.strip()
        if candidate in BUILTIN_ICONS:
            icon = candidate
        elif candidate.startswith("custom:") and candidate[len("custom:"):] in seen_ids:
            icon = candidate

    raw_translate_lyrics = raw.get("translate_lyrics") if raw else None
    translate_lyrics = (
        raw_translate_lyrics if isinstance(raw_translate_lyrics, bool) else DEFAULT_TRANSLATE_LYRICS
    )

    translate_lang = DEFAULT_TRANSLATE_LANG
    raw_translate_lang = raw.get("translate_lang") if raw else None
    if isinstance(raw_translate_lang, str):
        try:
            translate_lang = normalize_translate_lang(raw_translate_lang)
        except ValueError:
            translate_lang = DEFAULT_TRANSLATE_LANG

    translate_mode = DEFAULT_TRANSLATE_MODE
    raw_translate_mode = raw.get("translate_mode") if raw else None
    if isinstance(raw_translate_mode, str):
        try:
            translate_mode = normalize_translate_mode(raw_translate_mode)
        except ValueError:
            translate_mode = DEFAULT_TRANSLATE_MODE

    translate_skip: list[str] = []
    seen_skip: set[str] = set()
    raw_translate_skip = raw.get("translate_skip") if raw else None
    if isinstance(raw_translate_skip, list):
        for item in raw_translate_skip:
            if not isinstance(item, str):
                continue
            try:
                lang = normalize_translate_lang(item)
            except ValueError:
                continue
            if lang not in seen_skip:
                seen_skip.add(lang)
                translate_skip.append(lang)
                if len(translate_skip) >= MAX_TRANSLATE_SKIP:
                    break

    return {
        "accent": accent,
        "custom_accents": custom_accents,
        "icon": icon,
        "custom_icons": custom_icons,
        "translate_lyrics": translate_lyrics,
        "translate_lang": translate_lang,
        "translate_mode": translate_mode,
        "translate_skip": translate_skip,
    }


def _as_dict(state: AppearanceState) -> dict[str, object]:
    return {
        "accent": state["accent"],
        "custom_accents": list(state["custom_accents"]),
        "icon": state["icon"],
        "custom_icons": [dict(item) for item in state["custom_icons"]],
        "translate_lyrics": state["translate_lyrics"],
        "translate_lang": state["translate_lang"],
        "translate_mode": state["translate_mode"],
        "translate_skip": list(state["translate_skip"]),
    }


async def _save_state(s: AsyncSession, user_id: int, state: AppearanceState) -> dict[str, object]:
    payload = _as_dict(state)
    stmt = pg_insert(AppSetting).values(key=f"appearance:{user_id}", value_json=payload)
    await s.execute(stmt.on_conflict_do_update(
        index_elements=[AppSetting.key],
        set_={"value_json": stmt.excluded.value_json},
    ))
    return payload


async def load_appearance(s: AsyncSession, user_id: int) -> dict[str, object]:
    raw = await accounts.get_appearance(s, user_id)
    return _as_dict(_sanitize_state(raw))


async def update_appearance(
    s: AsyncSession,
    user_id: int,
    *,
    accent: str | None = None,
    custom_accents: list[str] | None = None,
    icon: str | None = None,
    translate_lyrics: bool | None = None,
    translate_lang: str | None = None,
    translate_mode: str | None = None,
    translate_skip: list[str] | None = None,
) -> dict[str, object]:
    await accounts.lock_user(s, user_id)
    state = _sanitize_state(await accounts.get_appearance(s, user_id))
    if custom_accents is not None:
        state["custom_accents"] = normalize_custom_accents(custom_accents)
    if accent is not None:
        state["accent"] = normalize_accent(accent)
    if icon is not None:
        candidate = icon.strip()
        custom_ids = {item["id"] for item in state["custom_icons"]}
        if candidate not in BUILTIN_ICONS and not (
            candidate.startswith("custom:") and candidate[len("custom:"):] in custom_ids
        ):
            raise ValueError("Выбранная иконка не найдена")
        state["icon"] = candidate
    if translate_lyrics is not None:
        state["translate_lyrics"] = bool(translate_lyrics)
    if translate_lang is not None:
        state["translate_lang"] = normalize_translate_lang(translate_lang)
    if translate_mode is not None:
        state["translate_mode"] = normalize_translate_mode(translate_mode)
    if translate_skip is not None:
        state["translate_skip"] = normalize_translate_skip(translate_skip)
    return await _save_state(s, user_id, state)


async def add_custom_icon(
    s: AsyncSession,
    user_id: int,
    *,
    label: str,
    tint: bool,
    data_url: str,
) -> dict[str, object]:
    await accounts.lock_user(s, user_id)
    state = _sanitize_state(await accounts.get_appearance(s, user_id))
    if len(state["custom_icons"]) >= MAX_CUSTOM_ICONS:
        raise ValueError("Можно сохранить до 8 своих иконок — удалите ненужную")
    clean_label = (label or "").strip()[:24] or DEFAULT_ICON_LABEL
    icon_id = uuid.uuid4().hex[:12]
    state["custom_icons"].append({
        "id": icon_id,
        "label": clean_label,
        "tint": bool(tint),
        "data_url": data_url,
    })
    state["icon"] = f"custom:{icon_id}"
    return await _save_state(s, user_id, state)


async def delete_custom_icon(s: AsyncSession, user_id: int, icon_id: str) -> dict[str, object]:
    await accounts.lock_user(s, user_id)
    state = _sanitize_state(await accounts.get_appearance(s, user_id))
    state["custom_icons"] = [item for item in state["custom_icons"] if item["id"] != icon_id]
    if state["icon"] == f"custom:{icon_id}":
        state["icon"] = DEFAULT_ICON
    return await _save_state(s, user_id, state)
