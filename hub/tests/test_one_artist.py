"""One artist here is one wherever the catalogs part their names: the library's album of «Аукцыон» is the catalog's
album of «Auktyon» (Spotify writes the band so), and a file of «Auktyon» goes into it."""

from __future__ import annotations

from datetime import date

from app.catalog.models import CatalogAlbum, CatalogTrack
from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file


async def _library_album() -> int:
    from app.catalog import profiles
    from app.db import session_scope
    from app.library import artists
    from app.models.library import Album

    async with session_scope() as s:
        band = await artists.who(s, "Аукцыон")
        await artists.add_name(s, None, band, "Auktyon")
        await profiles.tie_profile(s, band.id, "sp:auktyon")
        album = Album(uid="mechty", title="Мечты", album_artist="Аукцыон", year=2020)
        s.add(album)
        await s.flush()
        return album.id


async def test_the_library_s_album_is_the_catalog_s_under_another_name_of_its_artist(env):
    from app.db import session_scope
    from app.library import owned

    album_id = await _library_album()
    spotify = CatalogAlbum(source="sp", id="m", ref="sp:m", title="Мечты", artist="Auktyon", artist_ref="sp:auktyon",
                           record_type="album", release_date=date(2020, 4, 24), nb_tracks=1,
                           tracks=[CatalogTrack(source="sp", id="t", ref="sp:t", title="Тиша", artist="Auktyon", duration_s=350)])
    async with session_scope() as s:
        [out] = await owned.annotate_albums(s, [spotify])
    assert out.library_album_id == album_id


async def test_a_file_of_another_name_of_the_artist_goes_into_their_album(env):
    from app.db import session_scope
    from app.library import importer

    album_id = await _library_album()
    async with session_scope() as s:
        found = await importer.find_album(s, title="Мечты", album_artist="Auktyon", deezer_album_id=None)
    assert found is not None and found.id == album_id
