"""Permanent typed favorite state and reconciliation, with explicit clocks and no network."""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.favorites import command, fold, record, snapshot
from app.favorites_navidrome import reconcile
from app.models.accounts import User
from app.models.imports import Import
from app.models.plays import FavoriteSubject, NavidromeSync, PlayEvent
from app.play_events import FavoriteTarget, PlayEventIn
from tests.support import filed_track

NOW = datetime(2026, 10, 26, 12)


def event(eid, kind, at=NOW, *, received=None, typ="track", ref="dz:1", nd=None, reverts=None, user=1):
    fields = {"track": "nd_song_id", "album": "nd_album_id", "artist": "nd_artist_id"}
    return PlayEvent(id=int(eid) if str(eid).isdigit() else 0, user_id=user, event_id=str(eid), kind=kind,
                     target_type=typ, ref=ref, **{fields[typ]: nd}, ts=at, received_at=received or at,
                     client="app/1", reverts_event_id=reverts, mirror_pending=False)


@pytest.mark.parametrize("typ", ["track", "album", "artist"])
def test_continuous_like_is_one_contribution_and_unlike_is_neutral(typ):
    rows = [event(1, "like", NOW - timedelta(days=900), typ=typ),
            event(2, "like", NOW - timedelta(days=1), typ=typ)]
    st = next(iter(fold(rows).values()))
    assert st.liked and st.since == rows[0].ts and st.event.event_id == "1"
    rows.append(event(3, "unlike", typ=typ))
    st = next(iter(fold(rows).values()))
    assert not st.liked and st.since is None
    rows.append(event(4, "like", NOW + timedelta(seconds=1), typ=typ))
    assert next(iter(fold(rows).values())).since == rows[-1].ts


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0)])
def test_compensation_arriving_before_decision_cancels_legacy_duplicate(order):
    rows = [event("promise", "like"), event("legacy", "like", NOW + timedelta(seconds=1)),
            event("rollback", "unlike", NOW + timedelta(seconds=2), reverts="promise")]
    st = next(iter(fold([rows[i] for i in order]).values()))
    assert not st.liked


def test_stale_rollback_cannot_undo_new_independent_like_or_other_target():
    rows = [event(1, "like"), event(2, "unlike", NOW + timedelta(seconds=1)),
            event(3, "like", NOW + timedelta(seconds=2)),
            event(4, "unlike", NOW + timedelta(seconds=3), reverts="1"),
            event(5, "unlike", NOW + timedelta(seconds=4), ref="dz:2", reverts="3")]
    states = fold(rows)
    assert states[("track", "ref:dz:1")].liked
    assert states[("track", "ref:dz:1")].since == rows[2].ts


def test_successful_retry_after_compensation_is_a_new_series():
    rows = [event(1, "like"), event(2, "like", NOW + timedelta(seconds=1)),
            event(3, "unlike", NOW + timedelta(seconds=2), reverts="1"),
            event(4, "like", NOW + timedelta(seconds=3))]
    state = next(iter(fold(rows).values()))
    assert state.liked and state.since == rows[-1].ts


def test_aliases_merge_replaced_songs_and_keep_types_separate():
    subject = FavoriteSubject(target_type="track", canonical_key="ref:dz:1", ref="dz:1", nd_id="new",
                              aliases=["ref:dz:1", "nd:old", "nd:new"], data={})
    states = fold([event(1, "like", ref=None, nd="old"), event(2, "unlike", ref=None, nd="new"),
                   event(3, "like", typ="album", ref="dz:1")], [subject])
    assert len(states) == 2
    assert not states[("track", "nd:new")].liked
    assert states[("album", "ref:dz:1")].liked


def test_future_events_do_not_change_current_state():
    rows = [event(1, "like"), event(2, "unlike", NOW + timedelta(seconds=1))]
    assert next(iter(fold(rows, now=NOW).values())).liked


def test_event_intake_uses_three_calendar_years_including_leap_day():
    from app.play_events import event_time
    now = datetime(2024, 2, 29, 12)
    assert event_time(datetime(2021, 2, 28, 12), now) == datetime(2021, 2, 28, 12)
    assert event_time(datetime(2021, 2, 28, 11), now) == now


