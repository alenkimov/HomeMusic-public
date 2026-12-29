from __future__ import annotations

import asyncio
import json
from datetime import date
from typing import TYPE_CHECKING

from alembic import command
from sqlalchemy import create_engine, select, text

from app import integrations
from app.catalog import (
    artist_page,
    discographies,
    discography_pages,
    profiles,
    registry,
    release_links,
    release_records,
)
from app.catalog.cache import cache_delete, cache_set
from app.catalog.models import ArtistPage, CatalogAlbum, CatalogArtist, CatalogTrack, Source
from app.db import get_database_url, migration_config, run_migrations, session_scope
from app.jobs import queue
from app.library import artists
from app.library.artists import NOBODY_KNOWN, Reader
from app.models.accounts import User
from app.models.base import utcnow
from app.models.catalog import ArtistCatalogRelease, CatalogReleaseRef
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.library import Album
from app.models.system import Job
from app.models.tidy import TidyProposal
from app.services import svc
from app.tidy import areas, autopilot, edition_recheck, edition_ties, editions, isrc_requests, scan, spotify_isrc
from tests.test_flow import env as env
from tests.test_flow import src_mp3 as src_mp3

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.artists import Artist
    from app.models.catalog import CatalogRelease

PROFILE = CatalogArtist(source="sp", id="artist", ref="sp:artist", name="Example")


async def _who(s: AsyncSession) -> Artist:
    who = await artists.who(s, PROFILE.name, PROFILE.ref)
    assert who is not None
    return who


async def _reg(s: AsyncSession, ref: str) -> CatalogRelease:
    row = await registry.by_address(s, ref)
    assert row is not None
    return row


def release(id_, name, songs, kind="album"):
    return CatalogAlbum(
        ref=f"sp:{id_}", id=id_, source="sp", title=name, artist=PROFILE.name, artist_ref=PROFILE.ref,
        record_type=kind, nb_tracks=len(songs), tracks=[
            CatalogTrack(ref=f"sp:{id_}-{i}", id=f"{id_}-{i}", source="sp", title=song, artist=PROFILE.name,
                         artist_ref=PROFILE.ref, duration_s=150 + i, track_no=i, album_ref=f"sp:{id_}", album_title=name)
            for i, song in enumerate(songs, 1)
        ],
    )


def test_migration_seeds_cached_and_registered_releases(db_url):
    profile_album = release("profile", "Profile release", ("One",))
    cache_album = release("cache", "Full discography release", ("Two", "Three"))
    engine = create_engine(get_database_url(db_url))
    try:
        with engine.begin() as conn:
            # Start from an empty schema instead of downgrading past one-way migrations (e.g. 30a000000054).
            conn.execute(text("DROP SCHEMA public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
            config = migration_config()
            config.attributes["connection"] = conn
            command.upgrade(config, "30a000000035")
            artist_id = conn.scalar(text("INSERT INTO artists (name, created_at) VALUES ('Example', now()) RETURNING id"))
            page = ArtistPage(artist=PROFILE, albums=[profile_album]).model_dump_json()
            conn.execute(text("INSERT INTO artist_refs (ref, artist_id, tied_at, page_json) "
                              "VALUES ('sp:artist', :id, now(), cast(:page as jsonb))"), {"id": artist_id, "page": page})
            saved_id = conn.scalar(text("INSERT INTO catalog_releases (album_json) "
                                        "VALUES (cast(:album as jsonb)) RETURNING id"), {"album": profile_album.model_dump_json()})
            conn.execute(text("INSERT INTO catalog_release_refs (ref, release_id) VALUES ('sp:profile', :id)"), {"id": saved_id})
            conn.execute(text("INSERT INTO catalog_cache (key, payload_json, fetched_at, ttl_s) "
                              "VALUES ('sp:discography:artist', cast(:cache as jsonb), now() - interval '1 day', 3600)"),
                         {"cache": json.dumps({"v": {"albums": [cache_album.model_dump(mode="json")]}})})
        run_migrations(db_url)
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT r.ref, r.release_id, jsonb_array_length(r.album_json->'tracks') "
                                     "FROM artist_catalog_releases a JOIN catalog_release_refs r ON r.ref=a.release_ref "
                                     "WHERE a.profile_ref='sp:artist' ORDER BY r.ref")).all()
            assert rows[0][0] == "sp:cache" and rows[0][2] == 2
            assert rows[1] == ("sp:profile", saved_id, 1)
    finally:
        engine.dispose()


