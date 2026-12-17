"""Tests for character-span unmasking of timed karaoke words in `app.tidy.kind_lyrics._unmasked`."""

from __future__ import annotations

from app.tidy.kind_lyrics import _unmasked, heal_masked_words_from_text


def test_unmasked_merges_single_star_tokens():
    line = {
        "t": 24990,
        "text": "This **** is easy, I told you",
        "words": [
            {"t": 24990, "text": "This "},
            {"t": 25290, "text": "*"},
            {"t": 25300, "text": "*"},
            {"t": 25310, "text": "*"},
            {"t": 25320, "end": 25500, "text": "* "},
            {"t": 25510, "text": "is "},
            {"t": 25620, "text": "easy"},
        ],
    }
    out = _unmasked(line, ["shit"])
    assert out["text"] == "This shit is easy, I told you"
    assert out["words"] == [
        {"t": 24990, "text": "This "},
        {"t": 25290, "end": 25500, "text": "shit "},
        {"t": 25510, "text": "is "},
        {"t": 25620, "text": "easy"},
    ]


def test_unmasked_handles_mixed_letter_and_star_tokens_and_punctuation():
    line = {
        "t": 1000,
        "text": "Hi *****, give a f*** and ***ual",
        "words": [
            {"t": 1000, "text": "Hi "},
            {"t": 1100, "text": "*"},
            {"t": 1110, "text": "*"},
            {"t": 1120, "text": "*"},
            {"t": 1130, "text": "*"},
            {"t": 1140, "text": "*"},
            {"t": 1150, "text": ", "},
            {"t": 1200, "text": "give "},
            {"t": 1300, "text": "a "},
            {"t": 1400, "text": "f"},
            {"t": 1410, "text": "*"},
            {"t": 1420, "text": "*"},
            {"t": 1430, "text": "* "},
            {"t": 1500, "text": "and "},
            {"t": 1600, "text": "*"},
            {"t": 1610, "text": "*"},
            {"t": 1620, "text": "*"},
            {"t": 1630, "text": "ual"},
        ],
    }
    out = _unmasked(line, ["bitch", "fuck", "sexual"])
    assert out["text"] == "Hi bitch, give a fuck and sexual"
    assert "".join(w["text"] for w in out["words"]) == "Hi bitch, give a fuck and sexual"
    assert [w["text"] for w in out["words"]] == ["Hi ", "bitch", ", ", "give ", "a ", "fuck ", "and ", "sexual"]


def test_unmasked_merges_syllable_split_masks_without_duplicating_suffix():
    """Masks split across syllables like `['ni*', 'gga']` or `['бл*', 'я)']` must NOT produce `nigga gga` or `бля я)`."""
    en = {
        "t": 1000,
        "text": "She don't want a ni*gga",
        "words": [
            {"t": 1000, "text": "She "},
            {"t": 1100, "text": "don't "},
            {"t": 1200, "text": "want "},
            {"t": 1300, "text": "a "},
            {"t": 1400, "end": 1500, "text": "ni*", "part": True},
            {"t": 1500, "end": 1700, "text": "gga"},
        ],
    }
    out_en = _unmasked(en, ["nigga"])
    assert out_en["text"] == "She don't want a nigga"
    assert out_en["words"][-1] == {"t": 1400, "end": 1700, "text": "nigga"}

    ru = {
        "t": 2000,
        "text": "Подскажу (оу, бл*я)",
        "words": [
            {"t": 2000, "text": "Подскажу "},
            {"t": 2100, "text": "(оу, "},
            {"t": 2200, "text": "бл*", "part": True},
            {"t": 2300, "text": "я)"},
        ],
    }
    out_ru = _unmasked(ru, ["бля"])
    assert out_ru["text"] == "Подскажу (оу, бля)"
    assert "".join(w["text"] for w in out_ru["words"]) == "Подскажу (оу, бля)"


def test_unmasked_handles_spaceless_word_arrays():
    line = {
        "t": 1000,
        "text": "This **** is easy",
        "words": [
            {"t": 1000, "text": "This"},
            {"t": 1200, "text": "****"},
            {"t": 1400, "text": "is"},
            {"t": 1600, "text": "easy"},
        ],
    }
    out = _unmasked(line, ["shit"])
    assert [w["text"] for w in out["words"]] == ["This", "shit", "is", "easy"]


def test_unmasked_handles_hyphenated_multi_token_mask():
    line = {
        "t": 1000,
        "text": "Suck-a-****'ll help you",
        "words": [
            {"t": 1000, "text": "Suck"},
            {"t": 1050, "text": "-"},
            {"t": 1060, "text": "a"},
            {"t": 1070, "text": "-"},
            {"t": 1100, "text": "*"},
            {"t": 1120, "text": "*"},
            {"t": 1140, "text": "*"},
            {"t": 1160, "text": "*"},
            {"t": 1200, "text": "'ll "},
            {"t": 1300, "text": "help "},
            {"t": 1500, "text": "you"},
        ],
    }
    out = _unmasked(line, ["Suck-a-dick'll"])
    assert out["text"] == "Suck-a-dick'll help you"
    assert [w["text"] for w in out["words"]] == ["Suck-a-dick'll ", "help ", "you"]


def test_unmasked_handles_single_word_line_without_spaces():
    line = {
        "t": 107250,
        "text": "****!",
        "words": [
            {"t": 107250, "text": "*"},
            {"t": 110100, "text": "*"},
            {"t": 112950, "text": "*"},
            {"t": 115800, "text": "*"},
            {"t": 118650, "text": "!"},
        ],
    }
    out = _unmasked(line, ["Alright"])
    assert out["text"] == "Alright!"
    assert [w["text"] for w in out["words"]] == ["Alright", "!"]


def test_heal_masked_words_from_already_uncensored_text():
    line = {
        "t": 53070,
        "text": "I'm ready to fucking explode",
        "words": [
            {"t": 53070, "text": "I'm "},
            {"t": 53250, "text": "ready "},
            {"t": 53490, "text": "to "},
            {"t": 53580, "text": "f"},
            {"t": 53700, "text": "*"},
            {"t": 53820, "text": "cking "},
            {"t": 54030, "text": "explode"},
        ],
    }
    out = heal_masked_words_from_text(line)
    assert "".join(w["text"] for w in out["words"]) == "I'm ready to fucking explode"