@pytest.mark.parametrize("payload", [
    {"target_type": "album", "nd_song_id": "s"},
    {"target_type": "artist", "nd_album_id": "a", "ref": "dz:1"},
    {"target_type": "album", "nd_album_id": "a", "kind": "start"},
    {"target_type": "album", "nd_album_id": "a", "kind": "dislike"},
    {"ref": "dz:1", "reverts_event_id": "self"},
    {"ref": "dz:1", "target_data": {"name": "x" * 8193}},
])
def test_invalid_typed_target_is_rejected(payload):
    with pytest.raises(ValueError):
        PlayEventIn.model_validate(dict(event_id="self", ts=NOW, kind="like", client="pwa") | payload)


@pytest.fixture
async def ledger(db_url):
    from app.db import dispose, init_engine, session_scope
    init_engine(db_url)
    async with session_scope() as s:
        user = User(nd_username="qa", nd_password_enc="unused")
        other = User(nd_username="other", nd_password_enc="unused")
        s.add_all([user, other])
        await s.flush()
    yield user, other
    await dispose()


async def test_reconcile_bootstrap_import_provenance_restart_empty_and_grace(ledger):
    from app.db import session_scope
    user, other = ledger
    body = {"song": [{"id": "own", "starred": "2020-01-01T00:00:00Z"}, {"id": "imported"}],
            "album": [{"id": "ia"}], "artist": [{"id": "ir"}]}
    async with session_scope() as s:
        s.add(Import(user_id=user.id, source="yandex", method="token", options_json={
            "liked": ["imported"], "liked_album_ids": ["ia"], "liked_artist_ids": ["ir"]}))
        await s.flush()
        assert await reconcile(s, user, body, now=NOW) == 1
        assert await reconcile(s, user, body, now=NOW) == 0
        states = await snapshot(s, user.id)
        assert len(states) == 1
        st = next(iter(states.values()))
        assert st.liked and st.since == datetime(2020, 1, 1)
        assert await snapshot(s, other.id) == {}
        # received_at, not the 2020 timestamp, protects freshly delivered old history.
        nd = AsyncMock()
        nd.get_song.return_value = {"id": "own"}
        assert await reconcile(s, user, {}, now=st.received_at + timedelta(hours=23), nd=nd) == 0
        nd.get_song.assert_not_awaited()
        assert await reconcile(s, user, {}, now=st.received_at + timedelta(hours=25), nd=nd) == 1
        assert not next(iter((await snapshot(s, user.id, st.received_at + timedelta(hours=25))).values())).liked
        assert (await s.get(NavidromeSync, user.id)).favorites_bootstrapped_at == NOW


async def test_a_follow_by_any_record_of_an_artist_is_the_artists(ledger):
    """An artist's records and the addresses of those merged into them are one artist: a follow by a Navidrome id is
    tied to their record by a kept pair, and from it to the rest — and an artist nobody follows is not read."""
    from sqlalchemy import update

    from app.db import session_scope
    from app.models.artists import Artist, ArtistRef
    user, _ = ledger
    async with session_scope() as s:
        kept, merged, stranger = Artist(name="Аукцыон"), Artist(name="Auktyon"), Artist(name="Чужой")
        s.add_all([kept, merged, stranger])
        await s.flush()
        await s.execute(update(Artist).where(Artist.id == merged.id).values(merged_into_id=kept.id))
        s.add_all([ArtistRef(ref="dz:11", artist_id=kept.id), ArtistRef(ref="sp:22", artist_id=kept.id),
                   ArtistRef(ref="dz:99", artist_id=stranger.id), ArtistRef(ref="sp:98", artist_id=stranger.id),
                   FavoriteSubject(target_type="artist", canonical_key="ref:dz:11", ref="dz:11", nd_id="nd-a",
                                   aliases=["nd:nd-a", "ref:dz:11"])])
        s.add_all([event(901, "like", NOW - timedelta(days=2), typ="artist", ref=None, nd="nd-a", user=user.id),
                   event(902, "unlike", NOW - timedelta(days=1), typ="artist", ref="sp:22", user=user.id)])
        await s.flush()
        states = await snapshot(s, user.id, NOW, only="artist")
        assert len(states) == 1  # the two events are of one artist: the unlike by another record ends the follow
        st = next(iter(states.values()))
        assert not st.liked
        assert set(st.aliases) == {"nd:nd-a", "ref:dz:11", "ref:sp:22", f"ref:artist:{kept.id}",
                                   f"ref:artist:{merged.id}"}


