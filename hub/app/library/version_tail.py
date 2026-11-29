"""A track's version as its name says it: the tail shown grey after the name, as Yandex does («A New Kind Of Love
Demo», «裏表ラバーズ MIKUNOPOLIS in LOS ANGELES Live») — of any track, a version of a song the library has or not.

The tail is what ends the name in brackets, between dashes (« -Hello ver.-»: the Japanese way) or after a dash
between spaces («Song - Live at Wembley»). It is a version when a word of a version is in it (`WORDS`): then the
whole tail is (« -MIKUNOPOLIS in LOS ANGELES Live-», not «Live» alone). Tails one after another are peeled while
each is one («Song (Live) [Remastered 2019]»). A tail with no such word — «(Speed Up)» (a version), «(Are Made Of
This)» (the name), «(из фильма «Бойцовский клуб»)» (a note: the name's) — is the AI's to say
(`app.tidy.scan._version_tails`): its word, when it is a version, is kept in `Track.version`.

The web reads names the same way (`web/src/lib/versionTail.ts`): keep the two alike. The files keep the whole name.
"""

from __future__ import annotations

import re

WORDS = re.compile(
    r"(?<![\w])(?:live|ver\.?|version|versión|remix(?:ed)?|rmx|mix|edit|acoustic|acústico|demo|instrumentals?|"
    r"remaster(?:ed)?|sped[\s-]*up|speed[\s-]*up|slowed|reverb|nightcore|cover|unplugged|radio|extended|bootleg|"
    r"karaoke|a\s?cappella|acapella|session|dub|vip|flip|reprise|alternate|alt\.?|mono|stereo|remake|"
    r"ремикс|версия|акустика|лайв|кавер)(?![\w])",
    re.IGNORECASE)
# the last tail of a name: (…), […], « -…-», « - …»
_TAIL = re.compile(r"\s*(?:\((?P<p>[^()]+)\)|\[(?P<b>[^\[\]]+)\]|\s[-–—](?P<w>[^-–—]+)[-–—]|\s[-–—]\s(?P<d>[^()\[\]]+?))\s*$")


def tail(title: str) -> tuple[str, str] | None:
    """The last tail of the name: (the name before it, what it says). None: the name ends in none."""
    m = _TAIL.search(title or "")
    if m is None or m.start() == 0:
        return None
    said = next(g for g in (m.group("p"), m.group("b"), m.group("w"), m.group("d")) if g is not None)
    return title[:m.start()].rstrip(), said.strip()


def split(title: str, said: str | None = None) -> tuple[str, str | None]:
    """(the name, its version) — the version as the tails say it, joined; `said`: the version the AI (or a person)
    told of the name's last tail, which has no word of a version in it. None: no version."""
    name, parts = (title or "").strip(), []
    while (t := tail(name)) is not None:
        before, text = t
        if WORDS.search(text) or (said and not parts and text == said):
            parts.insert(0, text)
            name = before
        else:
            break
    return (name, ", ".join(parts)) if parts and name else (title, None)


def asked(title: str) -> str | None:
    """The last tail of a name with no word of a version in it — what the AI is asked of. None: there is none."""
    if split(title)[1] is not None:
        return None
    t = tail(title)
    return t[1] if t and not WORDS.search(t[1]) else None
