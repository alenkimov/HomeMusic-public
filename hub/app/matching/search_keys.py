"""Normalized search and grouping keys stored on library rows for indexed SQL queries."""

from __future__ import annotations

from collections.abc import Mapping

from app.library.credits import main_artist
from app.matching.normalize import _clean, _prep, normalize_title, to_latin

_SPLIT_SEP = "\x1f"


def fold_text(text: str | None) -> str:
    """A name as it reads in Latin letters, without punctuation: «Деньги не проблема» and «Den'gi ne problema»,
    «ЛСП» and «LSP» fold to the same."""
    return to_latin(_clean(_prep(text)))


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
    norm_title = normalize_title(title).text
    main = main_artist(album_artist).casefold()
    if norm_title and main:
        return f"{norm_title}{_SPLIT_SEP}{main}"
    return None