async def test_discography_survives_cache_cleanup_and_provider_outage(env, monkeypatch):
    basic = release("album", "Album", ("One", "Two"))
    deluxe = release("deluxe", "Album Deluxe", ("One", "Two", "Bonus"))

    async def page(ref):
        return ArtistPage(artist=PROFILE, albums=[basic])

    replies = [[basic, deluxe]]

    async def spotify_discography(id_, *, wait=False):
        return replies[0], not wait, not wait

    monkeypatch.setattr(artist_page, "get_artist_page", page)
    monkeypatch.setattr(svc.spotify, "discography", spotify_discography)
    c = env["client"]
    path = "/api/catalog/artist/sp:artist/discography"
    first = await c.get(path)
    assert first.status_code == 200 and first.json()["refreshing"], first.text
    artists_id = first.json()["artist"]["hub_artist_id"]
    assert {a["title"] for a in first.json()["albums"]} == {"Album", "Album Deluxe"}
    waiting = await c.get("/api/tidy/waiting")
    assert waiting.status_code == 200, waiting.text
    assert any(item["kind"] == "artist" and item["id"] == artists_id for item in waiting.json())
    async with session_scope() as s:
        jobs = list(await s.scalars(select(Job).where(Job.kind == discographies.JOB)))
        assert len(jobs) == 1
        job = jobs[0]
        assert await s.scalar(select(Album.id)) is None

    replies[0] = [basic.model_copy(update={"tracks": None})]

    async def album_unavailable(ref, **kwargs):
        raise OSError("no album details")

    monkeypatch.setattr(release_records, "get_album", album_unavailable)
    await discography_pages.refresh(job)
    async with session_scope() as s:
        row = await s.get(CatalogReleaseRef, deluxe.ref)
        assert row is not None and row.album_json is not None
        assert [t["title"] for t in row.album_json["tracks"]] == ["One", "Two", "Bonus"]
        missing = await s.get(ArtistCatalogRelease, (PROFILE.ref, deluxe.ref))
        assert missing and not missing.listed

    await cache_set("sp:discography:artist", {"albums": []}, 0)
    await cache_delete("sp:discography:artist")
    monkeypatch.setattr(svc, "spotify", None)
    monkeypatch.setattr(artist_page, "get_artist_page", album_unavailable)
    saved = await c.get(f"/api/catalog/artist/{artists_id}/discography")
    assert saved.status_code == 200 and not saved.json()["refreshing"], saved.text
    assert saved.json()["observed_at"]
    assert {a["title"] for a in saved.json()["albums"] if a["catalog_unlisted"]} == {"Album Deluxe"}
    assert {a["title"]: [t["title"] for t in a["tracks"]] for a in saved.json()["albums"]} == {
        "Album": ["One", "Two"], "Album Deluxe": ["One", "Two", "Bonus"],
    }
    opened = await c.get(f"/api/catalog/artist/{artists_id}")
    assert opened.status_code == 200, opened.text
    assert {a["title"] for a in opened.json()["albums"]} == {"Album", "Album Deluxe"}


async def test_discography_changes_coalesce_and_only_recheck_related_releases(env):
    original = release("original", "Kiss Land", ("Wanderlust", "Pretty"))
    deluxe = release("deluxe", "Kiss Land Deluxe", ("Wanderlust", "Pretty", "Odd Look"))
    spare = release("spare", "Unrelated", ("One", "Two"))
    spare_deluxe = release("spare-deluxe", "Unrelated Deluxe", ("One", "Two", "Three"))

    async def save(*albums):
        async with session_scope() as s:
            await discographies.save(s, albums, {PROFILE.ref: {a.ref for a in albums}}, set())

    async def queued(s):
        return list(await s.scalars(select(Job).where(Job.kind == edition_recheck.JOB, Job.status == "queued")))

    async def claim():
        async with session_scope() as s:
            for pending in await queued(s):
                pending.run_after = utcnow()
        job = await queue._claim("test-discography")
        assert job is not None and job.kind == edition_recheck.JOB
        return job

    async with session_scope() as s:
        await artists.who(s, PROFILE.name, PROFILE.ref)
        # the Deluxe editions are sure: asked, not joined by themselves, so the questions stay to be looked at
        await autopilot.set_trust(s, autopilot.Trust(levels={areas.ALBUM_ATTACHMENTS: "ask"}))
    await save(original, deluxe, spare, spare_deluxe)
    first = await claim()
    await editions.check_refresh(first)
    await queue._finish(first.id, ok=True)

    async with session_scope() as s:
        proposals = {p.show_json["source_edition"]["title"]: p for p in await s.scalars(select(TidyProposal))}
        assert set(proposals) == {deluxe.title, spare_deluxe.title}
        unrelated = proposals[spare_deluxe.title]
        unrelated_id = unrelated.id
        unrelated.why = "unrelated proposal was not reconsidered"

    updated = original.model_copy(deep=True)
    updated.tracks[0].spotify_plays = 1_000_000
    await save(updated)
    async with session_scope() as s:
        assert not await queued(s)

    updated.title = "Catalog fix: Kiss Land"
    corrected = deluxe.model_copy(update={"year": 2013})
    await asyncio.gather(save(updated), save(corrected))
    async with session_scope() as s:
        [job] = await queued(s)
        changes = edition_recheck.ReleaseChanges.model_validate(job.payload_json["changes"])
        assert changes.refs == {original.ref, deluxe.ref}
        assert ("album", "kiss land") in changes.edition_keys

    check = await claim()
    await editions.check_refresh(check)
    # A change after the worker read its batch stays queued for a later run.
    await save(original)
    async with session_scope() as s:
        [next_job] = await queued(s)
        next_job.run_after = utcnow()
        [proposal] = list(await s.scalars(select(TidyProposal)))
        assert proposal.id == unrelated_id and proposal.why == "unrelated proposal was not reconsidered"
        assert await s.scalar(select(Album.id)) is None
    assert await queue._claim("second-discography-worker") is None
    await queue._finish(check.id, ok=True)
    followup = await claim()
    assert followup.id == next_job.id
    await editions.check_refresh(followup)
    async with session_scope() as s:
        assert {p.show_json["source_edition"]["title"] for p in await s.scalars(select(TidyProposal))} == {
            deluxe.title, spare_deluxe.title,
        }