async def test_linking_a_mirrored_star_keeps_the_imported_like_date(ledger):
    from app import playlists
    from app.db import session_scope
    from app.favorites_liked import project_liked
    from app.library.files import main_of
    from app.models.imports import ImportCollection, ImportItem
    from app.models.playlists import PlaylistItem

    user, _ = ledger
    imported_at, mirrored_at, liked_again_at = (NOW - timedelta(days=n) for n in (900, 10, 1))
    async with session_scope() as s:
        track = filed_track(artist="Artist", title="Song", fingerprint="artist|song", ref="sp:1", path="song.opus")
        imp = Import(user_id=user.id, source="spotify", method="session", status="done")
        s.add_all([track, imp])
        await s.flush()
        collection = ImportCollection(import_id=imp.id, external_id="likes", title="Liked", kind="likes", selected=True)
        s.add(collection)
        await s.flush()
        s.add(ImportItem(import_id=imp.id, collection_id=collection.id, external_id="1", position=0,
                         raw_json={"liked_at": imported_at.isoformat()}, track_id=track.id, ref=track.ref, status="done"))
        stars = [{"id": "mirrored", "starred": mirrored_at.isoformat()}]
        await reconcile(s, user, {"song": stars}, now=NOW)
        await project_liked(s, user.id, stars)
        playlist = await playlists.liked(s, user.id)

        async def added_at():
            return (await s.execute(select(PlaylistItem.added_at)
                                    .where(PlaylistItem.playlist_id == playlist.id))).scalar_one()

        assert await added_at() == imported_at
        (await main_of(s, track.id)).nd_song_id = "mirrored"
        await s.flush()
        await project_liked(s, user.id, stars)
        assert await added_at() == imported_at
        target = FavoriteTarget(track_id=track.id)
        await record(s, user.id, target, False, ts=liked_again_at - timedelta(days=1))
        await record(s, user.id, target, True, ts=liked_again_at)
        await project_liked(s, user.id, stars)
        assert await added_at() == liked_again_at


async def test_liked_rebuilds_when_navidrome_changes_a_link_without_changing_file_count(ledger):
    from app import playlists
    from app.db import session_scope
    from app.favorites_liked import project_liked
    from app.library.files import main_of
    from app.models.playlists import PlaylistItem

    user, _ = ledger
    async with session_scope() as s:
        track = filed_track(artist="Artist", title="Song", fingerprint="artist|song",
                            path="song.opus", nd_song_id="retired-id")
        s.add(track)
        await s.flush()
        stars = [{"id": "current-id", "starred": NOW.isoformat()}]
        assert not await project_liked(s, user.id, stars)
        playlist = await playlists.liked(s, user.id)
        await s.commit()

        (await main_of(s, track.id)).nd_song_id = "current-id"
        await s.commit()

        assert await project_liked(s, user.id, stars)
        member = (await s.scalars(select(PlaylistItem).where(PlaylistItem.playlist_id == playlist.id))).one()
        assert (member.track_id, member.added_at) == (track.id, NOW)
        assert not await project_liked(s, user.id, stars)


async def test_reconcile_keeps_a_star_named_by_the_current_file(ledger):
    from app.db import session_scope

    user, _ = ledger
    async with session_scope() as s:
        track = filed_track(artist="Artist", title="Song", fingerprint="artist|song",
                            path="song.opus", nd_song_id="z-current")
        s.add(track)
        await s.flush()
        await record(s, user.id, FavoriteTarget(track_id=track.id, nd_song_id="a-old"),
                     False, ts=NOW - timedelta(days=1))
        ev = await record(s, user.id, FavoriteTarget(track_id=track.id, nd_song_id="z-current"), True, ts=NOW)
        later = ev.received_at + timedelta(days=2)
        nd = AsyncMock()
        nd.get_song.return_value = {"id": "z-current"}
        assert await reconcile(s, user, {"song": [{"id": "z-current"}]}, now=later, nd=nd) == 0
        nd.get_song.assert_not_awaited()
        assert next(iter((await snapshot(s, user.id, later)).values())).liked


