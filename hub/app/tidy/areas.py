"""The areas of «Наведение порядка» a listener trusts it with («Доверие»): the title of each and the kinds of
proposal it covers."""

from __future__ import annotations

ALBUM_ATTACHMENTS = "album_attachments"


# area -> its title on the page and its kinds, in the order the look-through does them by itself: the artists before
# the doubles (a twin case joins the recordings of both itself)
AREAS: dict[str, tuple[str, tuple[str, ...]]] = {
    "titles": ("Лишнее в названиях", ("title",)),
    "cyrillic": ("Кириллица в названиях", ("cyrillic",)),
    "artists": ("Исполнители и двойники", ("twin", "artist", "profile")),
    "doubles": ("Одна запись дважды", ("double",)),
    "versions": ("Версии песен", ("version", "vtail")),
    "lyrics": ("Тексты песен", ("lyrics", "uncensor", "wrong_lyrics")),
    "censored_audio": ("Замена треков с цензурой", ("censored_audio",)),
    "broken_files": ("Замена битых и чужих файлов", ("wrong_file", "truncated_audio")),
    ALBUM_ATTACHMENTS: ("Издания, синглы и EP", ("album_edition",)),
}


AREA_OF = {kind: area for area, (_, ks) in AREAS.items() for kind in ks}