async def test_tidy_offers_only_clear_editions_and_merges_using_saved_releases(env, monkeypatch):
    records = [
        release("album", "Album", ("One", "Two")),
        release("deluxe", "Album (Deluxe Edition)", ("One", "Two", "Bonus")),
        release("wrong", "Album - Deluxe", ("One", "Else", "Bonus")),
        release("single", "Song", ("Song",), "single"),
        release("fast", "Song Sped Up", ("Song",), "single"),
        release("slow", "Song (Slowed + Reverb)", ("Song (Slowed)",), "single"),
        release("unrelated", "Other Song", ("Other Song (Slowed)",), "single"),
    ]
    async with session_scope() as s:
        who = await _who(s)
        await discographies.save(s, records, {PROFILE.ref: {a.ref for a in records}}, set())
        assert await editions.offer_for_artist(s, who.id) == 3
        assert await editions.offer_for_artist(s, who.id) == 0
    c = env["client"]
    r = await c.get("/api/tidy/proposals", params={"tab": "albums"})
    assert r.status_code == 200, r.text
    proposed = {p["was"]: p for p in r.json()}
    assert set(proposed) == {"Album (Deluxe Edition)", "Song Sped Up", "Song (Slowed + Reverb)"}
    assert all(p["kind"] == "album_edition" for p in proposed.values())
    # a single of the song slowed down, its track named so, joins the song's single by itself; «Song Sped Up», whose
    # track is named «Song», may be the original itself
    assert {was for was, p in proposed.items() if p["sure"]} == {"Album (Deluxe Edition)", "Song (Slowed + Reverb)"}
    slow = proposed["Song (Slowed + Reverb)"]["id"]
    assert (await c.post(f"/api/tidy/proposals/{slow}/reject")).status_code == 200
    fast = proposed["Song Sped Up"]["id"]
    r = await c.post(f"/api/tidy/proposals/{fast}/accept")
    assert r.status_code == 200, r.text
    applied = await c.get("/api/tidy/journal", params={"applied": True})
    assert applied.status_code == 200, applied.text
    assert [row["id"] for row in applied.json()] == [fast]
    monkeypatch.setattr(svc, "spotify", None)
    p = await c.get("/api/catalog/album/sp:fast/editions")
    assert p.status_code == 200 and [a["title"] for a in p.json()] == ["Song", "Song Sped Up"], p.text
    r = await c.post(f"/api/tidy/proposals/{fast}/revert")
    assert r.status_code == 200 and r.json()["state"] == "reverted", r.text
    async with session_scope() as s:
        assert (await _reg(s, "sp:fast")).edition_of_id is None
        assert await editions.offer_for_artist(s, who.id) == 0


async def test_tidy_attaches_singles_and_remixes_to_original_album(env, monkeypatch):
    album = release("album", "Studio Album", ("One", "Two"))
    album.release_date = date(2020, 3, 20)
    album.tracks[0].isrc = "USABC1900001"
    album.tracks[0].explicit = True
    collection = release("collection", "Collected Songs", ("One", "Else"))
    collection.release_date = date(2021, 2, 5)
    single = release("single", "One", ("One",), "single")
    single.release_date = date(2019, 11, 29)
    single.tracks[0].isrc = album.tracks[0].isrc
    single.tracks[0].explicit = True
    collection.tracks[0] = single.tracks[0]
    bundle = release("bundle", "One (Remixes)", ("One", "One - Alice Radio Edit", "One - Alice Extended Mix"), "ep")
    bundle.tracks[0] = single.tracks[0]
    bundle.tracks[1].duration_s = 140
    bundle.tracks[2].duration_s = 370
    clean = release("clean", "One (Clean)", ("One",), "single")
    clean.tracks[0].explicit = False
    unrelated = release("unrelated", "One (Different Recording)", ("One",), "single")
    unrelated.tracks[0].isrc = "USABC1900002"
    records = [album, collection, single, bundle, clean, unrelated]
    async with session_scope() as s:
        who = await _who(s)
        await discographies.save(s, records, {PROFILE.ref: {a.ref for a in records}}, set())
        assert await editions.offer_for_artist(s, who.id) == 2
        root = (await _reg(s, album.ref)).id
    monkeypatch.setattr(svc, "spotify", None)
    client = env["client"]
    proposals = (await client.get("/api/tidy/proposals", params={"tab": "albums"})).json()
    assert {p["was"] for p in proposals} == {single.title, bundle.title}
    for proposal in proposals:
        assert proposal["show"]["attachment"] and proposal["show"]["target_edition"]["id"] == root
        answer = await client.post(f"/api/tidy/proposals/{proposal['id']}/accept")
        assert answer.status_code == 200, answer.text

    response = await client.get(f"/api/catalog/album/{root}")
    assert response.status_code == 200, response.text
    tracks = response.json()["tracks"]
    assert [(t["title"], t["track_no"], t["album_bonus"]) for t in tracks] == [
        ("One", 1, False), ("Two", 2, False), ("One - Alice Radio Edit", None, True),
        ("One - Alice Extended Mix", None, True),
    ]
    assert [t["versions"] for t in tracks] == [3, 0, 3, 3]
    related = await client.get("/api/library/versions", params={"ref": bundle.tracks[1].ref})
    assert related.status_code == 200, related.text
    assert [v["ref"] for v in related.json()["versions"]] == [album.tracks[0].ref, bundle.tracks[1].ref, bundle.tracks[2].ref]
    assert related.json()["versions"][0]["preferred"]

    all_editions = (await client.get(f"/api/catalog/album/{root}/editions")).json()
    saved = next(e for e in all_editions if e["title"] == single.title)
    assert saved["attached"] and saved["release_date"] == "2019-11-29" and saved["links"]
    item = next(p for p in proposals if p["was"] == bundle.title)
    reverted = await client.post(f"/api/tidy/proposals/{item['id']}/revert")
    assert reverted.status_code == 200, reverted.text
    response = await client.get(f"/api/catalog/album/{root}")
    assert [t["title"] for t in response.json()["tracks"]] == ["One", "Two"]
    assert response.json()["edition_count"] == 2
    related = await client.get("/api/library/versions", params={"ref": album.tracks[0].ref})
    assert len(related.json()["versions"]) == 1


