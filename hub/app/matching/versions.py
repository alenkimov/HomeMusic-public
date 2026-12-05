"""What a name says of its version — one vocabulary, asked by every place that reads it.

A name may say four different things, and a reader must not take one for another:

* **another recording** of the song (`KINDS`): a remix, a live take, sped up, an instrumental… — another track;
* **a track's own cut** (`TRACK_EDITS`): «Single Version», «Radio Edit» — the same performance, cut otherwise (often
  shorter): of a *track*, another recording, told by its length;
* **another edition of a release** (`EDITIONS`): Deluxe, Expanded, Anniversary, a remaster — the release again, with
  more or other tracks;
* **what only one catalog writes** of a release (`RELEASE_LABELS`): «(Single Version)» of Yandex over the single
  Spotify calls by its name alone, «(Original)», «(Explicit)» — the same release.

«Single Version» is in two of them on purpose: of a track it is a cut, of a release it is a label.

Words that say «version» but nothing of which (`BENIGN`: «Remastered», «Album Version», «OST») change no recording.
The tails a name ends in are versions when a word of these is in them (`TAIL_WORDS`, shown grey after a track's
name: `app/library/version_tail.py`, and the same in the web, `web/src/lib/versionTail.ts`, kept alike by a test).
"""

from __future__ import annotations

import re

# (kind, pattern) in priority order; the kind is what counts when comparing versions
KINDS: list[tuple[str, str]] = [
    ("karaoke", r"karaoke|караоке"),
    ("instrumental", r"instrumental\w*|инструментал\w*|минус\w*|minus\s?one|backing\s+track|a\s?cappella|acapella"),
    ("cover", r"cover|covered\s+by|кавер\w*"),
    ("slowed", r"slowed|reverb|замедл\w*"),
    ("sped up", r"sped\s?up|speed\s?up|nightcore|ускор\w*"),
    ("8d", r"8d(?:\s+audio)?"),
    ("bass boosted", r"bass\s?boost\w*"),
    ("remix", r"remix\w*|rmx|ремикс\w*|bootleg|rework|flip|(?<!original )(?<!album )mix|vip|dub"),
    ("acoustic", r"acoustic\w*|акустик\w*|акустич\w*|unplugged|piano\s+version"),
    ("live", r"live|лайв|концерт\w*|concert|живой|живьем"),
    ("demo", r"demo|демо"),
    ("extended", r"extended"),
    ("edit", r"(?<!radio )(?<!clean )edit"),
]
# version-ish words that change no recording (no penalty when compared to the plain title)
BENIGN = (
    r"remaster\w*|ремастер\w*|version|versión|версия|ver|mono|stereo|original\s+mix|album\s+version|soundtrack|ost|"
    r"deluxe|bonus\s+track|anniversary|single\s+version|сингл|edition"
)
# the kinds a track of a single may be, set apart from the album's recording of the song
TRACK_KINDS = {"remix", "live", "acoustic", "instrumental", "extended", "edit", "demo", "sped up", "slowed"}
# a track's own cut of the recording: another track, told by its length
TRACK_EDITS = re.compile(r"\b(single version|radio (?:edit|version))\b", re.I)
_TRACK_EDIT_SUFFIX = re.compile(r"(?:\s*\(|\s+-\s+)([^()]*\b(?:radio (?:edit|version)|single version)\b)[\s)]*$", re.I)
_A_CAPPELLA = re.compile(r"[\s\-–—([]+(a\s*cap{1,2}ella)(?:\s+version)?[\s)\]]*$", re.I)
# a version named as such: «String Quintet Version», «Orchestral Version», «Версия 2026» — another recording of the
# song; not the album's own one («Album Version», «Original Version»)
_NAMED_VERSION = re.compile(r"\bversion\b|\bверси[яи]\b", re.I)
_SAME_AS_ALBUM = re.compile(r"\b(?:album|original|lp|main|explicit|clean|dirty)\s+version\b", re.I)

# another edition of a release
EDITIONS = re.compile(
    r"\b(?:deluxe|expanded|anniversary|remaster\w*|reissue|bonus|international edition|"
    r"special edition|limited edition|standard edition|complete edition|super deluxe|mono|stereo|clean|explicit)\b"
    r"|デラックス|リマスター|限定盤|通常盤|初回盤|делюкс|ремастер\w*",
    re.IGNORECASE,
)
# an edition with more tracks than the album: what is put with the album as its Deluxe
# — «Deluxe» however it is written; the rest in brackets or with «Edition» («Something Special» is a name)
_MORE = r"(?:\d+(?:st|nd|rd|th)\s+)?(?:expanded|anniversary|complete|special|bonus\s+tracks?)"
_EXPANDED = re.compile(
    r"[\s\-–—([]+(?:super\s+)?deluxe(?:\s+(?:edition|version))?[\s)\]]*$"
    rf"|\s*[(\[]\s*{_MORE}(?:\s+(?:edition|version))?\s*[)\]]\s*$"
    rf"|\s+[-–—]\s+{_MORE}\s+(?:edition|version)\s*$", re.I)
