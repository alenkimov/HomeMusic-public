

async def test_a_tag_of_the_same_name_in_cyrillic_is_one_tag(hub_env):
    """«Пляжный» made twice in different case is one tag."""
    from app import db, tags
    from app.models.accounts import User
    from app.security import encrypt

    db.init_engine()
    try:
        async with db.session_scope() as s:
            user = User(nd_username="tagger", nd_password_enc=encrypt("x"))
            s.add(user)
            await s.flush()
            a = await tags.get_or_create(s, "own", "Пляжный", user_id=user.id)
            b = await tags.get_or_create(s, "own", "  пляжный ", user_id=user.id)
            c = await tags.get_or_create(s, "own", "ПЛЯЖНЫЙ", user_id=user.id)
            assert a.id == b.id == c.id
            other = await tags.get_or_create(s, "own", "Вечерний", user_id=user.id)
            try:
                await tags.rename(s, user.id, other.id, "пляжный")
            except ValueError:
                pass
            else:
                raise AssertionError("renamed into a name that is taken")
    finally:
        await db.dispose()


def test_taxonomy_cleans_mojibake_splits_composites_and_ignores_junk():
    from app import tag_taxonomy

    # UTF-16LE/BE swapped ASCII mojibake from old MP3 ID3 tags
    assert tag_taxonomy.repair_utf16_mojibake("䰀漀挀愀氀ⴀ椀渀搀椀攀") == "Local-indie"
    assert tag_taxonomy.repair_utf16_mojibake("刀甀猀爀愀瀀") == "Rusrap"
    assert tag_taxonomy.repair_utf16_mojibake("倀漀瀀Ⰰ 䐀愀渀挀攀Ⰰ 伀琀栀攀爀") == "Pop, Dance, Other"
    # Real Japanese text must not be touched
    assert tag_taxonomy.repair_utf16_mojibake("動く城") == "動く城"

    # Canonical mappings across genre / context / mood
    assert tag_taxonomy.resolve("䰀漀挀愀氀ⴀ椀渀搀椀攀").targets == (("genre", "Инди"),)
    assert tag_taxonomy.resolve("\ufeffruspop").targets == (("genre", "Поп"),)
    assert tag_taxonomy.resolve("Chillstep").targets == (("genre", "Электроника"), ("mood", "Спокойное"))
    assert tag_taxonomy.resolve("Anime Rock").targets == (("genre", "Рок"), ("context", "Аниме"))
    assert tag_taxonomy.resolve("Asian Music").targets == (("context", "Азиатская"),)
    assert tag_taxonomy.resolve("Азиатская музыка").targets == (("context", "Азиатская"),)
    assert tag_taxonomy.resolve("Films/Games").targets == (("context", "Саундтрек"), ("context", "Игры"))
    assert tag_taxonomy.resolve("Alternative/Indie Pop/Indie Rock").targets == (
        ("genre", "Альтернатива"), ("genre", "Поп"), ("genre", "Инди"),
    )
    # Dance / Club map to mood «Танцевальное» only (no redundant genre «Танцевальная», no false «Электроника»)
    assert tag_taxonomy.canonical_name("genre", "Танцевальная") is None
    assert tag_taxonomy.resolve("Club").targets == (("mood", "Танцевальное"),)
    assert tag_taxonomy.resolve("Dance").targets == (("mood", "Танцевальное"),)
    assert tag_taxonomy.resolve("Танцевальная").targets == (("mood", "Танцевальное"),)
    assert tag_taxonomy.resolve("Dance Pop").targets == (("genre", "Поп"), ("mood", "Танцевальное"))
    assert tag_taxonomy.resolve("EDM").targets == (("genre", "Электроника"), ("mood", "Танцевальное"))

    # Websites & generic junk are silently ignored (never queued as unknown)
    for junk in ("[gidmp3.ru]", "DriveMusic.me", "mp3xa.cc", "_Blnk", "Other", "Unknown", "2024"):
        res = tag_taxonomy.resolve(junk)
        assert res.targets == () and res.unknowns == (), junk

    # Genuine unknown tag is captured for nightly AI classification, not shown raw
    res = tag_taxonomy.resolve("Kawaii Future Basscore")
    assert res.targets == ()
    assert res.unknowns == (("kawaii future basscore", "Kawaii Future Basscore"),)