async def test_tidy_automatically_attaches_confirmed_recordings_and_keeps_manual_review(env, monkeypatch):
    album = release("album", "Studio Album", ("One", "Two", "Three"))
    album.tracks[0].isrc = "USABC1900001"
    single = release("single", "One", ("One",), "single")
    single.tracks[0].isrc = album.tracks[0].isrc
    ep = release("ep", "One and Two", ("One", "Two"), "ep")
    ep.tracks = album.tracks[:2]
    metadata_only = release("weak", "Three", ("Three",), "single")
    remix = release("remix", "One But Slower", ("One (Slowed)",), "single")
    conflicting = release("disputed", "One (Single)", ("One",), "single")
    conflicting.tracks[0].isrc = album.tracks[0].isrc
    alternative = release("disputed-copy", conflicting.title, ("One",), "single")
    alternative.tracks[0].isrc = "USABC1900099"
    records = [album, single, ep, metadata_only, remix, conflicting]
    async with session_scope() as s:
        who = await _who(s)
        await discographies.save(s, records, {PROFILE.ref: {a.ref for a in records}}, set())
        disputed = await _reg(s, conflicting.ref)
        s.add(CatalogReleaseRef(ref=alternative.ref, release_id=disputed.id, album_json=alternative.model_dump(mode="json")))
        # A proposal from before automatic attachment was available can be upgraded without replacing its ID.
        await editions.offer_for_artist(s, who.id)
        original = (await _reg(s, album.ref)).id
        single_id = (await _reg(s, single.ref)).id
        proposal = await s.scalar(select(TidyProposal).where(TidyProposal.subject_id == single_id))
        assert proposal is not None
        proposal_id = proposal.id
        proposal.sure = False
        proposal.show_json = {k: v for k, v in proposal.show_json.items() if k != "confirmed_attachment"}

    result = await scan.run()
    assert result["done"] == 3  # the slowed single too: a version of the album's song, put with it
    client = env["client"]
    monkeypatch.setattr(svc, "spotify", None)
    applied = (await client.get("/api/tidy/journal", params={"applied": True})).json()
    assert {row["was"] for row in applied} == {single.title, ep.title, remix.title}
    assert all(row["auto"] for row in applied)
    assert proposal_id in {row["id"] for row in applied}
    album_page = (await client.get(f"/api/catalog/album/{original}")).json()
    # the album's tracks, and the version the slowed single brought, after them
    assert [track["ref"] for track in album_page["tracks"]] == [track.ref for track in album.tracks] + [remix.tracks[0].ref]
    editions_page = (await client.get(f"/api/catalog/album/{original}/editions")).json()
    assert {row["title"] for row in editions_page if row["attached"]} == {single.title, ep.title, remix.title}

    review = await client.post(f"/api/tidy/proposals/{proposal_id}/review")
    assert review.status_code == 200 and review.json()["state"] == "open", review.text
    # nothing of the albums done again; the slowed track the single brought is put with its song
    journal = (await client.get("/api/tidy/journal")).json()
    assert (await scan.run())["done"] == 1
    after = (await client.get("/api/tidy/journal")).json()
    assert after[0]["was"] == "One (Slowed)" and len(after) == len(journal) + 1
    open_items = (await client.get("/api/tidy/proposals", params={"tab": "albums"})).json()
    assert {row["was"] for row in open_items} == {single.title, conflicting.title}
    assert all(not row["sure"] for row in open_items)
    # matched by name and length alone, its Spotify recordings' codes would prove it: it waits for them, not for a
    # person — in «Ждём данных», with what it waits for
    waiting = (await client.get("/api/tidy/waiting")).json()
    [codes] = [row for row in waiting if row["kind"] == "spotify"]
    assert "Общего входа в Spotify нет" in codes["reason"]
    assert [row["title"] for row in waiting if row["kind"] == "release"] == [metadata_only.title]
    async with session_scope() as s:
        assert (await _reg(s, single.ref)).edition_of_id is None
        assert (await _reg(s, ep.ref)).edition_of_id == original


async def test_discography_auto_attachment_respects_trust_and_rechecks_the_current_recording(env):
    album = release("album", "Album", ("Song", "Two"))
    album.tracks[0].isrc = "USABC1900001"
    single = release("single", "Song", ("Song",), "single")
    single.tracks[0].isrc = album.tracks[0].isrc
    async with session_scope() as s:
        who = await _who(s)
        await discographies.save(s, [album, single], {PROFILE.ref: {album.ref, single.ref}}, set())
        pending = await s.scalar(select(Job).where(Job.kind == edition_recheck.JOB))
        assert pending is not None
        pending.status = "running"
        await autopilot.set_trust(s, autopilot.Trust(levels={areas.ALBUM_ATTACHMENTS: "ask"}))

    await editions.check_refresh(pending)
    await queue._finish(pending.id, ok=True)
    changed = single.model_copy(deep=True)
    changed.tracks[0].isrc = None  # 2 s off the album's now: nothing proves it
    changed.tracks[0].duration_s += 2
    async with session_scope() as s:
        p = await s.scalar(select(TidyProposal))
        assert p is not None and p.sure and p.state == "open"
        proposal_id = p.id
        await autopilot.set_trust(s, autopilot.Trust())
        await discographies.save(s, [changed], {PROFILE.ref: {changed.ref}}, set())
    assert await autopilot.apply(None, areas={areas.ALBUM_ATTACHMENTS}, artist_id=who.id) == 0
    async with session_scope() as s:
        p = await s.get_one(TidyProposal, proposal_id)
        assert p.state == "open" and not p.sure
        assert (await _reg(s, single.ref)).edition_of_id is None
        await discographies.save(s, [single], {PROFILE.ref: {single.ref}}, set())
        pending = await s.scalar(select(Job).where(Job.kind == edition_recheck.JOB, Job.status == "queued"))
        assert pending is not None
        pending.status = "running"

    await editions.check_refresh(pending)
    async with session_scope() as s:
        assert (await _reg(s, single.ref)).edition_of_id == (await _reg(s, album.ref)).id
        p = await s.get_one(TidyProposal, proposal_id)
        assert p.state == "accepted" and p.auto


