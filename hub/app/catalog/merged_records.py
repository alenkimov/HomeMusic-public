"""One release or recording as several catalogs give it: the name that reads best here and the others, the credits
the catalogs agree on."""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.catalog.credits import names as credit_names
from app.catalog.credits import preferred as preferred_credits
from app.catalog.models import CatalogTrack
from app.library import artists
from app.matching.normalize import has_cyrillic

# letters a listener here does not read: Japanese, Chinese, Korean, Hebrew, Arabic, Thai…
_UNREAD = re.compile(r"[\u0590-\u08ff\u0e00-\u0eff\u1100-\u11ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
                     r"\uf900-\ufaff\uff66-\uff9f]")


def readability(title: str) -> int:
    """How well a name reads here: Cyrillic 0, Latin 1, written in other letters (Japanese, Korean…) 2."""
    if _UNREAD.search(title):
        return 2
    return 0 if has_cyrillic(title) else 1


def readable(title: str, names: Iterable[str]) -> tuple[str, list[str]]:
    """The name of a release (or a track) that is shown, of all the catalogs give it: the one that reads best
    («DecoMiku LIVE starring Hatsune Miku» of Deezer rather than «デコミク LIVE starring 初音ミク『Hello』» of Spotify,
    «Чёрная речка» rather than «Chernaya Rechka»); an equal one, the first. The rest are its other names."""
    candidates = [title, *(n for n in names if n.strip())]
    best = min(candidates, key=readability)
    return best, alternate_titles(best, candidates)


def alternate_titles(title: str, names: Iterable[str]) -> list[str]:
    unique = {artists.key(title): title}
    for name in names:
        if name.strip():
            unique.setdefault(artists.key(name), name)
    return list(unique.values())[1:]


def combined_track(group: list[CatalogTrack]) -> CatalogTrack:
    head, *others = group
    credits = preferred_credits(group)
    spotify = next((t for t in group if t.source == "sp"), None)
    title, names = readable(head.title, [*head.alternate_titles, *(t.title for t in others)])
    explicit: bool | None = (
        True if any(t.explicit is True for t in group)
        else False if any(t.explicit is False and t.source not in ("dz", "sp") for t in group)
        else head.explicit
    )
    isrc = next((t.isrc for t in group if t.isrc and t.explicit is not False), None) or next(
        (t.isrc for t in group if t.isrc), None
    )
    album_source = next((t for t in group if t.album_ref), None)
    album_update = (
        {"album_ref": album_source.album_ref, "album_title": head.album_title or album_source.album_title}
        if head.album_ref is None and album_source is not None
        else {}
    )
    return head.model_copy(update={
        "title": title,
        "alternate_titles": names,
        "artist": credits.artist,
        "artists": credit_names(credits),
        "artist_ref": credits.artist_ref,
        "artist_refs": credits.artist_refs,
        "credits_complete": credits.credits_complete,
        "explicit": explicit,
        "isrc": isrc,
        **album_update,
        **({"spotify_id": spotify.id, "spotify_plays": spotify.spotify_plays} if spotify else {}),
    })