@pytest.mark.parametrize("song", [
    {"id": "s", "starred": "2026-10-26T12:00:00Z"}, {}, {"id": "wrong"},
])
async def test_reconcile_keeps_missing_star_without_confirmed_unstar(ledger, song):
    from app.db import session_scope

    user, _ = ledger
    async with session_scope() as s:
        ev = await record(s, user.id, FavoriteTarget(nd_song_id="s"), True, ts=NOW)
        later = ev.received_at + timedelta(days=2)
        nd = AsyncMock()
        nd.get_song.return_value = song
        assert await reconcile(s, user, {}, now=later) == 0
        assert await reconcile(s, user, {}, now=later, nd=nd) == 0
        nd.get_song.assert_awaited_once_with("s")
        assert next(iter((await snapshot(s, user.id, later)).values())).liked


async def test_old_star_cannot_resurrect_own_unlike_and_pending_has_no_nd(ledger):
    from app.db import session_scope
    user, _ = ledger
    async with session_scope() as s:
        ev = await record(s, user.id, FavoriteTarget(nd_song_id="s"), False, ts=NOW)
        await record(s, user.id, FavoriteTarget(ref="dz:pending"), True, ts=NOW)
        later = ev.received_at + timedelta(hours=25)
        assert await reconcile(s, user, {"song": [{"id": "s", "starred": "2020-01-01T00:00:00Z"}]}, now=later) == 0
        states = list((await snapshot(s, user.id)).values())
        assert next(x for x in states if x.ref == "dz:pending").liked
        assert not next(x for x in states if x.nd_id == "s").liked


async def test_failed_mirror_retries_instead_of_synthesizing_unlike(ledger):
    from app.db import session_scope
    user, _ = ledger
    async with session_scope() as s:
        ev = await record(s, user.id, FavoriteTarget(nd_song_id="s"), True, ts=NOW, mirror_pending=True)
        nd = AsyncMock()
        later = ev.received_at + timedelta(days=2)
        nd.get_song.return_value = {}
        assert await reconcile(s, user, {}, now=later, nd=nd) == 0
        nd.star.assert_awaited_once_with(song_ids=["s"])
        assert ev.mirror_pending
        nd.get_song.return_value = {"id": "s", "starred": "2026-10-26T12:00:00Z"}
        assert await reconcile(s, user, {}, now=later, nd=nd) == 0
        assert nd.star.await_count == 2
        assert not ev.mirror_pending
        assert next(iter((await snapshot(s, user.id)).values())).liked


async def test_scan_acknowledges_only_stars_that_reached_navidrome(ledger, monkeypatch):
    from app.db import session_scope
    from app.favorites_navidrome import deliver_pending

    user, _ = ledger
    nd = AsyncMock()
    nd.get_starred2.return_value = {"song": [{"id": "visible"}]}
    nd.get_song.return_value = {}
    monkeypatch.setattr("app.auth.user_navidrome", lambda _: nd)
    async with session_scope() as s:
        visible = await record(s, user.id, FavoriteTarget(nd_song_id="visible"), True, ts=NOW, mirror_pending=True)
        missing = await record(s, user.id, FavoriteTarget(nd_song_id="missing"), True, ts=NOW, mirror_pending=True)
        await deliver_pending(s)
        assert not visible.mirror_pending
        assert missing.mirror_pending
        nd.get_song.assert_awaited_once_with("missing")
        nd.get_song.return_value = {"id": "missing", "starred": "2026-10-26T12:00:00Z"}
        await deliver_pending(s)
        assert not missing.mirror_pending


