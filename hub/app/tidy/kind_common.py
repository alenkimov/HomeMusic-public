"""What the kinds of proposals share: the sections, the tabs, what a text's lines are."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import Any

from sqlalchemy import case

from app.models.lyrics import Lyrics
from app.models.tidy import TidyProposal

SECTIONS = ("names", "twins", "versions", "artists", "albums", "lyrics", "imports", "files")


TITLES = {"names": "Названия", "twins": "Двойники", "versions": "Версии и дубли", "artists": "Исполнители", "albums": "Альбомы",
          "lyrics": "Тексты", "imports": "Импорт", "files": "Записи"}


# The page's tabs: what a question is about — the artist, the album, the track, the text — whatever is to be done of
# it; and within a tab, what is to be done (`FIXES`). `section` above is something else: what may not be asked of one
# subject twice at a time (a name and a name), kept with the proposal.
TABS = ("artists", "albums", "tracks", "lyrics")


TAB_TITLES = {"artists": "Исполнители", "albums": "Альбомы", "tracks": "Треки", "lyrics": "Тексты"}


FIXES: dict[str, tuple[str, str]] = {  # kind -> (fix, its title)
    "twin": ("twins", "Двойники"),
    "artist": ("merge", "Один исполнитель"),
    "profile": ("profiles", "Пустые профили"),
    "title": ("names", "Названия"),
    "cyrillic": ("names", "Названия"),
    "album_edition": ("editions", "Издания и синглы"),
    "version": ("versions", "Версии"),
    "vtail": ("versions", "Версии"),
    "double": ("doubles", "Дубли"),
    "listen": ("doubles", "Дубли"),
    "import_match": ("imports", "Импорт"),
    "lyrics": ("lines", "Лишние строки"),
    "uncensor": ("censored", "Цензура"),
    "wrong_lyrics": ("wrong_lyrics", "Не тот текст"),
    "wrong_file": ("wrong_file", "Не та запись"),
    "censored_audio": ("censored_audio", "Цензура в аудио"),
    "truncated_audio": ("truncated_audio", "Обрезанный файл"),
}


FIX_TITLES = dict(FIXES.values())


def tab_of(kind: str, subject_type: str) -> str:
    if kind in ("lyrics", "uncensor", "wrong_lyrics"):
        return "lyrics"
    return {"artist": "artists", "album": "albums", "release": "albums"}.get(subject_type, "tracks")


def tab_column() -> Any:
    """`tab_of` in SQL."""
    p = TidyProposal
    return case((p.kind.in_(("lyrics", "uncensor", "wrong_lyrics")), "lyrics"), (p.subject_type == "artist", "artists"),
                (p.subject_type.in_(("album", "release")), "albums"), else_="tracks")


def fix_column() -> Any:
    """`FIXES` in SQL: the fix of a proposal's kind."""
    by_fix: dict[str, list[str]] = defaultdict(list)
    for kind, (fix, _) in FIXES.items():
        by_fix[fix].append(kind)
    return case(*((TidyProposal.kind.in_(kinds), fix) for fix, kinds in by_fix.items()), else_=TidyProposal.kind)


def text_lines(row: Lyrics | None) -> list[str]:
    """A text as the lines a proposal names by their places: the timed lines, else the plain text's."""
    if row is None:
        return []
    if row.lines_json:
        return [ln.get("text", "") for ln in row.lines_json]
    return (row.plain or "").split("\n")


def text_hash(row: Lyrics | None) -> str | None:
    if row is None or row.kind == "none":
        return None
    return hashlib.sha1("\n".join(text_lines(row)).encode()).hexdigest()[:16]
