"""Embeddable SVG banner renderer for the public «Now Playing» status endpoint.

Renders a self-contained SVG card with the resized album cover embedded as a base64 data URI,
so it works inside `<img>` tags on GitHub README, personal sites, Notion, and OBS without JS or CORS.
"""

from __future__ import annotations

import base64
from collections import OrderedDict
from datetime import UTC, datetime
from time import monotonic
from typing import Literal
from xml.sax.saxutils import escape, quoteattr

from app.now_playing import StatusView

Theme = Literal["dark", "light"]

_CACHE_TTL_S = 15.0
_CACHE_MAX = 128
_cache: OrderedDict[tuple[object, ...], tuple[float, str]] = OrderedDict()


def clear_svg_cache() -> None:
    _cache.clear()


def _truncate(text: str, limit: int) -> str:
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def format_ago(ts: datetime | None, now: datetime | None = None) -> str:
    """Human-readable Russian relative timestamp for the idle banner state."""
    if ts is None:
        return "Недавно"
    ref = now or datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    seconds = max(0, int((ref - ts).total_seconds()))
    if seconds < 60:
        return "Только что"
    minutes = seconds // 60
    if minutes < 60:
        return f"Слушал {minutes} мин назад"
    hours = minutes // 60
    if hours < 24:
        return f"Слушал {hours} ч назад"
    days = hours // 24
    return f"Слушал {days} дн назад"


def _progress_pct(view: StatusView) -> int:
    if not view.playing or view.position_s is None or not view.duration_s or view.duration_s <= 0:
        return 0
    return max(0, min(100, round((view.position_s / view.duration_s) * 100)))