async def test_command_repeat_and_stale_request_do_not_overwrite_newer_decision(ledger):
    from app.db import session_scope
    user, _ = ledger
    async with session_scope() as s:
        nd = AsyncMock()
        target = FavoriteTarget(nd_song_id="s")
        await command(s, user, [target], liked=True, operation="one", ts=NOW, nd=nd)
        await command(s, user, [target], liked=False, operation="two", ts=NOW + timedelta(seconds=2), nd=nd)
        await command(s, user, [target], liked=True, operation="one", ts=NOW, nd=nd)
        await command(s, user, [target], liked=True, operation="late", ts=NOW - timedelta(seconds=2), nd=nd)
        nd.star.assert_awaited_once()
        assert not next(iter((await snapshot(s, user.id)).values())).liked


async def test_assistant_partial_failure_journals_only_successful_types(ledger):
    from app.db import session_scope
    user, _ = ledger
    async with session_scope() as s:
        nd = AsyncMock()
        nd.star.side_effect = [None, RuntimeError("ND down")]
        with pytest.raises(RuntimeError):
            await command(s, user, [FavoriteTarget(nd_song_id="s"),
                                   FavoriteTarget(target_type="album", nd_album_id="a")],
                          liked=True, client="assistant", context="assistant:bulk", nd=nd)
        rows = list((await s.execute(select(PlayEvent))).scalars())
        assert len(rows) == 1 and rows[0].target_type == "track"
        assert rows[0].client == "assistant" and rows[0].context == "assistant:bulk"


async def test_incomplete_snapshot_does_not_remove_state(ledger):
    from app.db import session_scope
    user, _ = ledger
    async with session_scope() as s:
        await record(s, user.id, FavoriteTarget(nd_song_id="s"), True, ts=NOW)
        with pytest.raises(ValueError):
            await reconcile(s, user, {"song": None}, now=NOW + timedelta(days=2))
        assert next(iter((await snapshot(s, user.id)).values())).liked


async def test_v1_profile_counts_one_server_and_legacy_like_and_neutral_unlike(ledger, monkeypatch):
    from app.db import session_scope
    from app.mixes.taste_build import build_profile
    from app.models.base import utcnow
    from app.plays import record_events

    # Only the event ledger determines the score. Do not fetch a real Deezer track for this synthetic ref.
    monkeypatch.setattr("app.mixes.taste_build.catalog_info", AsyncMock(return_value={}))
    user, _ = ledger
    async with session_scope() as s:
        at = utcnow() - timedelta(minutes=1)
        await record(s, user.id, FavoriteTarget(ref="dz:1", target_data={"artist": "A", "title": "T"}),
                     True, ts=at, event_id="server")
        await record_events(s, user.id, [dict(event_id="legacy", ts=at + timedelta(seconds=1),
                                            kind="like", ref="dz:1", client="pwa")])
        p = await build_profile(s, user, now=at + timedelta(seconds=2))
        assert p.tracks["dz:1"].liked and p.tracks["dz:1"].score == pytest.approx(1, abs=.001)
        await record(s, user.id, FavoriteTarget(ref="dz:1"), False, ts=at + timedelta(seconds=3))
        p = await build_profile(s, user, now=at + timedelta(seconds=4))
        assert "dz:1" not in p.tracks
        await record(s, user.id, FavoriteTarget(ref="dz:1"), True, ts=at + timedelta(seconds=5))
        p = await build_profile(s, user, now=at + timedelta(seconds=6))
        assert p.tracks["dz:1"].score == pytest.approx(1, abs=.001)


async def test_sync_timeout_preserves_state(ledger, monkeypatch):
    from app import auth
    from app.db import session_scope
    from app.favorites_navidrome import sync_user
    user, _ = ledger
    nd = AsyncMock()
    nd.get_starred2.side_effect = TimeoutError("offline")
    monkeypatch.setattr(auth, "user_navidrome", lambda user: nd)
    async with session_scope() as s:
        await record(s, user.id, FavoriteTarget(nd_song_id="s"), True, ts=NOW)
    with pytest.raises(TimeoutError):
        await sync_user(user)
    nd.aclose.assert_awaited_once()
    async with session_scope() as s:
        assert next(iter((await snapshot(s, user.id)).values())).liked


