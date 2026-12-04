"""One vocabulary of what a name says of its version (`app/matching/versions.py`): another recording, a track's own
cut, another edition, a catalog's label — each told apart, the same wherever a name is read."""

from __future__ import annotations

import re
from pathlib import Path

from app.matching import versions


def test_single_version_is_a_cut_of_a_track_and_a_label_of_a_release():
    assert versions.track_version("Wake Me Up (Single Version)") == ("wake me up", "single version")
    assert versions.release_title("Wake Me Up (Single Version)") == "Wake Me Up"
    assert versions.track_version("Song (Album Version)")[1] is None  # the album's own recording
    assert versions.track_version("Stop (String Quintet Version)")[1] is not None  # another recording


def test_an_edition_with_more_tracks_is_told_however_its_catalog_calls_it():
    for title in ("Juno (Deluxe)", "Thriller (25th Anniversary Edition)", "Album (Expanded Edition)",
                  "Album - Special Edition"):
        assert versions.expanded(title), title
    assert not versions.expanded("Something Special")  # a name
    assert versions.without_expanded("Thriller (25th Anniversary Edition)") == "Thriller"
    assert versions.edition_marks("Kiss Land (Deluxe)") == {"deluxe"}
    assert versions.edition_marks("Wake Me Up (Single Version)") == frozenset()


def test_the_web_reads_the_tails_of_names_with_the_same_words():
    """The grey version after a track's name is read in the browser too (`web/src/lib/versionTail.ts`)."""
    web = (Path(__file__).resolve().parents[2] / "web/src/lib/versionTail.ts").read_text(encoding="utf-8")
    body = re.search(r"\(\?:(.*?)\)\(\?!\[", "".join(re.findall(r"String\.raw`([^`]*)`", web)), re.S)
    assert body and body[1] == versions.TAIL_WORDS_PATTERN, "versionTail.ts and versions.TAIL_WORDS_PATTERN differ"