def render_banner_svg(
    user_id: int,
    view: StatusView,
    *,
    cover_bytes: bytes | None = None,
    cover_mime: str = "image/jpeg",
    theme: Theme = "dark",
    compact: bool = False,
    now: datetime | None = None,
) -> str:
    """Render (with short in-memory caching) a self-contained SVG widget for `view`."""
    ago = "Сейчас играет" if view.playing else (format_ago(view.played_at, now) if view.title else "Нет недавних треков")
    pct = _progress_pct(view)
    pct_bucket = (pct // 2) * 2  # quantize to 2% to keep short cache effective
    cache_key: tuple[object, ...] = (
        user_id,
        view.playing,
        view.title or "",
        view.artist or "",
        view.album or "",
        view.cover_hash or "",
        bool(cover_bytes),
        ago,
        pct_bucket,
        theme,
        compact,
    )
    now_mono = monotonic()
    cached = _cache.get(cache_key)
    if cached is not None and (now_mono - cached[0]) < _CACHE_TTL_S:
        _cache.move_to_end(cache_key)
        return cached[1]

    svg = _build_svg(view, ago=ago, pct=pct, cover_bytes=cover_bytes, cover_mime=cover_mime, theme=theme, compact=compact)
    _cache[cache_key] = (now_mono, svg)
    _cache.move_to_end(cache_key)
    while len(_cache) > _CACHE_MAX:
        _cache.popitem(last=False)
    return svg


def _build_svg(
    view: StatusView,
    *,
    ago: str,
    pct: int,
    cover_bytes: bytes | None,
    cover_mime: str,
    theme: Theme,
    compact: bool,
) -> str:
    dark = theme == "dark"
    bg = "#121316" if dark else "#f7f8fa"
    border = "#272a30" if dark else "#dde1e8"
    fg = "#f4f5f7" if dark else "#14161a"
    muted = "#a0a6b3" if dark else "#5c6473"
    dim = "#6c7382" if dark else "#8c93a1"
    accent = "#1ed760" if dark else "#169c46"
    placeholder_bg = "#1e2127" if dark else "#e7ebf1"
    bar_bg = "#262930" if dark else "#e2e6ed"

    width = 340 if compact else 420
    height = 84 if compact else 116
    pad = 12 if compact else 16
    art = 60 if compact else 84
    art_r = 8 if compact else 10
    text_x = pad + art + (12 if compact else 16)
    text_w = width - text_x - pad
    title_limit = 26 if compact else 32
    sub_limit = 30 if compact else 38

    title_raw = _truncate(view.title or "Сейчас тишина", title_limit)
    title_text = escape(title_raw)
    title_attr = quoteattr(title_raw)
    sub_parts = [p for p in (view.artist, view.album if not compact else None) if p]
    sub_raw = " · ".join(sub_parts) if sub_parts else ("HomeMusic" if not view.title else "")
    sub_text = escape(_truncate(sub_raw, sub_limit))
    status_text = escape(ago)

    if cover_bytes:
        b64 = base64.b64encode(cover_bytes).decode("ascii")
        art_block = (
            f'<image x="{pad}" y="{pad}" width="{art}" height="{art}" '
            f'href="data:{escape(cover_mime)};base64,{b64}" '
            f'preserveAspectRatio="xMidYMid slice" clip-path="url(#hm-art)"/>'
        )
    else:
        cx = pad + art / 2
        cy = pad + art / 2
        art_block = (
            f'<rect x="{pad}" y="{pad}" width="{art}" height="{art}" rx="{art_r}" fill="{placeholder_bg}"/>'
            f'<path d="M{cx - 6:.1f} {cy + 7:.1f}a4.5 4.5 0 1 1 2.2-3.9V{cy - 9:.1f}l11-2.6v11.7'
            f'a4.5 4.5 0 1 1-2.2-3.9V{cy - 7.8:.1f}l-6.6 1.6v10.2z" fill="{dim}"/>'
        )

    status_y = pad + (12 if compact else 15)
    title_y = pad + (36 if compact else 47)
    sub_y = pad + (53 if compact else 67)
    title_size = 14 if compact else 16
    sub_size = 11.5 if compact else 13
    status_size = 10.5 if compact else 11.5

    if view.playing:
        eq_y = status_y - 9
        eq_block = (
            f'<g fill="{accent}">'
            f'<rect x="{text_x}" y="{eq_y + 4}" width="2.5" height="6" rx="1.2">'
            f'<animate attributeName="height" values="4;10;5;9;4" dur="1.1s" repeatCount="indefinite"/>'
            f'<animate attributeName="y" values="{eq_y + 6};{eq_y};{eq_y + 5};{eq_y + 1};{eq_y + 6}" dur="1.1s" repeatCount="indefinite"/>'
            f"</rect>"
            f'<rect x="{text_x + 4}" y="{eq_y + 1}" width="2.5" height="9" rx="1.2">'
            f'<animate attributeName="height" values="9;3;10;4;9" dur="0.9s" repeatCount="indefinite"/>'
            f'<animate attributeName="y" values="{eq_y + 1};{eq_y + 7};{eq_y};{eq_y + 6};{eq_y + 1}" dur="0.9s" repeatCount="indefinite"/>'
            f"</rect>"
            f'<rect x="{text_x + 8}" y="{eq_y + 3}" width="2.5" height="7" rx="1.2">'
            f'<animate attributeName="height" values="6;10;3;8;6" dur="1.25s" repeatCount="indefinite"/>'
            f'<animate attributeName="y" values="{eq_y + 4};{eq_y};{eq_y + 7};{eq_y + 2};{eq_y + 4}" dur="1.25s" repeatCount="indefinite"/>'
            f"</rect>"
            f"</g>"
        )
        status_x = text_x + 15
        status_color = accent
    else:
        eq_block = f'<circle cx="{text_x + 3.5}" cy="{status_y - 3.5}" r="3" fill="{dim}"/>'
        status_x = text_x + 11
        status_color = muted

    progress_block = ""
    if view.playing and pct > 0 and not compact:
        bar_y = pad + art - 4
        fill_w = max(4, round((text_w * pct) / 100))
        progress_block = (
            f'<rect x="{text_x}" y="{bar_y}" width="{text_w}" height="3.5" rx="1.75" fill="{bar_bg}"/>'
            f'<rect x="{text_x}" y="{bar_y}" width="{fill_w}" height="3.5" rx="1.75" fill="{accent}"/>'
        )

    font_stack = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label={title_attr}>'
        f"<defs>"
        f'<clipPath id="hm-art"><rect x="{pad}" y="{pad}" width="{art}" height="{art}" rx="{art_r}"/></clipPath>'
        f"</defs>"
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="14" fill="{bg}" stroke="{border}"/>'
        f"{art_block}"
        f"{eq_block}"
        f'<text x="{status_x}" y="{status_y}" font-family="{font_stack}" font-size="{status_size}" '
        f'font-weight="600" fill="{status_color}">{status_text}</text>'
        f'<text x="{width - pad}" y="{status_y}" text-anchor="end" font-family="{font_stack}" '
        f'font-size="10" font-weight="600" fill="{dim}">HomeMusic</text>'
        f'<text x="{text_x}" y="{title_y}" font-family="{font_stack}" font-size="{title_size}" '
        f'font-weight="700" fill="{fg}">{title_text}</text>'
        f'<text x="{text_x}" y="{sub_y}" font-family="{font_stack}" font-size="{sub_size}" '
        f'fill="{muted}">{sub_text}</text>'
        f"{progress_block}"
        f"</svg>"
    )
