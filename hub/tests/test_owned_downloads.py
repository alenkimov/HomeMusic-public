"""A download asked again for a track that got its file meanwhile is done at once — not queued to be looked for."""

from __future__ import annotations

from sqlalchemy import select

from tests.test_plays import add_track
from tests.test_plays import env as env  # the fixture


async def test_a_retry_of_a_track_filed_meanwhile_is_done_not_queued(env):
    from app.db import session_scope
    from app.models.accounts import User
    from app.models.downloads import DownloadBatch, DownloadItem

    track_id = await add_track("Эдита Пьеха", "Я шагаю по Москве", "nd-moscow")
    async with session_scope() as s:
        user = (await s.execute(select(User).limit(1))).scalar_one()
        batch = DownloadBatch(user_id=user.id, origin="import")
        s.add(batch)
        await s.flush()
        failed = DownloadItem(batch_id=batch.id, user_id=user.id, status="failed", error="Не найдено",
                              query_json={"query": {"artist": "Edita Piekha", "title": "Я шагаю по Москве"},
                                          "meta": {"track_id": track_id}})
        other = DownloadItem(batch_id=batch.id, user_id=user.id, status="failed", error="Не найдено",
                             query_json={"query": {"artist": "Никто", "title": "Ничего"}, "meta": {}})
        s.add_all([failed, other])
        await s.flush()
        ids = [failed.id, other.id]
    r = await env["client"].post("/api/downloads/retry", json={"ids": ids})
    assert r.status_code == 200 and r.json() == {"queued": 1}, r.text
    async with session_scope() as s:
        done, queued = (await s.get(DownloadItem, ids[0])), (await s.get(DownloadItem, ids[1]))
        assert (done.status, done.track_id) == ("done", track_id)
        assert queued.status == "queued"


async def test_a_transfer_row_whose_track_has_its_file_is_done_not_downloaded(env, monkeypatch):
    """Spotify spells «Edita Piekha», the library «Эдита Пьеха»: the row is the library's track (`track_of`), which
    has its file — nothing is downloaded, the row is done."""
    from app.db import session_scope
    from app.imports import apply, row_tracks
    from app.models.accounts import User
    from app.models.downloads import DownloadItem
    from app.models.imports import Import, ImportCollection, ImportItem
    from app.models.library import Track

    track_id = await add_track("Эдита Пьеха", "Я шагаю по Москве", "nd-moscow-2")

    async def the_track(s, it, user_id):
        return await s.get(Track, track_id)

    monkeypatch.setattr(row_tracks, "track_of", the_track)
    monkeypatch.setattr(row_tracks, "catalog_of", lambda it: _none())
    async with session_scope() as s:
        user = (await s.execute(select(User).limit(1))).scalar_one()
        imp = Import(user_id=user.id, source="spotify", method="profile", status="running", mode="full")
        s.add(imp)
        await s.flush()
        coll = ImportCollection(import_id=imp.id, kind="playlist", title="Старики оценят", external_id="p1", selected=True)
        s.add(coll)
        await s.flush()
        it = ImportItem(import_id=imp.id, collection_id=coll.id, external_id="x", ref="sp:6TUb",
                        raw_json={"artist": "Edita Piekha", "title": "Я шагаю по Москве"}, match="exact", status="pending")
        s.add(it)
        await s.flush()
        assert await apply.queue_track(s, imp, it, "playlist") is False
        assert (it.status, it.track_id, it.download_item_id) == ("done", track_id, None)
        assert not (await s.execute(select(DownloadItem))).scalars().all()


async def _none():
    return None
