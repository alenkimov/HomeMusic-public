"""A library track as the player sees it: its card (`app.library.cards`)."""

from __future__ import annotations

from app.catalog.schemas import TrackOut


class NdSongOut(TrackOut):
    """A Navidrome song as a catalog-like track: `ref` "dz:…" when the Hub knows its Deezer record, else
    "nd:<song>". In /nd/liked, catalog-only favorites may be unowned without an ND id."""

    nd_album_id: str | None = None
    nd_artist_id: str | None = None
    nd_artist_ids: list[str | None] = []  # the library artists of `artists`, in their order (None: unknown)
