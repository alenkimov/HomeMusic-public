"""The artists of the search: empty profiles and ones hidden by hand go apart, the rest in the order looked for."""

from __future__ import annotations

from app.api import search
from app.catalog import profiles
from app.catalog.models import CatalogArtist, SearchResults
from app.db import session_scope
from tests.test_flow import env as env  # the fixture
from tests.test_flow import src_mp3 as src_mp3  # its file


def artist(ref: str, name: str, fans: int | None = None) -> CatalogArtist:
    source, _, id_ = ref.partition(":")
    return CatalogArtist(ref=ref, source=source, id=id_, name=name, nb_fans=fans)


async def test_empty_and_hidden_profiles_go_apart_and_the_very_name_comes_first(env, monkeypatch):
    releases = {"sp:bones": 108, "dz:bones": 90, "sp:suicide": 70, "sp:boney": 40, "sp:empty1": 0, "sp:empty2": 0,
                "sp:noise": 3}
    looked: list[str] = []

    async def releases_of(ref):
        looked.append(ref)
        return releases.get(ref)

    monkeypatch.setattr(profiles, "releases_of", releases_of)
    spotify = SearchResults(artists=[
        artist("sp:bones", "BONES", 2_000_000), artist("sp:suicide", "$uicideboy$", 9_000_000),
        artist("sp:boney", "Boney M.", 3_000_000), artist("sp:empty1", "Bones"), artist("sp:empty2", "BONES", 436),
        artist("sp:noise", "Bones"),
    ])
    deezer = SearchResults(artists=[artist("dz:bones", "BONES", 500_000)])
    c = env["client"]
    assert (await c.post("/api/catalog/hidden-artists", json={"ref": "sp:noise", "name": "Bones"})).status_code == 204

    async def found(complete: bool = True):
        async with session_scope() as s:
            out, _, _ = await search._catalog_matches(s, [spotify, deezer], 1, "bones", complete=complete)
            await s.commit()
        return [(a.ref, a.hidden) for a in out]

    # the very name first (more followers before); then the rest; apart: the hidden and the empty
    got = await found()
    assert got[:4] == [("sp:bones", None), ("dz:bones", None), ("sp:suicide", None), ("sp:boney", None)]
    assert sorted(got[4:]) == [("sp:empty1", "empty"), ("sp:empty2", "empty"), ("sp:noise", "hidden")]
    # looked at once: kept, not asked again
    n = len(looked)
    await found()
    assert len(looked) == n
    # brought back by hand: shown again
    assert [a["ref"] for a in (await c.get("/api/catalog/hidden-artists")).json()] == ["sp:noise"]
    assert (await c.delete("/api/catalog/hidden-artists/sp:noise")).status_code == 204
    assert ("sp:noise", None) in await found()


async def test_the_profiles_called_as_asked_are_looked_at_first(env, monkeypatch):
    """A search looks at `CHECKS` profiles at most: the namesakes of the one looked for first, whatever catalog."""
    looked: list[str] = []

    async def releases_of(ref):
        looked.append(ref)
        return 0

    monkeypatch.setattr(profiles, "releases_of", releases_of)
    monkeypatch.setattr(profiles, "CHECKS", 2)
    spotify = SearchResults(artists=[artist("sp:a", "Boney M."), artist("sp:b", "BONESAW")])
    yandex = SearchResults(artists=[artist("ym:1", "Bones"), artist("ym:2", "BONES")])
    async with session_scope() as s:
        await search._catalog_matches(s, [spotify, yandex], 1, "bones", complete=True)
    assert sorted(looked) == ["ym:1", "ym:2"]


async def test_an_empty_profile_is_looked_at_again_ever_later(env, monkeypatch):
    """Empty once: again after 30 days; empty again: after 90, then 180, then a year. One with music: after 30."""
    from sqlalchemy import select

    from app.models.artists import ArtistProfileCheck

    async with session_scope() as s:
        for streak in (1, 2, 3, 4, 9):
            await profiles.record(s, f"sp:e{streak}", 0)
            row = await s.get(ArtistProfileCheck, f"sp:e{streak}")
            row.empty_streak = streak
        await profiles.record(s, "sp:full", 5)
        await s.flush()
        days = {r.ref: profiles._again(r).days for r in (await s.execute(select(ArtistProfileCheck))).scalars()}
    assert days == {"sp:e1": 30, "sp:e2": 90, "sp:e3": 180, "sp:e4": 365, "sp:e9": 365, "sp:full": 30}
    async with session_scope() as s:  # a second empty looking in a row
        await profiles.record(s, "sp:e1", 0)
        assert (await s.get(ArtistProfileCheck, "sp:e1")).empty_streak == 2
        await profiles.record(s, "sp:e1", 3)  # music: the streak is over
        assert (await s.get(ArtistProfileCheck, "sp:e1")).empty_streak == 0


def test_only_a_profile_s_own_releases_count():
    from app.catalog.models import CatalogAlbum

    def rel(i, *refs):
        return CatalogAlbum(ref=f"sp:a{i}", source="sp", id=f"a{i}", title=f"A{i}", artist="X",
                            artist_ref=refs[0] if refs else None, artist_refs=list(refs))

    assert profiles.own("sp:me", [rel(1, "sp:me"), rel(2, "sp:other", "sp:me"), rel(3)]) == 2  # a guest's: not own