async def test_album_isrc_recheck_uses_saved_import_codes_and_only_shared_spotify_sessions(env, monkeypatch):
    album = release("album", "Album", ("One", "Two", "Three", "Four"))
    singles = [release(f"single-{i}", track.title, (track.title,), "single") for i, track in enumerate(album.tracks, 1)]
    for i, (track, single) in enumerate(zip(album.tracks, singles, strict=True), 1):
        track.isrc = f"USABC190000{i}"
        ident = f"{i:022d}"
        single.tracks[0].id = ident
        single.tracks[0].ref = f"sp:{ident}"
    local, remote, conflict, unavailable = singles
    for track, single in zip(album.tracks, singles, strict=True):  # 2 s off the album's: only codes prove them
        single.tracks[0].duration_s = track.duration_s + 2
    async with session_scope() as s:
        user = await s.scalar(select(User).where(User.is_admin))
        assert user is not None
        connection = await integrations.save(s, provider="spotify", owner_id=user.id, subject="listener",
                                             secret="session-for-test", shared=False)
        imp = Import(user_id=user.id, source="spotify", method="account", status="done")
        s.add(imp)
        await s.flush()
        collection = ImportCollection(import_id=imp.id, kind="likes", external_id="likes", title="Likes")
        s.add(collection)
        await s.flush()
        catalog_track = local.tracks[0].model_copy(update={"isrc": album.tracks[0].isrc})
        s.add(ImportItem(import_id=imp.id, collection_id=collection.id, external_id=catalog_track.id,
                         raw_json={"catalog": catalog_track.model_dump(mode="json")}, status="done"))
        who = await _who(s)
        records = [album, *singles]
        await discographies.save(s, records, {PROFILE.ref: {a.ref for a in records}}, set())
        await editions.offer_for_artist(s, who.id)
        await isrc_requests.request(s)
        await isrc_requests.request(s)
        [job] = await s.scalars(select(Job).where(Job.kind == isrc_requests.JOB))
        assert job.status == "queued"
        job.status = "running"

    requests = []

    async def get_codes(secret, ids):
        assert secret == "session-for-test"
        requests.append(ids)
        return {remote.tracks[0].id: album.tracks[1].isrc, conflict.tracks[0].id: "USABC1999999"}

    monkeypatch.setattr(spotify_isrc.spotify_session, "recording_isrcs", get_codes)
    await spotify_isrc.check(job)
    assert not requests
    await queue._finish(job.id, ok=True)
    async with session_scope() as s:
        assert (await _reg(s, local.ref)).edition_of_id is not None
        assert (await _reg(s, remote.ref)).edition_of_id is None
    response = await env["client"].patch(f"/api/integrations/{connection.id}", json={"shared": True})
    assert response.status_code == 200, response.text
    async with session_scope() as s:
        [job] = await s.scalars(select(Job).where(Job.kind == isrc_requests.JOB, Job.status == "queued"))
        job.status = "running"

    await spotify_isrc.check(job)
    await spotify_isrc.check(job)
    assert len(requests) == 1 and set(requests[0]) == {item.tracks[0].id for item in (remote, conflict, unavailable)}
    async with session_scope() as s:
        root = await _reg(s, album.ref)
        assert (await _reg(s, remote.ref)).edition_of_id == root.id
        assert (await _reg(s, conflict.ref)).edition_of_id is None
        assert {p.show_json["source_edition"]["title"] for p in await s.scalars(select(TidyProposal).where(
            TidyProposal.kind == "album_edition", TidyProposal.state == "open",
        ))} == {unavailable.title}
        remote_ref = await s.get(CatalogReleaseRef, remote.ref)
        assert remote_ref is not None and remote_ref.album_json is not None
        assert remote_ref.album_json["tracks"][0]["isrc"] is None


async def test_kiss_land_track_alignment_keeps_the_unmarked_bonus_recording(env, monkeypatch):
    songs = ["Track " + str(i) for i in range(1, 11)]
    songs[6] = "Wanderlust"
    original = release("kiss", "Kiss Land", songs)
    deluxe = release("kiss-deluxe", "Kiss Land (Deluxe)", [*songs, "Wanderlust", "Odd Look"])
    deluxe.cover_url = "https://i.scdn.co/image/kiss"
    original.tracks[6].duration_s = deluxe.tracks[6].duration_s = 307
    deluxe.tracks[10].duration_s = 306
    async with session_scope() as s:
        who = await _who(s)
        await discographies.save(s, [original, deluxe], {PROFILE.ref: {original.ref, deluxe.ref}}, set())
        assert await editions.offer_for_artist(s, who.id) == 1
        root = (await _reg(s, original.ref)).id
        other = (await _reg(s, deluxe.ref)).id
    monkeypatch.setattr(svc, "spotify", None)
    c = env["client"]
    response = await c.get(f"/api/catalog/album/{other}/editions", params={"compare_with": root})
    assert response.status_code == 200, response.text
    assert [t["title"] for t in response.json()[0]["tracks"] if t["additional"]] == ["Wanderlust", "Odd Look"]
    merged = await c.post(f"/api/catalog/album/{root}/editions", json={"source_ref": str(other)})
    assert merged.status_code == 200, merged.text
    response = await c.get(f"/api/catalog/album/{root}")
    assert response.status_code == 200, response.text
    assert response.json()["edition_count"] == 2
    tracks = response.json()["tracks"]
    assert len(tracks) == 12
    assert [t["ref"] for t in tracks if t["title"] == "Wanderlust"] == [original.tracks[6].ref, deluxe.tracks[10].ref]

    evidence_page = await c.get("/api/tidy/album-evidence", params={"q": "kiss land"})
    assert evidence_page.status_code == 200, evidence_page.text
    linked, = evidence_page.json()
    assert linked["id"] == root and linked["track_count"] == 12
    assert [e["title"] for e in linked["editions"]] == [original.title, deluxe.title]
    assert all(e["sources"] == ["spotify"] for e in linked["editions"])

    late_copy = deluxe.model_copy(update={"id": "kiss-copy", "ref": "sp:kiss-copy"})
    async with session_scope() as s:
        await discographies.save(s, [late_copy], {PROFILE.ref: {late_copy.ref}}, set())
        changed = edition_recheck.ReleaseChanges()
        changed.include(late_copy)
        assert await editions.offer_for_artist(s, who.id, changes=changed) == 0
        assert (await _reg(s, late_copy.ref)).id == other
        assert (await _reg(s, late_copy.ref)).edition_of_id == root