async def test_missing_starred2_envelope_is_not_an_empty_snapshot():
    from app.library.navidrome import NavidromeClient, SubsonicError
    nd = NavidromeClient("qa", "unused", client=AsyncMock())
    nd.call = AsyncMock(return_value={"status": "ok"})
    with pytest.raises(SubsonicError):
        await nd.get_starred2()
    nd.call.return_value = {"status": "ok", "starred2": {}}
    assert await nd.get_starred2() == {}


async def test_pending_album_is_delivered_after_verified_library_binding(ledger):
    from app.db import session_scope
    from app.favorites import remember
    from app.models.base import utcnow
    user, _ = ledger
    async with session_scope() as s:
        nd = AsyncMock()
        await command(s, user, [FavoriteTarget(target_type="album", ref="dz:9")], liked=True, nd=nd)
        nd.star.assert_not_awaited()
        await remember(s, FavoriteTarget(target_type="album", ref="dz:9", nd_album_id="album9"))
        nd.get_album.return_value = {"id": "album9", "starred": "2026-10-26T12:00:00Z"}
        await reconcile(s, user, {}, now=utcnow(), nd=nd)
        nd.star.assert_awaited_once_with(album_ids=["album9"])
        state = next(iter((await snapshot(s, user.id)).values()))
        assert state.liked and not state.event.mirror_pending


async def test_a_transfers_album_and_artist_are_tied_once_they_come_without_restarring(ledger, monkeypatch):
    """What a transfer liked that Navidrome did not know then waits, and the ♥ sync ties it once it comes: its star
    is the transfer's then — not the listener's own like, and not starred again."""
    from app.db import session_scope
    from app.favorites_navidrome import enrich_pending_subjects
    from app.imports import apply
    from app.models.imports import ImportCollection, ImportItem
    from app.models.library import Album
    user, _ = ledger
    nd = AsyncMock()
    nd.search3.return_value = {"artist": []}  # the artist is not in Navidrome yet
    monkeypatch.setattr(apply, "_nd", lambda _user: nd)
    async with session_scope() as s:
        imp = Import(user_id=user.id, source="yandex", method="token")
        s.add(imp)
        await s.flush()
        collections = [ImportCollection(import_id=imp.id, kind=k, external_id=k, title=k) for k in ("albums", "artists")]
        s.add_all(collections)
        await s.flush()
        for coll in collections:
            s.add(ImportItem(import_id=imp.id, collection_id=coll.id, external_id="9", ref="dz:9",
                             raw_json={"name": "A"}, status="done"))
        await s.flush()
        await apply.star_albums_artists(s, imp)
        nd.star.assert_not_awaited()
        waiting = list((await s.execute(select(FavoriteSubject))).scalars())
        assert sorted((x.target_type, x.ref, x.nd_id) for x in waiting) == [("album", "dz:9", None), ("artist", "dz:9", None)]

        # the album and the artist come into the library and Navidrome
        album = Album(uid="a9", title="Album", album_artist="A", deezer_album_id="9")
        s.add(album)
        await s.flush()
        s.add(filed_track(uid="t9", path="a/t.mp3", nd_song_id="song9", album_id=album.id,
                    artist="A", title="T", fingerprint="a|t"))
        await s.flush()
        nd.get_song.return_value = {"id": "song9", "albumId": "album9"}
        nd.search3.return_value = {"artist": [{"id": "artist9", "name": "A"}]}
        await enrich_pending_subjects(s, nd)
        tied = list((await s.execute(select(FavoriteSubject))).scalars())
        assert sorted((x.target_type, x.nd_id) for x in tied) == [("album", "album9"), ("artist", "artist9")]

        body = {"album": [{"id": "album9"}], "artist": [{"id": "artist9"}, {"id": "outside"}]}
        assert await reconcile(s, user, body, now=NOW) == 1
        states = list((await snapshot(s, user.id)).values())
        assert len(states) == 1 and states[0].target_type == "artist" and states[0].nd_id == "outside"
        nd.star.assert_not_awaited()
        nd.unstar.assert_not_awaited()


