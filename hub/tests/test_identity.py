"""What is one and the same (`app.identity`): clues summed into bands, tracklists laid side by side."""

from __future__ import annotations

import pytest

from app.identity.clues import Bands, Clue, judge, veto
from app.identity.tracklists import Item, align


def test_clues_add_up_to_a_band_and_a_veto_outweighs_them_all():
    bands = Bands(sure=9, ask=5)
    assert judge([Clue("alias", 4, ""), Clue("sound", 3, "")], bands).band == "ask"
    assert judge([Clue("alias", 4, ""), Clue("sound", 3, ""), Clue("album", 2, "")], bands).band == "sure"
    assert judge([Clue("alias", 4, "")], bands).band == "no"
    vetoed = judge([Clue("upc", 10, ""), veto("day", "Вышли в разные дни")], bands)
    assert (vetoed.band, vetoed.vetoed, vetoed.score) == ("no", True, 10)
    with pytest.raises(ValueError):
        Bands(sure=5, ask=9)


def test_a_bonus_track_in_the_middle_is_passed_over():
    """The deluxe has one more track between the others: the rest are paired in order all the same."""
    standard = [Item(200), Item(180), Item(240)]
    deluxe = [Item(201), Item(95), Item(181), Item(239)]
    lined = align(standard, deluxe)
    assert lined.pairs == ((0, 0), (1, 2), (2, 3))
    assert not lined.whole  # one release is not the other: a track has no pair


def test_codes_and_versions_tell_tracks_apart_whatever_their_length():
    assert not align([Item(200, code="USAAA2100001")], [Item(200, code="USAAA2100002")]).pairs
    assert not align([Item(200, version="")], [Item(200, version="live")]).pairs
    assert not align([Item(200, explicit=True)], [Item(200, explicit=False)]).pairs
    assert align([Item(None, code="usaaa2100001")], [Item(200, code="USAAA2100001")]).all_coded
    assert not align([Item(None)], [Item(200)]).pairs  # nothing tells them alike


def test_an_album_not_all_downloaded_is_told_by_the_tracks_it_has():
    from app.tidy.twins import _same_tracks

    full = [Item(77), Item(210), Item(223), Item(209), Item(190)]
    some = [Item(211), Item(208)]  # the 2nd and the 4th, downloaded
    assert _same_tracks(some, full)
    assert not _same_tracks([Item(211)], full)  # one track tells too little
    assert not _same_tracks([Item(211), Item(300)], full)  # one of them is of no track there
