"""A track's version as its name says it: the tails with a word of a version (all of each), or the one told."""

from __future__ import annotations

import pytest

from app.library.version_tail import asked, split


@pytest.mark.parametrize(("title", "name", "version"), [
    ("裏表ラバーズ -MIKUNOPOLIS in LOS ANGELES Live-", "裏表ラバーズ", "MIKUNOPOLIS in LOS ANGELES Live"),
    ("1/6 -out of the gravity- -MIKUNOPOLIS in LOS ANGELES Live-", "1/6 -out of the gravity-", "MIKUNOPOLIS in LOS ANGELES Live"),
    ("Reunion -Hello ver.-", "Reunion", "Hello ver."),
    ("A New Kind Of Love (Demo)", "A New Kind Of Love", "Demo"),
    ("Song (Live) [Remastered 2019]", "Song", "Live, Remastered 2019"),
    ("Childhood's End - 2015 Remaster", "Childhood's End", "2015 Remaster"),
    ("Муси-пуси (Speed Up)", "Муси-пуси", "Speed Up"),
    ("Sweet Dreams (Are Made Of This)", "Sweet Dreams (Are Made Of This)", None),  # the name's
    ("Where Is My Mind? (из фильма «Бойцовский клуб»)", "Where Is My Mind? (из фильма «Бойцовский клуб»)", None),
    ("Mix Tape", "Mix Tape", None),
    ("(Live)", "(Live)", None),  # nothing but a tail: the name
])
def test_a_name_s_version_is_its_tails_with_a_word_of_one(title, name, version):
    assert split(title) == (name, version)


def test_a_tail_with_no_word_of_a_version_is_asked_and_told():
    assert asked("Valak Mountain (Night)") == "Night"
    assert asked("Reunion -Hello ver.-") is None  # the rule reads it
    assert split("Valak Mountain (Night)", "Night") == ("Valak Mountain", "Night")
