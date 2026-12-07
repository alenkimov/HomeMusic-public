"""A track's name is its name: who else is on it, and who made the beat, are not part of it.

Catalogs and files write credits into titles — «Marmalade (feat. Lil Yachty)», «Трек (prod. by X)». A guest is an
artist of the track and belongs with its artists, where everyone credited is shown anyway; a producer is neither
the name nor a performer, and has a place of their own (`Track.producer`, the file's PRODUCER tag). So where a
name comes into the Hub — a file brought in, a song met in a catalog, a list a catalog answers — it is cleaned
(`clean`): the guests go to the artists unless they are there already, the producer to their field, and the name
is what is left. What tells one recording from another — Remix, Live, Deluxe, Remastered — is the name's own and
stays. Only `feat.`, `ft.`, `featuring` and `prod.`, `prod. by`, `produced by`, «прод.» are read: a «with» is too
often a word of the name itself.

A name a listener wrote by hand is never cleaned: it is what they meant. The tracks the library had before this are
gone through once (`name_cleanup.pending`, `name_cleanup.apply` — a job), the files' tags with them.
"""

from __future__ import annotations

import re
from typing import Any

from app.library.credits import split_artists

# With a dot (`feat.`, `ft.`, `prod.`, `прод.`) no space is needed before the name (`feat.TaSk`);
# without a dot (`feat`, `ft`, `featuring`, `prod by`, `produced by`, `прод`) a space is required.
_GUEST_SEP = r"(?:(?:feat|ft)\.\s*|(?:featuring|feat|ft)\s+)"
_PROD_SEP = r"(?:prod\.\s+by\s+|(?:prod|прод)\.\s*|(?:prod(?:\s+by)?|produced\s+by|прод)\s+)"
_BARE_GUEST_SEP = r"(?:(?:feat|ft)\.\s*|(?:featuring|feat)\s+)"
_BARE_PROD_SEP = r"(?:prod\.\s+by\s+|(?:prod|прод)\.\s*|(?:prod\s+by|produced\s+by)\s+)"
# in brackets, anywhere in the name: «(feat. X)», «(feat.X)», «[prod. by Y]» — and one a catalog left unclosed at the
# end of the name: «Тает (feat. Джэйн Вернись»
_IN_BRACKETS = re.compile(rf"\s*[\(\[]\s*(?:(?P<g>{_GUEST_SEP})|(?P<p>{_PROD_SEP}))(?P<names>[^\(\)\[\]]+?)\s*(?:[\)\]]|$)",
                          re.IGNORECASE)
# after what a bracket says of the recording, behind a semicolon: «(Remix; feat. X)» — the bracket stays, «(Remix)»
_AFTER_SEMICOLON = re.compile(rf"\s*;\s*(?:(?P<g>{_GUEST_SEP})|(?P<p>{_PROD_SEP}))(?P<names>[^\(\)\[\]]+?)\s*(?=[\)\]])",
                              re.IGNORECASE)
# bare, after the name and before any bracket or a dash between spaces: «Song feat. X», «Song feat.X»,
# «Song - prod. by Y (Remix)», «Kagaminext feat. 鏡音リン ―10th ANNIVERSARY BEST―» (what follows the dash is the
# name's again). Bare, «ft» and «prod» need their dot (or «by»): without it they may be words of the name
_BARE = re.compile(
    rf"\s+(?:[-–—]\s*)?(?:(?P<g>{_BARE_GUEST_SEP})|(?P<p>{_BARE_PROD_SEP}))(?P<names>[^()\[\]―]+?)"
    rf"(?=\s*[\(\[―]|\s+[-–—]\s|\s+(?:[-–—]\s*)?(?:{_BARE_GUEST_SEP}|{_BARE_PROD_SEP})|\s*$)",
    re.IGNORECASE)


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _people(text: str) -> list[str]:
    """The names of a credit: by commas (a comma inside a name is kept by `split_artists`), and by «&»."""
    out: list[str] = []
    for part in split_artists(text):
        for name in re.split(r"\s+&\s+|、", part):  # «A & B», «鏡音リン、鏡音レン»
            name = name.strip(" .")
            if name and _key(name) not in {_key(x) for x in out}:
                out.append(name)
    return out


# UTF-8 read as Latin-1 somewhere before it came: «ÐÐ½Ð¾Ð²Ñ» of «Вновь» (a lead byte of Cyrillic, then a
# continuation byte, each as a Latin-1 character)
_MOJIBAKE = re.compile(r"[ÐÑ][\x80-\xbf]")


def readable(text: str) -> str:
    """The text as it was meant, where it came as UTF-8 read as Latin-1 («ÐÐ½Ð¾Ð²Ñ Ð¸ ÐÐ½Ð¾Ð²Ñ» — «Вновь и Вновь»);
    any other as it is («NIÑA», «MISSÃO» are Spanish and Portuguese)."""
    if not _MOJIBAKE.search(text):
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def clean(title: str | None) -> tuple[str, list[str], list[str]]:
    """A name without the credits written into it: (the name, the guests, the producers). A name that is nothing
    but a credit is left as it is. A name that came garbled («ÐÐ½Ð¾Ð²Ñ») is read as it was meant."""
    raw = readable(" ".join((title or "").split()))
    guests: list[str] = []
    producers: list[str] = []

    def take(m: re.Match[str]) -> str:
        (guests if m.group("g") else producers).extend(_people(m.group("names")))
        return ""

    name = _IN_BRACKETS.sub(take, _AFTER_SEMICOLON.sub(take, raw))
    while True:  # a guest and a producer may follow one another
        cut = _BARE.sub(take, name, count=1)
        if cut == name:
            break
        name = cut
    # what a cut leaves dangling: a separator between spaces at an edge («Song -» of «Song - prod. by X»); a dash
    # that is the name's own stays («Reunion -Hello ver.-», «-閑話-»), and a name nothing was cut of is as it was
    name = re.sub(r"^\s*[-–—|]+\s+|(?:\s+[-–—|]+)+\s*$", "", " ".join(name.split())).strip() if name != raw else raw
    if not name:
        return raw, [], []

    def once(names: list[str]) -> list[str]:
        out: list[str] = []
        for n in names:
            if _key(n) not in {_key(x) for x in out}:
                out.append(n)
        return out

    return name, once(guests), once(producers)


def with_guests(line: str | None, artists: list[str] | None, guests: list[str]) -> tuple[str, list[str]]:
    """The artists of a track with the guests its name credited: each added once, after the others, unless they
    are among them already. Returns (the line, the list)."""
    parts = split_artists(line)
    names = list(artists or [])
    have = {_key(x) for x in (*parts, *names)}
    text = (line or "").strip()
    for g in guests:
        if _key(g) in have:
            continue
        have.add(_key(g))
        text = f"{text}, {g}" if text else g
        if names:
            names.append(g)
    return text, names


def put_right(o: Any) -> None:
    """What a catalog says of a track, with its name cleaned: the guests among its artists, in their places."""
    name, guests, _ = clean(getattr(o, "title", None))
    if name == o.title:
        return
    o.title = name
    names = list(getattr(o, "artists", None) or [])
    have = {_key(x) for x in (*names, getattr(o, "artist", "") or "")}
    missing = [g for g in guests if _key(g) not in have]
    if missing and names:
        o.artists = [*names, *missing]
        refs = getattr(o, "artist_refs", None)
        if refs:
            o.artist_refs = [*refs, *([None] * (len(o.artists) - len(refs)))]