def test_mood_picker_thresholds_and_conflicts():
    from app.moods import pick_moods

    # Neutral track -> no mood
    assert pick_moods({"Спокойное": 0.4, "Энергичное": 0.2, "Грустное": 0.1}) == []
    # Clear single mood
    assert pick_moods({"Грустное": 1.35, "Спокойное": 0.5, "Мрачное": 0.2}) == ["Грустное"]
    # Two compatible moods
    assert pick_moods({"Спокойное": 1.5, "Грустное": 1.25, "Мрачное": 0.1}) == ["Спокойное", "Грустное"]
    # Contradictory second mood is suppressed
    assert pick_moods({"Спокойное": 1.6, "Агрессивное": 1.3, "Мрачное": 0.2}) == ["Спокойное"]


def test_tag_emoji_normalization_and_language_flags():
    import pytest

    from app import tags

    # Valid single emojis (simple, variation selector, flag, ZWJ, keycap)
    assert tags.normalize_emoji(None) is None
    assert tags.normalize_emoji("   ") is None
    assert tags.normalize_emoji(" 🏖️ ") == "🏖️"
    assert tags.normalize_emoji("🎲") == "🎲"
    assert tags.normalize_emoji("🇬🇧") == "🇬🇧"
    assert tags.normalize_emoji("👨‍🚀") == "👨‍🚀"
    assert tags.normalize_emoji("1️⃣") == "1️⃣"
    assert tags.emoji_key("🏖️") == tags.emoji_key("🏖")

    # Invalid values: plain text or multiple emojis
    for bad in ("abc", "123", "🏖️🎲", "🔥 🔥"):
        with pytest.raises(ValueError):
            tags.normalize_emoji(bad)

    # Capitalized language names + automatic flag emojis
    for code, name in tags.LANG_NAMES.items():
        assert name[0].isupper(), (code, name)
        assert code in tags.LANG_EMOJIS and tags.normalize_emoji(tags.LANG_EMOJIS[code]) == tags.LANG_EMOJIS[code]
    assert tags.NO_WORDS == ("instrumental", "Без слов")