@pytest.mark.parametrize("typ", ["track", "album", "artist"])
@pytest.mark.parametrize("reverse", [False, True])
def test_retracting_compensation_restores_original_date_and_ignores_legacy_duplicate(typ, reverse):
    rows = [event("a", "like", typ=typ),
            event("legacy", "like", NOW + timedelta(seconds=1), typ=typ),
            event("c", "unlike", NOW + timedelta(seconds=2), typ=typ, reverts="a"),
            event("r", "like", NOW + timedelta(seconds=3), typ=typ, reverts="c")]
    state = next(iter(fold(list(reversed(rows)) if reverse else [*rows, rows[-1]]).values()))
    assert state.liked and state.since == NOW and state.event.event_id == "a"


@pytest.mark.parametrize("kind", ["like", "unlike"])
def test_late_retraction_preserves_newer_independent_decision(kind):
    rows = [event("a", "like"), event("c", "unlike", NOW + timedelta(seconds=1), reverts="a"),
            event("new", kind, NOW + timedelta(seconds=2)),
            event("r", "like", NOW + timedelta(seconds=3), reverts="c")]
    state = next(iter(fold(rows).values()))
    assert state.event.event_id == "new" and state.liked == (kind == "like")
    assert state.since == (rows[2].ts if kind == "like" else None)


def test_parallel_compensations_require_both_retractions():
    rows = [event("a", "like"), event("c1", "unlike", reverts="a"),
            event("c2", "unlike", reverts="a"), event("r1", "like", reverts="c1")]
    assert not next(iter(fold(rows).values())).liked
    rows.append(event("r2", "like", reverts="c2"))
    assert next(iter(fold(rows).values())).since == NOW


@pytest.mark.parametrize("bad", ["unknown", "target", "type", "user", "cycle"])
def test_inert_compensation_does_not_renew_grace_or_undo_unlike(bad):
    rows = [event("a", "unlike")]
    kwargs = {"reverts": "a", "received": NOW + timedelta(days=2)}
    if bad == "unknown":
        kwargs["reverts"] = "missing"
    elif bad == "target":
        kwargs["ref"] = "dz:2"
    elif bad == "type":
        kwargs["typ"] = "album"
    elif bad == "user":
        kwargs["user"] = 2
    else:
        kwargs["reverts"] = "other"
        rows.append(event("other", "unlike", reverts="bad"))
    rows.append(event("bad", "like", **kwargs))
    state = fold(rows)[("track", "ref:dz:1")]
    assert not state.liked and state.received_at == NOW


def test_long_compensation_chain_is_iterative_and_preserves_original_date():
    rows = [event("a", "like")]
    for i in range(2000):
        rows.append(event(f"c{i}", "unlike", reverts=rows[-1].event_id))
    assert next(iter(fold(rows).values())).since == NOW


async def test_restoration_requeues_delivered_mirror_and_preserves_original_date(ledger):
    from app.db import session_scope
    from app.plays import record_events
    user, _ = ledger
    async with session_scope() as s:
        original = await record(s, user.id, FavoriteTarget(nd_song_id="s"), True,
                                ts=NOW, event_id="a")
        def payload(eid, kind, target):
            return dict(event_id=eid, kind=kind, ts=NOW, nd_song_id="s",
                        client="app/1", reverts_event_id=target)
        nd = AsyncMock()
        nd.get_song.return_value = {"id": "s"}
        assert (await record_events(s, user.id, [payload("c", "unlike", "a")])).accepted == 1
        assert not next(iter((await snapshot(s, user.id)).values())).liked
        await reconcile(s, user, {"song": [{"id": "s"}]}, nd=nd)
        nd.unstar.assert_awaited_once_with(song_ids=["s"])
        assert not original.mirror_pending
        assert (await record_events(s, user.id, [payload("r", "like", "c")])).accepted == 1
        state = next(iter((await snapshot(s, user.id)).values()))
        assert state.liked and state.since == NOW and original.mirror_pending
        nd.get_song.return_value = {"id": "s", "starred": "2026-10-26T12:00:00Z"}
        await reconcile(s, user, {}, nd=nd)
        nd.star.assert_awaited_once_with(song_ids=["s"])
        assert not original.mirror_pending
        original_received = state.received_at
        assert (await record_events(s, user.id, [payload("r", "like", "c")])).duplicates == 1
        state = next(iter((await snapshot(s, user.id)).values()))
        assert state.received_at == original_received and not state.event.mirror_pending


