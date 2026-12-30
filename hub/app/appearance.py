"""Per-account appearance: accent palette, custom colors, app icon selection, and custom icon upload."""

from __future__ import annotations

import base64
import io
import logging
import re
import uuid
from typing import TypedDict

from PIL import Image, ImageOps
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts
from app.models.system import AppSetting

log = logging.getLogger(__name__)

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
PLAYER_CARD_STYLES = ("solid", "liquid", "smoked")
DEFAULT_PLAYER_CARD_STYLE = "solid"
FOR_YOU_STYLES = ("cards", "sleeves")
DEFAULT_FOR_YOU_STYLE = "cards"
SEEK_PREVIEW_STYLES = ("tape", "drum")
DEFAULT_SEEK_PREVIEW_STYLE = "tape"
FILTER_BAR_STYLES = ("ribbon", "icon")
DEFAULT_FILTER_BAR_STYLE = "ribbon"
QUEUE_SWIPE_STYLES = ("fly", "stack", "undo")
DEFAULT_QUEUE_SWIPE_STYLE = "fly"
LIST_RAIL_STYLES = ("off", "labels", "tracks")
DEFAULT_LIST_RAIL_STYLE = "tracks"
DEFAULT_BEAT_ICON = True
DEFAULT_PLAYER_CARD_UNIFIED = False
DEFAULT_DOCK_LYRIC = False
DEFAULT_PILL_WAVE = False

_UI_PREF_KEYS = (
    "beat_icon",
    "player_card_style",
    "player_card_unified",
    "for_you_style",
    "seek_preview_style",
    "dock_lyric",
    "pill_wave",
    "filter_bar_style",
    "queue_swipe_style",
    "list_rail_style",
)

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
    beat_icon: bool
    player_card_style: str
    player_card_unified: bool
    for_you_style: str
    seek_preview_style: str
    dock_lyric: bool
    pill_wave: bool
    filter_bar_style: str
    queue_swipe_style: str
    list_rail_style: str
    ui_prefs_synced: bool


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


def _normalize_choice(raw: str, allowed: tuple[str, ...], error_msg: str) -> str:
    value = raw.strip().lower()
    if value in allowed:
        return value
    raise ValueError(error_msg)


def normalize_translate_mode(raw: str) -> str:
    return _normalize_choice(raw, TRANSLATE_MODES, "Режим перевода должен быть «below» или «replace»")


def normalize_player_card_style(raw: str) -> str:
    return _normalize_choice(
        raw, PLAYER_CARD_STYLES, "Стиль карточки плеера должен быть «solid», «liquid» или «smoked»"
    )


def normalize_for_you_style(raw: str) -> str:
    return _normalize_choice(raw, FOR_YOU_STYLES, "Стиль блока «Для вас» должен быть «cards» или «sleeves»")


def normalize_seek_preview_style(raw: str) -> str:
    return _normalize_choice(
        raw, SEEK_PREVIEW_STYLES, "Стиль предпросмотра перемотки должен быть «tape» или «drum»"
    )


def normalize_filter_bar_style(raw: str) -> str:
    return _normalize_choice(raw, FILTER_BAR_STYLES, "Стиль панели фильтров должен быть «ribbon» или «icon»")


def normalize_queue_swipe_style(raw: str | None) -> str:
    if raw is None:
        raise ValueError("Неизвестный стиль анимации свайпа в очередь")
    return _normalize_choice(raw, QUEUE_SWIPE_STYLES, "Неизвестный стиль анимации свайпа в очередь")


def normalize_list_rail_style(raw: str | None) -> str:
    if raw is None:
        raise ValueError("Стиль правой шкалы должен быть «off», «labels» или «tracks»")
    return _normalize_choice(raw, LIST_RAIL_STYLES, "Стиль правой шкалы должен быть «off», «labels» или «tracks»")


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


def _sanitize_bool(raw: dict[str, object] | None, key: str, default: bool) -> bool:
    val = raw.get(key) if raw else None
    return val if isinstance(val, bool) else default