async def test_sync_projects_canonical_tags_queues_unknowns_and_ai_resolves(hub_env, monkeypatch):
    import json

    from sqlalchemy import select

    from app import db, moods, tags
    from app.mixes import embedder
    from app.models.accounts import User
    from app.models.library import Track, TrackFile
    from app.models.tags import Tag, TagAlias, TrackTag
    from app.security import encrypt
    from app.tidy import ai, scan_tags

    db.init_engine()
    try:
        async with db.session_scope() as s:
            user = User(nd_username="canonical", nd_password_enc=encrypt("x"))
            s.add(user)
            t1 = Track(
                artist="Artist A", title="Song A", fingerprint="artist a|song a",
                genre="Metal",  # legacy/file Track.genre must be completely ignored
                genre_sources={
                    "spotify": ["Chillstep", "BrandNewSubgenreX"],
                    "deezer": ["Films/Games", "Asian Music", "DeezerOnlyUnknownToken"],
                    "yandex": ["rusrap"],
                    "applemusic": ["䰀漀挀愀氀ⴀ椀渀搀椀攀", "Anime Rock"],
                    "file": ["DriveMusic.me", "Jazz", "FileOnlyUnknownToken"],
                },
            )
            s.add(t1)
            await s.flush()
            s.add(TrackFile(track_id=t1.id, path="a.mp3", uid="u-mood-1", main=True, nd_song_id="nd-song-1"))
            # Simulate a legacy manual genre tag that must be purged on full sync
            legacy_tag = Tag(group="genre", name="Asian Music", user_id=None)
            s.add(legacy_tag)
            await s.flush()
            s.add(TrackTag(track_id=t1.id, tag_id=legacy_tag.id, auto=False))
            await s.flush()

            await tags.sync(s)

            # Canonical tags assigned from trusted sources only; file/Track.genre/legacy manual auto tags are ignored/purged
            assigned = {
                (g, name)
                for g, name in (await s.execute(
                    select(Tag.group, Tag.name)
                    .join(TrackTag, TrackTag.tag_id == Tag.id)
                    .where(TrackTag.track_id == t1.id)
                )).all()
            }
            assert ("genre", "Инди") in assigned
            assert ("genre", "Электроника") in assigned
            assert ("genre", "Хип-хоп") in assigned
            assert ("mood", "Спокойное") in assigned
            assert ("context", "Аниме") in assigned
            assert ("context", "Саундтрек") not in assigned
            assert ("context", "Игры") not in assigned
            assert ("context", "Азиатская") not in assigned
            assert ("genre", "Метал") not in assigned
            assert ("genre", "Джаз") not in assigned
            assert ("genre", "Asian Music") not in assigned
            assert all(name not in {"BrandNewSubgenreX", "DeezerOnlyUnknownToken", "DriveMusic.me", "rusrap", "FileOnlyUnknownToken"} for _, name in assigned)

            # Legacy non-canonical auto tag was pruned
            assert await s.get(Tag, legacy_tag.id) is None

            # Unknown token from trusted source queued as pending; file and deezer unknowns ignored
            alias = await s.get(TagAlias, "brandnewsubgenrex")
            assert alias is not None and alias.status == "pending" and alias.seen_count == 1
            assert await s.get(TagAlias, "deezeronlyunknowntoken") is None
            assert await s.get(TagAlias, "fileonlyunknowntoken") is None

            # Source attribution maps canonical tags back to raw sources
            sources = json.loads(await tags.genre_sources_json(s, user.id))
            tag_by_name = {
                (t.group, t.name): t.id
                for t in (await s.execute(select(Tag).where(Tag.user_id.is_(None)))).scalars()
            }
            assert sources[str(t1.id)][str(tag_by_name[("genre", "Хип-хоп")])] == ["yandex"]
            assert sources[str(t1.id)][str(tag_by_name[("genre", "Электроника")])] == ["spotify"]

            # Nightly AI resolution maps BrandNewSubgenreX -> Синтвейв and re-syncs tracks
            async def fake_ask(session, budget, task, questions):
                assert task == "tag_map"
                await ai.mark_asked(session, task, questions)
                return [{"id": 0, "targets": [{"group": "genre", "name": "Синтвейв"}], "sure": True, "why": "синтвейв"}]

            monkeypatch.setattr(ai, "available", lambda: True)
            monkeypatch.setattr(ai, "ask", fake_ask)
            resolved = await scan_tags.resolve_unknown_tags(s, ai.Budget(0.0, 1.0))
            assert resolved == 1
            await s.refresh(alias)
            assert alias.status == "mapped" and alias.by == "ai"

            assigned_after = {
                (g, name)
                for g, name in (await s.execute(
                    select(Tag.group, Tag.name)
                    .join(TrackTag, TrackTag.tag_id == Tag.id)
                    .where(TrackTag.track_id == t1.id)
                )).all()
            }
            assert ("genre", "Синтвейв") in assigned_after
            t1_id = t1.id

        # GPU mood inference via mocked EmbedderClient.classify
        class FakeEmbedder:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def classify(self, keys, labels):
                return embedder.ClassifyResult(
                    model="fake",
                    scores={"nd:nd-song-1": {"Мрачное": 0.31}},
                    zscores={"nd:nd-song-1": {"Мрачное": 1.6, "Спокойное": 0.1}},
                    missing=[],
                )

        monkeypatch.setattr(embedder, "configured", lambda: True)
        monkeypatch.setattr(embedder, "EmbedderClient", FakeEmbedder)
        processed = await moods.infer_batch()
        assert processed == 1

        async with db.session_scope() as s:
            track = await s.get(Track, t1_id)
            assert track is not None
            assert track.moods_checked_at is not None
            assert (track.genre_sources or {}).get("embedder") == ["Мрачное"]
            mood_names = set((await s.execute(
                select(Tag.name)
                .join(TrackTag, TrackTag.tag_id == Tag.id)
                .where(TrackTag.track_id == t1_id, Tag.group == "mood")
            )).scalars())
            assert {"Спокойное", "Мрачное"} <= mood_names
    finally:
        await db.dispose()


def test_taxonomy_separates_hip_hop_subgenres_and_russian_scene_aliases():
    from app import tag_taxonomy

    abstract = tag_taxonomy.resolve("abstract hip hop")
    emo_rap = tag_taxonomy.resolve("emo rap")
    gangsta = tag_taxonomy.resolve("gangsta rap")
    cloud = tag_taxonomy.resolve("cloud rap")
    drill = tag_taxonomy.resolve("drill")
    boom_bap = tag_taxonomy.resolve("boom bap")

    subgenres = [
        {name for group, name in res.targets if group == "genre"}
        for res in (abstract, emo_rap, gangsta, cloud, drill, boom_bap)
    ]
    assert all(len(s) == 1 and "Хип-хоп" not in s for s in subgenres)
    assert len({next(iter(s)) for s in subgenres}) == 6
    assert ("mood", "Грустное") in emo_rap.targets

    for raw, expected in (
        ("russian indie", (("genre", "Инди"),)),
        ("russian post-punk", (("genre", "Пост-панк"),)),
        ("russian shoegaze", (("genre", "Шугейз"),)),
        ("russian emo", (("genre", "Эмо"), ("mood", "Грустное"))),
        ("russian punk", (("genre", "Панк"),)),
        ("horror punk", (("genre", "Панк"), ("mood", "Мрачное"))),
        ("russian underground", (("genre", "Абстрактный хип-хоп"),)),
        ("abstract hip-hop", (("genre", "Абстрактный хип-хоп"),)),
        ("ru underground", (("genre", "Абстрактный хип-хоп"),)),
    ):
        res = tag_taxonomy.resolve(raw)
        assert res.targets == expected and res.unknowns == (), raw