async def test_compensation_before_original_requeues_neutral_mirror(ledger):
    from app.db import session_scope
    from app.plays import record_events
    user, _ = ledger
    async with session_scope() as s:
        def payload(eid, kind, target=None):
            return dict(event_id=eid, kind=kind, ts=NOW, nd_song_id="s",
                        client="app/1", reverts_event_id=target)
        await record_events(s, user.id, [payload("c", "unlike", "a")])
        assert await snapshot(s, user.id) == {}
        await record_events(s, user.id, [payload("a", "like")])
        state = next(iter((await snapshot(s, user.id)).values()))
        assert not state.liked and state.event.mirror_pending
        nd = AsyncMock()
        await reconcile(s, user, {"song": [{"id": "s"}]}, nd=nd)
        nd.unstar.assert_awaited_once_with(song_ids=["s"])


async def test_a_like_whose_file_is_away_is_not_unliked_by_navidrome(ledger, tmp_path, monkeypatch):
    """Navidrome does not list a song whose file it does not find (a music drive away for a while): its star is
    not seen, but that is no unlike of the listener's — the like stays. With the file there, it is one."""
    from app import config
    from app.db import session_scope

    monkeypatch.setenv("MUSIC_ROOT", str(tmp_path))
    config.get_settings.cache_clear()
    user, _ = ledger
    async with session_scope() as s:
        s.add(filed_track(artist="Кино", title="Кукушка", fingerprint="кино|кукушка", path="k/kukushka.mp3", nd_song_id="s1"))
        await s.flush()
        ev = await record(s, user.id, FavoriteTarget(nd_song_id="s1"), True, ts=NOW)
        later = ev.received_at + timedelta(hours=25)
        nd = AsyncMock()
        nd.get_song.return_value = {"id": "s1"}
        assert await reconcile(s, user, {}, now=later, nd=nd) == 0  # the file is not on the disk: kept
        nd.get_song.assert_not_awaited()
        assert next(iter((await snapshot(s, user.id, later)).values())).liked
        (tmp_path / "library" / "k").mkdir(parents=True)
        (tmp_path / "library" / "k" / "kukushka.mp3").write_bytes(b"sound")
        assert await reconcile(s, user, {}, now=later, nd=nd) == 1  # it is: unliked in another app
        assert not next(iter((await snapshot(s, user.id, later)).values())).liked
    config.get_settings.cache_clear()


async def test_many_likes_gone_at_once_are_not_unliked(ledger):
    """Many likes gone from Navidrome at once is no person's doing (a rescan half done, a drive away): none of them
    is taken for an unlike."""
    from app.db import session_scope

    user, _ = ledger
    async with session_scope() as s:
        events = [await record(s, user.id, FavoriteTarget(nd_song_id=f"s{i}"), True, ts=NOW) for i in range(20)]
        later = max(e.received_at for e in events) + timedelta(hours=25)
        nd = AsyncMock()
        nd.get_song.return_value = {"id": "s19"}
        assert await reconcile(s, user, {"song": [{"id": f"s{i}"} for i in range(5)]}, now=later, nd=nd) == 0
        nd.get_song.assert_not_awaited()
        assert all(st.liked for st in (await snapshot(s, user.id, later)).values())
        # one at a time is the listener's
        assert await reconcile(s, user, {"song": [{"id": f"s{i}"} for i in range(19)]}, now=later, nd=nd) == 1


def test_how_many_gone_at_once_is_no_persons_doing():
    from app.library.presence import mass

    assert not mass(3, 5)  # a few: a person's
    assert not mass(11, 100)  # under a quarter
    assert mass(11, 40) and mass(500, 600)
