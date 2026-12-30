"""The most listened tracks of an artist: in the order of the catalogs that rank them, each position with its source."""

from __future__ import annotations

from app.catalog.models import ArtistPage, CatalogArtist, CatalogTrack


def test_ranked_popular_keeps_the_source_for_each_position():
    from app.catalog import popular

    def page(source, titles):
        artist = CatalogArtist(ref=f"{source}:7", source=source, id="7", name="TAK")
        tracks = [CatalogTrack(ref=f"{source}:{i}", source=source, id=str(i), title=title,
                               artist=artist.name, artist_ref=artist.ref) for i, title in enumerate(titles)]
        return ArtistPage(artist=artist, top_tracks=tracks)

    spotify = page("sp", ["PPPP", "numb numb"])
    deezer = page("dz", ["numb numb", "LEMON"])
    apple = page("am", ["numb numb", "Apple Song"])
    yandex = page("ym", ["mochimochi", "Psycho Mode", "a guest track"])
    yandex.top_tracks[-1].artist_ref = "ym:99"

    ranked = popular.ranked([yandex, deezer, apple, spotify])
    assert [(t.title, service) for t, service in ranked] == [
        ("PPPP", "spotify"), ("numb numb", "spotify"),
        ("mochimochi", "yandex"), ("Psycho Mode", "yandex"),
        ("Apple Song", "applemusic"),
    ]
    # Legacy Deezer tracks are only used when no clean catalog returns results.
    assert [(t.title, service) for t, service in popular.ranked([deezer])] == [
        ("numb numb", "deezer"), ("LEMON", "deezer"),
    ]