async def test_sync_suppresses_release_only_umbrella_rock_and_preserves_own_and_removed(hub_env):
    from sqlalchemy import select

    from app import db, tags
    from app.models.accounts import User
    from app.models.library import Track
    from app.models.tags import Tag, TagRemoved, TrackTag
    from app.security import encrypt

    db.init_engine()
    try:
        async with db.session_scope() as s:
            user = User(nd_username="rocker", nd_password_enc=encrypt("x"))
            s.add(user)
            own_tag = Tag(group="own", name="Любимое на ночь", user_id=user.id)
            s.add(own_tag)
            t_narrow = Track(
                artist="Автоспорт", title="Трек", fingerprint="autosport|trek",
                genre_sources={"spotify": ["indie rock", "shoegaze"], "yandex": ["rusrock"]},
            )
            t_both = Track(
                artist="Группа Б", title="Рок", fingerprint="gruppa b|rok",
                genre_sources={"spotify": ["indie rock", "rock"], "yandex": ["rusrock"]},
            )
            t_only_release = Track(
                artist="Группа В", title="Песня", fingerprint="gruppa v|pesnya",
                genre_sources={"yandex": ["rusrock"]},
            )
            s.add_all([t_narrow, t_both, t_only_release])
            await s.flush()
            s.add(TrackTag(track_id=t_narrow.id, tag_id=own_tag.id, auto=False))
            lang_tag = await tags.get_or_create(s, "lang", "Русский", code="ru")
            s.add(TagRemoved(track_id=t_narrow.id, tag_id=lang_tag.id))
            await s.flush()

            await tags.sync(s, [t_narrow.id, t_both.id, t_only_release.id])

            async def names_of(tid: int) -> set[tuple[str, str]]:
                return {
                    (g, n)
                    for g, n in (await s.execute(
                        select(Tag.group, Tag.name).join(TrackTag, TrackTag.tag_id == Tag.id)
                        .where(TrackTag.track_id == tid)
                    )).all()
                }

            narrow_names = await names_of(t_narrow.id)
            assert {("genre", "Инди"), ("genre", "Шугейз"), ("own", "Любимое на ночь")} <= narrow_names
            assert ("genre", "Рок") not in narrow_names
            assert ("genre", "Рок") in await names_of(t_both.id)
            assert ("genre", "Рок") in await names_of(t_only_release.id)
            assert await s.get(TagRemoved, (t_narrow.id, lang_tag.id)) is not None
    finally:
        await db.dispose()


async def test_genres_enrich_falls_back_to_artist_tags_and_caches_on_artist(hub_env, monkeypatch):
    from sqlalchemy import select

    from app import db, genres
    from app.models.artists import Artist, TrackArtist
    from app.models.library import Track
    from app.models.tags import Tag, TrackTag

    async def lfm_on():
        return True

    async def empty_track_tags(artist, title):
        return []

    async def fake_artist_tags(artist, limit=8):
        assert artist == "Автоспорт"
        return ["russian indie", "shoegaze", "not-a-known-genre-xyz"]

    monkeypatch.setattr(genres, "lastfm_configured", lfm_on)
    monkeypatch.setattr(genres, "lastfm_track_tags", empty_track_tags)
    monkeypatch.setattr(genres, "lastfm_artist_tags", fake_artist_tags)

    db.init_engine()
    try:
        async with db.session_scope() as s:
            art = Artist(name="Автоспорт")
            tr_row = Track(artist="Автоспорт", title="Нишевый", fingerprint="autosport|nishevyi")
            s.add_all([art, tr_row])
            await s.flush()
            s.add(TrackArtist(track_id=tr_row.id, position=0, artist_id=art.id))
            art_id, tr_id = art.id, tr_row.id

        assert await genres.enrich_batch() == 1

        async with db.session_scope() as s:
            art = await s.get(Artist, art_id)
            tr_row = await s.get(Track, tr_id)
            assert art is not None and art.genres_checked_at is not None
            assert (art.genre_sources or {}).get("lastfm") == ["russian indie", "shoegaze"]
            assert tr_row is not None and (tr_row.genre_sources or {}).get("lastfm") == ["russian indie", "shoegaze"]
            assigned = set((await s.execute(
                select(Tag.name).join(TrackTag, TrackTag.tag_id == Tag.id)
                .where(TrackTag.track_id == tr_id, Tag.group == "genre")
            )).scalars())
            assert {"Инди", "Шугейз"} <= assigned
    finally:
        await db.dispose()