async def test_album_questions_reconcile_provider_copies_and_count_one_question_per_original(env):
    main = release("main", "Album", ("One", "Two"))
    copy = release("main-copy", "Album", ("One", "Two"))
    short = release("short", "Album (Deluxe)", ("One", "Two", "Bonus"))
    short_copy = release("short-copy", "Album (Deluxe)", ("One", "Two", "Bonus"))
    long = release("long", "Album (Deluxe)", ("One", "Two", *(f"Bonus {i}" for i in range(1, 9))))
    long_copy = release("long-copy", long.title, [t.title for t in long.tracks])
    records = [main, copy, short, short_copy, long, long_copy]
    for record in records:
        record.release_date = date(2026, 9, 21)
        record.cover_url = "https://i.scdn.co/image/front"
    copy.release_date = date(2026, 9, 22)
    long_copy.cover_url = None
    async with session_scope() as s:
        who = await _who(s)
        await discographies.save(s, records, {PROFILE.ref: {album.ref for album in records}}, set())
        old_main = (await _reg(s, copy.ref)).id
        assert await editions.offer_for_artist(s, who.id) == 2
        primary = (await _reg(s, main.ref)).id
        assert (await _reg(s, copy.ref)).id == primary
        assert (await _reg(s, str(old_main))).id == primary
        assert (await _reg(s, short_copy.ref)).id == (await _reg(s, short.ref)).id
        assert (await _reg(s, long_copy.ref)).id == (await _reg(s, long.ref)).id
    c = env["client"]
    overview = await c.get("/api/tidy")
    assert next(row for row in overview.json()["sections"] if row["id"] == "albums")["count"] == 1
    proposals = (await c.get("/api/tidy/proposals", params={"tab": "albums"})).json()
    assert {row["show"]["target_edition"]["id"] for row in proposals} == {primary}
    assert {row["show"]["source_edition"]["tracks"] for row in proposals} == {3, 10}
    assert all(len(row["show"]["target_edition"]["links"]) == 2 for row in proposals)
    one_card = await c.get("/api/tidy/proposals", params={"tab": "albums", "limit": 1})
    assert one_card.json() == proposals
    next_page = await c.get("/api/tidy/proposals", params={"tab": "albums", "limit": 1, "offset": 1})
    assert next_page.json() == []


async def test_attachment_is_proved_by_any_catalog_copy_and_asks_a_person_when_spotify_has_no_code(env):
    """A single met on Yandex knows no codes of its recordings: its Deezer copy, which does, proves it. One whose
    Spotify recordings wait for codes is asked of a person once Spotify said it has none."""
    album = release("album", "Album", ("Song", "Other", "Third"))
    for i, track in enumerate(album.tracks, 1):
        track.isrc = f"USABC190000{i}"
    single = release("single", "Song", ("Song",), "single")
    for track in single.tracks:  # Yandex's: no code
        track.source, track.ref = "ym", f"ym:{track.id}"
    copy = release("single-dz", "Song", ("Song",), "single")
    copy.ref, copy.source = "dz:single", "dz"
    copy.tracks[0].source, copy.tracks[0].ref, copy.tracks[0].isrc = "dz", "dz:single-1", album.tracks[0].isrc
    waits = release("other", "Other", ("Other",), "single")  # Spotify's, matched by name; 2 s off: codes prove it
    waits.tracks[0].duration_s = album.tracks[1].duration_s + 2
    async with session_scope() as s:
        who = await _who(s)
        records = [album, single, waits]
        await discographies.save(s, records, {PROFILE.ref: {a.ref for a in records}}, set())
        row = await _reg(s, single.ref)
        s.add(CatalogReleaseRef(ref=copy.ref, release_id=row.id, album_json=copy.model_dump(mode="json")))
        await s.flush()
        await editions.offer_for_artist(s, who.id)
        proposals = {p.show_json["source_edition"]["title"]: p for p in await s.scalars(select(TidyProposal))}
        assert proposals["Song"].sure and not proposals["Song"].show_json["spotify_isrc_refs"]
        assert not proposals["Other"].sure and proposals["Other"].show_json["spotify_isrc_refs"] == [waits.tracks[0].ref]
        other_id = proposals["Other"].id

    client = env["client"]
    asked = (await client.get("/api/tidy/proposals", params={"tab": "albums"})).json()
    assert other_id not in {p["id"] for p in asked}
    await cache_set(release_links.no_code_key(waits.tracks[0].ref), True, 3600)
    async with session_scope() as s:
        await editions.recheck_attachments(s, who.id, {(await _reg(s, waits.ref)).id})
        p = await s.get_one(TidyProposal, other_id)
        assert p.state == "open" and not p.sure and not p.show_json["spotify_isrc_refs"]
    asked = (await client.get("/api/tidy/proposals", params={"tab": "albums"})).json()
    assert other_id in {p["id"] for p in asked}