def _sanitize_choice(raw: dict[str, object] | None, key: str, allowed: tuple[str, ...], default: str) -> str:
    val = raw.get(key) if raw else None
    if isinstance(val, str):
        cleaned = val.strip().lower()
        if cleaned in allowed:
            return cleaned
    return default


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
            except ValueError as e:
                log.debug("appearance: skipping invalid custom accent %r: %s", item, e)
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
            except ValueError as e:
                log.debug("appearance: skipping invalid translate_skip lang %r: %s", item, e)
                continue
            if lang not in seen_skip:
                seen_skip.add(lang)
                translate_skip.append(lang)
                if len(translate_skip) >= MAX_TRANSLATE_SKIP:
                    break

    raw_synced = raw.get("ui_prefs_synced") if raw else None
    if isinstance(raw_synced, bool):
        ui_prefs_synced = raw_synced
    elif raw:
        ui_prefs_synced = any(key in raw for key in _UI_PREF_KEYS)
    else:
        ui_prefs_synced = False

    return {
        "accent": accent,
        "custom_accents": custom_accents,
        "icon": icon,
        "custom_icons": custom_icons,
        "translate_lyrics": translate_lyrics,
        "translate_lang": translate_lang,
        "translate_mode": translate_mode,
        "translate_skip": translate_skip,
        "beat_icon": _sanitize_bool(raw, "beat_icon", DEFAULT_BEAT_ICON),
        "player_card_style": _sanitize_choice(raw, "player_card_style", PLAYER_CARD_STYLES, DEFAULT_PLAYER_CARD_STYLE),
        "player_card_unified": _sanitize_bool(raw, "player_card_unified", DEFAULT_PLAYER_CARD_UNIFIED),
        "for_you_style": _sanitize_choice(raw, "for_you_style", FOR_YOU_STYLES, DEFAULT_FOR_YOU_STYLE),
        "seek_preview_style": _sanitize_choice(raw, "seek_preview_style", SEEK_PREVIEW_STYLES, DEFAULT_SEEK_PREVIEW_STYLE),
        "dock_lyric": _sanitize_bool(raw, "dock_lyric", DEFAULT_DOCK_LYRIC),
        "pill_wave": _sanitize_bool(raw, "pill_wave", DEFAULT_PILL_WAVE),
        "filter_bar_style": _sanitize_choice(raw, "filter_bar_style", FILTER_BAR_STYLES, DEFAULT_FILTER_BAR_STYLE),
        "queue_swipe_style": _sanitize_choice(raw, "queue_swipe_style", QUEUE_SWIPE_STYLES, DEFAULT_QUEUE_SWIPE_STYLE),
        "list_rail_style": _sanitize_choice(raw, "list_rail_style", LIST_RAIL_STYLES, DEFAULT_LIST_RAIL_STYLE),
        "ui_prefs_synced": ui_prefs_synced,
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
        "beat_icon": state["beat_icon"],
        "player_card_style": state["player_card_style"],
        "player_card_unified": state["player_card_unified"],
        "for_you_style": state["for_you_style"],
        "seek_preview_style": state["seek_preview_style"],
        "dock_lyric": state["dock_lyric"],
        "pill_wave": state["pill_wave"],
        "filter_bar_style": state["filter_bar_style"],
        "queue_swipe_style": state["queue_swipe_style"],
        "list_rail_style": state["list_rail_style"],
        "ui_prefs_synced": state["ui_prefs_synced"],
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
    beat_icon: bool | None = None,
    player_card_style: str | None = None,
    player_card_unified: bool | None = None,
    for_you_style: str | None = None,
    seek_preview_style: str | None = None,
    dock_lyric: bool | None = None,
    pill_wave: bool | None = None,
    filter_bar_style: str | None = None,
    queue_swipe_style: str | None = None,
    list_rail_style: str | None = None,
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
    ui_touched = False
    if beat_icon is not None:
        state["beat_icon"] = bool(beat_icon)
        ui_touched = True
    if player_card_style is not None:
        state["player_card_style"] = normalize_player_card_style(player_card_style)
        ui_touched = True
    if player_card_unified is not None:
        state["player_card_unified"] = bool(player_card_unified)
        ui_touched = True
    if for_you_style is not None:
        state["for_you_style"] = normalize_for_you_style(for_you_style)
        ui_touched = True
    if seek_preview_style is not None:
        state["seek_preview_style"] = normalize_seek_preview_style(seek_preview_style)
        ui_touched = True
    if dock_lyric is not None:
        state["dock_lyric"] = bool(dock_lyric)
        ui_touched = True
    if pill_wave is not None:
        state["pill_wave"] = bool(pill_wave)
        ui_touched = True
    if filter_bar_style is not None:
        state["filter_bar_style"] = normalize_filter_bar_style(filter_bar_style)
        ui_touched = True
    if queue_swipe_style is not None:
        state["queue_swipe_style"] = normalize_queue_swipe_style(queue_swipe_style)
        ui_touched = True
    if list_rail_style is not None:
        state["list_rail_style"] = normalize_list_rail_style(list_rail_style)
        ui_touched = True
    if ui_touched:
        state["ui_prefs_synced"] = True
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