# what only one catalog writes of a release
_RELEASE_LABEL = re.compile(
    r"\s*[(\[]\s*(?:single version|album version|original version|original|explicit|explicit version"
    # a soundtrack said so by one catalog of the release named for its film or series («… Opening Theme (Soundtrack)»)
    r"|(?:original\s+)?(?:motion\s+picture\s+|television\s+|tv\s+|game\s+)?soundtrack|ost)\s*[)\]]\s*$", re.I)
_TAIL = re.compile(r"\s*[(\[]\s*([^()\[\]]+?)\s*[)\]]\s*$")
# the guests a catalog writes in a release's name («Wah Wah World (feat. Hatsune Miku & Kagamine Rin)» of Yandex,
# «Wah Wah World» of Deezer): credits, not the name
_GUESTS = re.compile(r"\s*[(\[]\s*(?:feat\.?|ft\.?|featuring)\s[^()\[\]]*[)\]]\s*$"
                     r"|\s+(?:feat\.|ft\.|featuring)\s[^()\[\]]+$", re.I)
# a single of a song sped up or slowed down, said in its name («Song Sped Up», «Song (Slowed + Reverb)»)
_SPEED = re.compile(r"[\s\-–—([]+(sped\s*up|speed\s*up|slowed)(?:\s*[+&]\s*reverb)?[\s)\]]*$", re.I)

# the words that make a tail of a track's name its version (shown grey after the name)
TAIL_WORDS_PATTERN = (
    r"live|ver\.?|version|versión|remix(?:ed)?|rmx|mix|edit|acoustic|acústico|demo|instrumentals?|"
    r"remaster(?:ed)?|sped[\s-]*up|speed[\s-]*up|slowed|reverb|nightcore|cover|unplugged|radio|extended|bootleg|"
    r"karaoke|a\s?cappella|acapella|session|dub|vip|flip|reprise|alternate|alt\.?|mono|stereo|remake|"
    r"ремикс|версия|акустика|лайв|кавер"
)
TAIL_WORDS = re.compile(rf"(?<![\w])(?:{TAIL_WORDS_PATTERN})(?![\w])", re.IGNORECASE)


def track_version(title: str) -> tuple[str, str | None]:
    """A track's name as compared, and the version it says, if it says another recording or a cut of it (`None`:
    the recording the name alone is)."""
    from app.matching.normalize import normalize_title, version_kind

    if marker := _A_CAPPELLA.search(title):
        return normalize_title(title[:marker.start()]).text, "a cappella"
    if marker := _TRACK_EDIT_SUFFIX.search(title):
        return normalize_title(title[:marker.start()]).text, marker[1].casefold()[:64]
    name = normalize_title(title)
    if name.version and (TRACK_EDITS.search(name.version) or version_kind(name.version) in TRACK_KINDS or (
            _NAMED_VERSION.search(name.version) and not _SAME_AS_ALBUM.search(name.version))):
        return name.text, name.version[:64]
    return name.text, None


def edition_marks(title: str) -> frozenset[str]:
    """The words that tell an edition of a release apart («deluxe», «remastered»…), as a set to compare."""
    return frozenset(m.casefold() for m in EDITIONS.findall(release_title(title)))


def release_title(title: str) -> str:
    """A release's name without what only one catalog writes of it: a label («(Single Version)», «(Original)»), a
    tail that says again what the name says («Live At SoFi Stadium (Live)»), its guests («(feat. X)»)."""
    while True:
        cut = _GUESTS.sub("", _RELEASE_LABEL.sub("", title)) or title
        if (m := _TAIL.search(cut)) and set(m[1].casefold().split()) <= set(cut[:m.start()].casefold().split()):
            cut = cut[:m.start()]
        if cut == title:
            return title
        title = cut


def expanded(title: str) -> bool:
    """An edition of an album with more tracks than it: Deluxe, Expanded, Anniversary, Special, Complete."""
    return bool(_EXPANDED.search(title))


def without_expanded(title: str) -> str:
    """The album's name under its Deluxe's («Juno (Deluxe)» → «Juno»)."""
    return _EXPANDED.sub("", title)


def speed(title: str) -> tuple[str, str | None]:
    """A single's name and its speed, if its name says it («Song Sped Up» → «song», «sped up»)."""
    from app.matching.normalize import normalize_title, version_kind

    if match := _SPEED.search(title):
        return normalize_title(title[:match.start()]).text, version_kind(match[1])
    normal = normalize_title(title)
    return normal.text, version_kind(normal.version)