async def test_a_deluxe_whose_every_track_has_one_pair_joins_its_album_by_itself_with_its_bonus_tracks(env, monkeypatch):
    album = release("plain", "Album", ("One", "Two", "Three"))
    deluxe = release("plain-deluxe", "Album (Deluxe)", ("One", "Two", "Three", "Bonus", "Two Remix"))
    other = release("other", "Other", ("One", "Two"))
    twice = release("other-deluxe", "Other (Deluxe)", ("One", "Two", "Two"))  # «Two» could be either
    records = [album, deluxe, other, twice]
    async with session_scope() as s:
        await artists.who(s, PROFILE.name, PROFILE.ref)
        await discographies.save(s, records, {PROFILE.ref: {a.ref for a in records}}, set())
    assert (await scan.run())["done"] >= 1
    monkeypatch.setattr(svc, "spotify", None)
    async with session_scope() as s:
        root = (await _reg(s, album.ref)).id
        assert (await _reg(s, deluxe.ref)).edition_of_id == root
        assert (await _reg(s, twice.ref)).edition_of_id is None
        [asked] = await s.scalars(select(TidyProposal).where(TidyProposal.state == "open"))
        assert asked.show_json["source_edition"]["title"] == twice.title and not asked.sure
        [done] = await s.scalars(select(TidyProposal).where(TidyProposal.state == "accepted"))
        assert done.auto and done.show_json["confirmed_edition"]
    page = (await env["client"].get(f"/api/catalog/album/{root}")).json()
    assert [t["title"] for t in page["tracks"]] == ["One", "Two", "Three", "Bonus", "Two Remix"]


def test_a_single_is_the_album_s_recording_by_its_code_or_its_name_and_length_to_a_second():
    album = release("album", "Album", ("Song", "Other"))
    same = release("single", "Song", ("Song",), "single")
    longer = release("longer", "Song", ("Song",), "single")
    longer.tracks[0].duration_s += 2  # a single's own edit
    assert release_links._missing_spotify_refs([release_links.matches(album, same)]) == set()
    # its Spotify recordings' codes would tell it
    assert release_links._missing_spotify_refs([release_links.matches(album, longer)]) == {longer.tracks[0].ref, album.tracks[0].ref}
    # a version named as such is another recording, not the album's one
    quintet = release("quintet", "Song", ("Song (String Quintet Version)",), "single")
    [pair] = release_links.matches(album, quintet)
    assert pair.label is not None and pair.label.casefold() == "string quintet version"
    assert release_links._name_version(release("x", "x", ("Song (Album Version)",), "single").tracks[0])[1] is None


def test_versions_of_one_song_each_go_with_it_with_no_proof_wanted():
    album = release("album", "Album", ("Song", "Other"))
    remixes = release("remixes", "Song (Dance Remixes)", ("Song (MK Remix)", "Song (Salva Remix)", "Song"), "ep")
    remixes.tracks[2].duration_s = album.tracks[0].duration_s  # the album's recording itself
    groups = [release_links.matches(album, remixes)]
    assert [p.label for p in groups[0]] == ["mk remix", "salva remix", None]
    assert release_links._missing_spotify_refs(groups) == set()


async def test_an_album_s_other_catalog_tells_the_codes_its_spotify_copy_lacks(env):
    album = release("album", "Album", ("Song", "Other", "Third"))
    deezer = release("album-dz", "Album", ("Song", "Other", "Third"))
    deezer.ref, deezer.source = "dz:album", "dz"
    for i, track in enumerate(deezer.tracks, 1):
        track.source, track.ref, track.isrc = "dz", f"dz:album-{i}", f"USABC190000{i}"
    single = release("single-dz", "Other", ("Other",), "single")
    single.ref, single.source = "dz:single", "dz"
    single.tracks[0].source, single.tracks[0].ref, single.tracks[0].isrc = "dz", "dz:single-1", deezer.tracks[1].isrc
    single.tracks[0].duration_s += 2  # not by its length: by its code
    async with session_scope() as s:
        who = await _who(s)
        await discographies.save(s, [album, single], {PROFILE.ref: {album.ref, single.ref}}, set())
        row = await _reg(s, album.ref)
        s.add(CatalogReleaseRef(ref=deezer.ref, release_id=row.id, album_json=deezer.model_dump(mode="json")))
        await s.flush()
        await editions.offer_for_artist(s, who.id)
        [p] = await s.scalars(select(TidyProposal))
        assert p.sure and p.show_json["confirmed_attachment"]


def test_a_slowed_single_is_not_doubted_for_its_original_beside_it():
    original = release("song", "Song", ("Song",), "single")
    slowed = release("slowed", "Song (Slowed)", ("Song (Slowed)",), "single")
    assert edition_ties._warning(slowed, [original, slowed], original) is None
    assert edition_ties.speed_confirmed(original, slowed)


async def test_a_copy_whose_catalog_gave_no_tracklist_neither_proves_nor_gainsays(env):
    album = release("album", "Album", ("Song", "Other"))
    single = release("single", "Song", ("Song",), "single")
    trackless = single.model_copy(update={"ref": "dz:single", "source": "dz", "id": "single", "tracks": None, "nb_tracks": None})
    async with session_scope() as s:
        who = await _who(s)
        await discographies.save(s, [album, single], {PROFILE.ref: {album.ref, single.ref}}, set())
        row = await _reg(s, single.ref)
        s.add(CatalogReleaseRef(ref=trackless.ref, release_id=row.id, album_json=trackless.model_dump(mode="json")))
        await s.flush()
        await editions.offer_for_artist(s, who.id)
        [p] = await s.scalars(select(TidyProposal))
        assert p.sure


def test_a_deluxe_track_s_pair_is_the_one_more_alike_than_its_bonus_versions():
    album = release("album", "Album", ("I Eat Boys", "Two"))
    deluxe = release("deluxe", "Album (Deluxe)", ("I Eat Boys", "Two", "I Eat Boys (feat. dodie)"))
    deluxe.tracks[2].duration_s = album.tracks[0].duration_s  # alike it by name and length too
    assert edition_ties.deluxe_confirmed(album, deluxe)  # the bonus one is named otherwise
    twice = release("twice", "Album (Deluxe)", ("I Eat Boys", "Two", "I Eat Boys"))
    twice.tracks[2].duration_s = album.tracks[0].duration_s
    assert not edition_ties.deluxe_confirmed(album, twice)  # a song twice under one name: a person's to look at
    album.tracks[0].isrc = twice.tracks[0].isrc = "USABC1900001"
    assert edition_ties.deluxe_confirmed(album, twice)  # its code tells the album's recording from the other


