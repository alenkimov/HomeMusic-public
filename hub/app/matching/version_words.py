"""The words of a version, one vocabulary: the kinds a name may say a recording is, and the words that change no
recording (read by `app.matching.normalize` and `app.matching.versions`)."""

from __future__ import annotations

# (kind, pattern) in priority order; the kind is what counts when comparing versions
KINDS: list[tuple[str, str]] = [
    ("karaoke", r"karaoke|караоке"),
    ("a cappella", r"a\s?cap{1,2}ella"),
    ("instrumental", r"instrumental\w*|инструментал\w*|минус\w*|minus\s?one|backing\s+track"),
    ("cover", r"cover|covered\s+by|кавер\w*"),
    ("slowed", r"slowed|reverb|замедл\w*"),
    ("sped up", r"sped\s?up|speed\s?up|nightcore|ускор\w*"),
    ("8d", r"8d(?:\s+audio)?"),
    ("bass boosted", r"bass\s?boost\w*"),
    ("remix", r"remix\w*|rmx|ремикс\w*|bootleg|rework|flip|hoodtrap|breakcore|jersey\s?club|(?<!\d{4} )(?<!original )(?<!album )(?<!stereo )(?<!mono )(?<!single )mix|vip|dub"),
    ("acoustic", r"acoustic\w*|акустик\w*|акустич\w*|unplugged|piano\s+version"),
    ("live", r"live|лайв|концерт\w*|concert|живой|живьем"),
    ("demo", r"demo|демо"),
    ("extended", r"extended"),
    ("edit", r"(?<!radio )(?<!clean )edit"),
]


# version-ish words that change no recording (no penalty when compared to the plain title)
BENIGN = (
    r"remaster\w*|ремастер\w*|version|versión|версия|ver|mono|stereo|original\s+mix|album\s+version|single\s+mix|"
    r"stereo\s+mix|mono\s+mix|\d{4}\s+mix|soundtrack|ost|"
    r"deluxe|bonus\s+track|anniversary|single\s+version|сингл|edition"
)
