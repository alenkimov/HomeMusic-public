"""Unified library_events audit log & /api/library/history/{entity_type}/{entity_id}."""

from __future__ import annotations

from sqlalchemy import select

from app import audit
from app.db import session_scope
from app.models.artists import Artist
from app.models.library import Album, LibraryEvent, Track
from app.models.tidy import TidyProposal
from tests.test_plays import env as env  # pytest fixture


async def test_audit_actors_merge_transfer_and_api(env):
    """Verify actor attribution (user/ai/rule/system), merge history transfer/revert, filters, and pagination."""
    c = env["client"]

    async with session_scope() as s:
        artist = Artist(name="Тестовый Артист")
        s.add(artist)
        await s.flush()
        album = Album(uid="test-album-1", title="Тестовый Альбом", album_artist="Тестовый Артист")
        s.add(album)
        await s.flush()

        t1 = Track(title="Песня 1", artist="Тестовый Артист", album_id=album.id, fingerprint="тестовый артист|песня 1")
        t2 = Track(title="Песня 1 (дубль)", artist="Тестовый Артист", album_id=album.id, fingerprint="тестовый артист|песня 1 дубль")
        s.add_all([t1, t2])
        await s.flush()

        # 1. System ("Высшие силы") birth event
        audit.record_birth(s, "track", t1.id, reason="Скачан из каталога")
        audit.record_birth(s, "album", album.id, reason="Создан при импорте")
        audit.record_birth(s, "artist", artist.id, reason="Создан при импорте")

        # 2. AI event (audio analysis)
        with audit.as_actor("ai", label="MuQ-MuLan", reason="Анализ настроения"):
            audit.record(
                s,
                "track",
                t1.id,
                category="tags",
                kind="audio.analyzed",
                diff={"tags_added": ["энергичное", "рок"]},
            )

        # 3. Rule event linked to an accepted TidyProposal (can_revert_proposal=True)
        proposal = TidyProposal(
            key=f"title:track:{t1.id}:1",
            kind="title",
            section="names",
            subject_type="track",
            subject_id=t1.id,
            was_json={"title": "Песня 1 (Remastered)"},
            to_json={"title": "Песня 1"},
            by="rule",
            why="Убрано (Remastered)",
            state="accepted",
            undo_json={"title": "Песня 1 (Remastered)"},
        )
        s.add(proposal)
        await s.flush()

        with audit.as_actor("rule", label="Чистка названий", reason="Убрано (Remastered)", ref_type="tidy_proposal", ref_id=proposal.id):
            audit.record_edit(s, "track", t1.id, {"title": ["Песня 1 (Remastered)", "Песня 1"]})

        # 4. User event (logged-in user_id=1 -> actor_is_me=True)
        with audit.as_actor("user", user_id=1, reason="Поправил вручную"):
            audit.record(
                s,
                "track",
                t1.id,
                category="lyrics",
                kind="lyrics.offset",
                diff={"offset_ms": [0, -350]},
            )

        # 5. Event on duplicate track t2 -> transferred on merge into t1
        audit.record_birth(s, "track", t2.id, reason="Дубль из импорта")
        await s.flush()
        moved_ids = await audit.transfer_on_merge(s, "track", t2.id, t1.id)
        await s.commit()

        t1_id, t2_id, album_id, artist_id, prop_id = t1.id, t2.id, album.id, artist.id, proposal.id

    # Full track history
    r = await c.get(f"/api/library/history/track/{t1_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["entity_type"] == "track"
    assert body["entity_id"] == t1_id
    assert body["title"] == "Песня 1"
    assert body["subtitle"] == "Тестовый Артист"
    assert len(body["events"]) == 5  # 4 native + 1 transferred from t2

    by_kind = {e["kind"]: e for e in body["events"] if e["merged_from_id"] is None}
    assert by_kind["track.created"]["actor_kind"] == "system"
    assert by_kind["audio.analyzed"]["actor_kind"] == "ai"
    assert by_kind["audio.analyzed"]["actor_name"] == "MuQ-MuLan"
    assert by_kind["meta.edited"]["actor_kind"] == "rule"
    assert by_kind["meta.edited"]["can_revert_proposal"] is True
    assert by_kind["meta.edited"]["ref_id"] == prop_id
    assert by_kind["lyrics.offset"]["actor_kind"] == "user"
    assert by_kind["lyrics.offset"]["actor_is_me"] is True

    transferred = [e for e in body["events"] if e["merged_from_id"] == t2_id]
    assert len(transferred) == 1
    assert transferred[0]["kind"] == "track.created"

    # Category filter
    r_lyr = await c.get(f"/api/library/history/track/{t1_id}", params={"category": "lyrics"})
    assert r_lyr.status_code == 200
    assert [e["kind"] for e in r_lyr.json()["events"]] == ["lyrics.offset"]

    # Actor filter
    r_ai = await c.get(f"/api/library/history/track/{t1_id}", params={"actor": "ai"})
    assert r_ai.status_code == 200
    assert [e["kind"] for e in r_ai.json()["events"]] == ["audio.analyzed"]

    # Pagination
    p1 = (await c.get(f"/api/library/history/track/{t1_id}", params={"limit": 2})).json()
    assert len(p1["events"]) == 2
    assert p1["has_more"] is True
    assert p1["next_before_id"] == p1["events"][-1]["id"]
    p2 = (await c.get(f"/api/library/history/track/{t1_id}", params={"limit": 2, "before_id": p1["next_before_id"]})).json()
    assert len(p2["events"]) == 2
    assert p2["events"][0]["id"] < p1["events"][-1]["id"]

    # Album & Artist history
    r_alb = await c.get(f"/api/library/history/album/{album_id}")
    assert r_alb.status_code == 200
    assert r_alb.json()["title"] == "Тестовый Альбом"
    assert [e["kind"] for e in r_alb.json()["events"]] == ["album.created"]

    r_art = await c.get(f"/api/library/history/artist/{artist_id}")
    assert r_art.status_code == 200
    assert r_art.json()["title"] == "Тестовый Артист"
    assert [e["kind"] for e in r_art.json()["events"]] == ["artist.created"]

    # 404 on unknown entity
    assert (await c.get("/api/library/history/track/999999")).status_code == 404

    # Revert merge transfer moves event back to t2
    async with session_scope() as s:
        await audit.revert_transfer(s, "track", t1_id, t2_id, moved_ids)
        await s.commit()
        rows_t2 = list(
            (await s.execute(select(LibraryEvent).where(LibraryEvent.entity_type == "track", LibraryEvent.entity_id == t2_id))).scalars()
        )
        assert len(rows_t2) == 1
        assert rows_t2[0].merged_from_id is None