def test_a_joint_single_a_catalog_lists_under_the_other_artist_is_still_ours():
    """Deezer lists «New Day» of WE and Daniel Shake under Daniel Shake, its track credited to WE alone; Spotify
    credits the album's track to both, and a Russian name may be written in Latin letters in another catalog."""
    album = release("album", "Album", ("New Day", "Other"))
    album.tracks[0].artists = [PROFILE.name, "Daniel Shake"]
    single = release("single", "New Day", ("New Day",), "single")
    single.artist, single.artists = "Daniel Shake", [PROFILE.name, "Daniel Shake"]
    single.tracks[0].artists = [PROFILE.name]
    [pair] = release_links.matches(album, single)
    assert release_links._proved(pair)
    stranger = single.model_copy(update={"artists": ["Daniel Shake"]})
    stranger.tracks = [single.tracks[0].model_copy(update={"artist": "Daniel Shake", "artists": ["Daniel Shake"]})]
    assert release_links.matches(album, stranger) == []  # not credited to the album's artist at all
    sveta = release("ru", "Альбом", ("Ты не мой",))
    sveta.artist = "Света"
    latin = release("lat", "Ty ne moy", ("Ты не мой",), "single")
    latin.artist = "Sveta"
    assert release_links._credited(sveta, latin, NOBODY_KNOWN)  # unknown here: their names, read in Latin letters


def test_one_artist_here_is_one_whatever_the_catalogs_call_them():
    """«АукцЫон» of Yandex and «Auktyon» of Spotify read apart in any letters — but the Hub knows both are its
    «Аукцыон»: the single of the one is the album's recording of the other."""
    album = release("album", "Мечты", ("Догоняя волны", "Тиша"))
    single = release("single", "Тиша", ("Тиша",), "single")
    album.artist = "АукцЫон"
    for track in album.tracks:
        track.artist, track.artists = "АукцЫон", ["АукцЫон"]
    single.artist = single.tracks[0].artist = "Auktyon"
    single.tracks[0].artists = ["Auktyon"]
    single.tracks[0].duration_s = album.tracks[1].duration_s
    assert release_links.matches(album, single) == []  # names alone: two artists
    people = Reader({}, {"аукцыон": (9, "Аукцыон", set()), "auktyon": (9, "Аукцыон", set())})
    [pair] = release_links.matches(album, single, people)
    assert pair.album_track.title == "Тиша" and release_links._proved(pair)


def _copy(source: Source, id_: str, name: str, songs: list[str], *, main: str = "", guest: bool = False) -> CatalogAlbum:
    """A copy of a release in a catalog, of the artist's profile there (`<source>:artist`)."""
    ref, profile = f"{source}:{id_}", f"{source}:artist"
    artist, artist_ref = (main, f"{source}:other") if main else (PROFILE.name, profile)
    return CatalogAlbum(
        ref=ref, id=id_, source=source, title=name, artist=artist, artist_ref=artist_ref,
        artists=[artist, PROFILE.name] if main else [PROFILE.name], artist_refs=[artist_ref, profile] if main else [profile],
        record_type="album", release_date=date(2019, 11, 6), nb_tracks=len(songs), tracks=[
            CatalogTrack(ref=f"{ref}-{i}", id=f"{id_}-{i}", source=source, title=song, artist=PROFILE.name,
                         artist_ref=profile, duration_s=200 + i + (1 if guest and i % 2 else 0), track_no=i,
                         album_ref=ref, album_title=name)
            for i, song in enumerate(songs, 1)])


async def test_copies_of_one_release_join_by_one_proved_pair_whatever_language_or_credit(env):
    """Mitchie M's «VIRTUAL POP STAR»: Spotify names its tracks in Japanese, Deezer and Yandex in Latin letters; no
    cover is at hand at night. Spotify's and Deezer's are one already; Yandex's is proved one with Deezer's and
    ruled out by none — it joins them. «Wah Wah World» Yandex files under the guest (Giga) with «(feat. …)» in its
    name: still the artist's release, the one Deezer has."""
    latin = ["Ooedo Julia Night", "Suki! Yuki! Honki Magic", "Burenai Ai de"]
    spotify = _copy("sp", "vps", "バーチャル・ポップスター", ["大江戸ジュリアナイト", "好き!雪!本気マジック", "ぶれないアイで"])
    deezer = _copy("dz", "vps", "VIRTUAL POP STAR", latin)
    yandex = _copy("ym", "vps", "VIRTUAL POP STAR", latin, guest=True)
    wah = _copy("dz", "wah", "Wah Wah World", ["Wah Wah World", "Wah Wah World (Instrumental)", "Wah Wah World (TV)"])
    assert wah.tracks is not None
    wah_ym = _copy("ym", "wah", "Wah Wah World (feat. Hatsune Miku & Kagamine Rin)",
                   [t.title for t in wah.tracks], main="Giga")
    async with session_scope() as s:
        who = await _who(s)
        for ref in ("dz:artist", "ym:artist"):
            await profiles.tie_profile(s, who.id, ref)
        await discographies.save(s, [spotify, deezer], {"sp:artist": {spotify.ref}, "dz:artist": {deezer.ref}}, set())
        await release_matches_save(s, [(spotify, deezer)])
        await discographies.save(s, [yandex, wah, wah_ym], {"ym:artist": {yandex.ref, wah_ym.ref}, "dz:artist": {wah.ref}}, set())
        await editions.offer_for_artist(s, who.id)
        one = (await _reg(s, deezer.ref)).id
        assert (await _reg(s, spotify.ref)).id == one
        assert (await _reg(s, yandex.ref)).id == one
        assert (await _reg(s, wah_ym.ref)).id == (await _reg(s, wah.ref)).id


async def release_matches_save(s, pairs):
    from app.catalog import release_matches

    await release_matches.save_pairs(s, pairs)
