"""Unit tests for fuzzy matching, keyboard layout swap, and `ё → е` lyrics normalization."""

from __future__ import annotations

from app.matching.search_keys import (
    damerau_distance,
    fold_text,
    fuzzy_word_edits,
    normalize_lyrics_search,
    swap_keyboard_layout,
)


def test_normalize_lyrics_search_folds_yo_and_whitespace():
    assert normalize_lyrics_search("  Алёна  придёт\n  Всё   хорошо ") == "алена придет\nвсе хорошо"


def test_swap_keyboard_layout():
    assert swap_keyboard_layout("fktyf") == "алена"
    assert swap_keyboard_layout("vjytnjxrf") == "монеточка"
    assert swap_keyboard_layout("кфььыеушт") == "rammstein"
    assert swap_keyboard_layout("12345") is None
    assert swap_keyboard_layout("abcабв") is None


def test_damerau_distance_and_fuzzy_word_edits():
    assert damerau_distance("aelna", "alena", 1) == 1
    assert damerau_distance("ramstein", "rammstein", 1) == 1
    assert damerau_distance("abcdef", "zzzzzz", 2) > 2

    target = fold_text("Алёна Беседа").split()
    assert fuzzy_word_edits(fold_text("Алена"), target) == 0
    assert fuzzy_word_edits(fold_text("Аелна"), target) == 1
    assert fuzzy_word_edits(fold_text("Бесида"), target) == 1
    assert fuzzy_word_edits(fold_text("СовсемДругое"), target) is None


def test_musicbrainz_fallback_uses_normalized_titles():
    from app.catalog.models import CatalogAlbum
    from app.search import _needs_musicbrainz_fallback

    alb = CatalogAlbum(ref="ym:1", source="ym", id="1", title="Гламур & Дерьмо", artist="Tony Reznik")
    assert _needs_musicbrainz_fallback("Гламур & Дерьмо", []) is True
    assert _needs_musicbrainz_fallback("Гламур & Дерьмо", [alb]) is False
    assert _needs_musicbrainz_fallback("Другой альбом", [alb]) is True