async def test_genres_enrich_ignores_dz_albums_and_prunes_legacy_deezer_sources(hub_env, monkeypatch):
    from sqlalchemy import select

    from app import db, genres, microgenre_knn, tags
    from app.models.library import Album, Track
    from app.models.tags import Tag, TrackTag
    from app.services import svc

    assert "deezer" not in tags.TRUSTED_GENRE_SOURCES
    assert "dz" not in tags.RELEASE_GENRE_SOURCES
    assert "deezer" not in microgenre_knn.EXTERNAL_SOURCES

    class TrapDeezer:
        async def get_album(self, *_args, **_kwargs):
            raise AssertionError("genres.enrich_batch must not call Deezer get_album")

        async def get_album_credited(self, *_args, **_kwargs):
            raise AssertionError("genres.enrich_batch must not call Deezer get_album_credited")

    async def trap_album(ref: str, *, credited: bool = False):
        if ref.startswith("dz:"):
            raise AssertionError(f"genres.enrich_batch must not fetch Deezer album {ref}")
        raise AssertionError(f"unexpected album fetch: {ref}")

    async def lfm_off() -> bool:
        return False

    async def empty_lb(_pairs: dict[str, str], *, limit: int = 14) -> dict[str, list[str]]:
        return {}

    monkeypatch.setattr(svc, "deezer", TrapDeezer())
    monkeypatch.setattr(svc, "spotify", None)
    monkeypatch.setattr(svc, "musicbrainz", None)
    monkeypatch.setattr(svc, "album", trap_album)
    monkeypatch.setattr(genres, "lastfm_configured", lfm_off)
    monkeypatch.setattr(genres, "listenbrainz_artist_tags_batch", empty_lb)

    db.init_engine()
    try:
        async with db.session_scope() as s:
            alb = Album(uid="dz-alb-1", title="Old Album", album_artist="Artist", deezer_album_id="888")
            s.add(alb)
            await s.flush()
            tr = Track(
                artist="Artist",
                title="Song",
                fingerprint="artist|song",
                ref="dz:123",
                album_id=alb.id,
                catalog={"album_ref": "dz:999"},
                genre_sources={
                    "deezer": ["Pop", "Films/Games"],
                    "spotify": ["indie rock"],
                    "yandex": ["rusrock"],
                    "applemusic": ["shoegaze"],
                    "musicbrainz": ["maidcore"],
                    "lastfm": ["dream pop"],
                },
            )
            s.add(tr)
            await s.flush()
            assert genres._album_ref(tr) is None
            await tags.sync(s, [tr.id])
            tr_id = tr.id

        assert await genres.enrich_batch() == 1

        async with db.session_scope() as s:
            row = await s.get(Track, tr_id)
            assert row is not None
            assert "deezer" not in (row.genre_sources or {})
            assert row.genre_sources == {
                "spotify": ["indie rock"],
                "yandex": ["rusrock"],
                "applemusic": ["shoegaze"],
                "musicbrainz": ["maidcore"],
                "lastfm": ["dream pop"],
            }
            assigned = {
                (g, n)
                for g, n in (await s.execute(
                    select(Tag.group, Tag.name).join(TrackTag, TrackTag.tag_id == Tag.id)
                    .where(TrackTag.track_id == tr_id)
                )).all()
            }
            assert ("genre", "Поп") not in assigned
            assert ("context", "Саундтрек") not in assigned
            assert ("context", "Игры") not in assigned
            assert {("genre", "Инди"), ("genre", "Шугейз"), ("genre", "Мейдкор"), ("genre", "Дрим-поп")} <= assigned
    finally:
        await db.dispose()
