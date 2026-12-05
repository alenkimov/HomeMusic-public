from datetime import date
from types import SimpleNamespace

from sqlalchemy import select

from app.catalog import corrections, release_matches
from app.catalog.cache import cache_set
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.catalog.yandex_catalog import album_of
from app.db import session_scope
from app.jobs.download_meta import query_from_track
from app.library import catalog_tracks, versions
from app.listen import remembered
from app.models.catalog import CatalogCorrection
from app.providers.base import Candidate, TrackQuery
from tests.test_flow import env as env
from tests.test_flow import src_mp3 as src_mp3


def _release(source, title_at_four):
    songs = ["Professional", "Wanderlust", "Pretty", title_at_four]
    return CatalogAlbum(
        ref=f"{source}:album", source=source, id="album", title="Kiss Land (Deluxe)", artist="The Weeknd",
        nb_tracks=len(songs), tracks=[
            CatalogTrack(ref=f"{source}:{i}", source=source, id=str(i), title=title, artist="The Weeknd",
                         album_ref=f"{source}:album", album_title="Kiss Land (Deluxe)", duration_s=306, track_no=i)
            for i, title in enumerate(songs, 1)
        ],
    )


async def test_yandex_keeps_both_years_and_records_the_edition_correction(env):
    raw = SimpleNamespace(id=29621442, title="Starboy", version="Deluxe", artists=[], year=2016,
                          release_date="2023-03-14T00:00:00+03:00")
    album = album_of(raw)
    assert album.year == 2023
    assert album.source_year == 2016
    assert album.original_release.year == 2016
    assert album.release_date == date(2023, 3, 14)
    async with session_scope() as s:
        await corrections.observe_dates(s, [album])
        seen, = await corrections.albums(s, [album])
        assert [(edit.before, edit.value) for edit in seen.corrections] == [("2016", "2023-03-14")]


async def test_external_tracklist_patches_only_the_remix_slot_and_pins_the_recording(env, monkeypatch):
    spotify = _release("sp", "Wanderlust")
    yandex = _release("ym", "Wanderlust (Pharrell Remix)")
    evidence = corrections.Evidence("itunes", "https://music.apple.com/us/album/1", "Kiss Land", "The Weeknd",
                                    {(1, t.track_no): corrections.EvidenceTrack(t.title, t.duration_s) for t in yandex.tracks})
    queried = []

    async def sources(album, count, upc):
        queried.append(album.ref)
        return [evidence]

    monkeypatch.setattr(corrections, "_sources", sources)
    async with session_scope() as s:
        assert await corrections.reconcile(s, [spotify, yandex]) == [("sp:4", "track_title")]
        fixed, = await corrections.albums(s, [spotify])
        assert spotify.tracks[3].title == "Wanderlust"
        assert fixed.tracks[1].title == "Wanderlust"
        assert fixed.tracks[3].title == "Wanderlust (Pharrell Remix)"
        assert fixed.tracks[3].corrections[0].url == evidence.url
        assert query_from_track(fixed.tracks[3]).yandex_id == "4"
        assert await corrections.reconcile(s, [spotify, yandex]) == []
        assert queried == ["sp:album"]
        saved = await s.scalar(select(CatalogCorrection))
        assert saved.before == "Wanderlust"

        original = await catalog_tracks.of_catalog(s, spotify.tracks[1])
        remix = await catalog_tracks.of_catalog(s, spotify.tracks[3])
        confirmed_source = await catalog_tracks.of_catalog(s, yandex.tracks[3])
        await versions.link(s, None, original, remix)
        assert await versions.counts(s, [confirmed_source.id]) == {confirmed_source.id: 2}
        assert await versions.card(s, confirmed_source) == await versions.card(s, remix)

    wrong = TrackQuery(artist="The Weeknd", title="Wanderlust", yandex_id="2")
    candidate = Candidate(provider="yandex", provider_id="2", title=wrong.title, artist=wrong.artist,
                          page_url="https://music.yandex.ru/track/2")
    await cache_set("listen:sp:4", {
        "kind": "full", "artist": wrong.artist, "title": wrong.title, "pquery": wrong.model_dump(),
        "candidate": candidate.model_dump(mode="json"),
    }, 60)
    assert await remembered._remembered("sp:4") is None


async def test_confirmed_edition_allows_a_second_of_rounding_without_cover():
    def edition(source, last_duration):
        songs = [CatalogTrack(ref=f"{source}:{i}", source=source, id=str(i), title=f"Song {i}",
                              artist="The Weeknd", duration_s=last_duration if i == 9 else 210 + i, track_no=i)
                 for i in range(1, 10)]
        return CatalogAlbum(ref=f"{source}:album", source=source, id="album", title="Starboy (Deluxe)",
                            artist="The Weeknd", release_date=date(2023, 3, 14), nb_tracks=9, tracks=songs)

    async def no_cover(_album):
        return None

    spotify = edition("sp", 221)
    assert (await release_matches.same_release(spotify, edition("ym", 222), no_cover)).one
    assert not (await release_matches.same_release(spotify, edition("ym", 223), no_cover)).one
