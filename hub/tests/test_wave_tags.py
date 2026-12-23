"""Regression tests for P4 Wave v2 tag, Genre x Mood, Last.fm match, focus, library_audio_nn, and era scoring."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from app.catalog.models import CatalogTrack
from app.mixes import candidates, embedder, wave_events, wave_picking, wave_sources, wave_state, wave_tags
from app.mixes.taste import Profile, TasteTrack, artist_key
from app.mixes.taste_math import V2Profile, calculate_profile
from app.mixes.taste_snapshot import TasteEvent, TasteSnapshot, TrackMetadata
from app.models.plays import PlayEvent

NOW = datetime(2026, 12, 22, 12, 0)


def _cand(
    n: int,
    artist: str,
    *,
    gens: dict[str, int] | None = None,
    rank: int | None = None,
    release_date: date | None = None,
    familiar: bool = False,
    score: float = 1.0,
    library_track_id: int | None = None,
) -> candidates.Cand:
    return candidates.Cand(
        track=CatalogTrack(
            ref=f"dz:{n}", source="dz", id=str(n), title=f"Track {n}",
            artist=artist, artists=[artist], duration_s=200,
            rank=rank, release_date=release_date,
        ),
        gens=dict(gens if gens is not None else {"deezer_radio": 0}),
        familiar=familiar,
        score=score,
        library_track_id=library_track_id,
    )


async def test_early_skip_penalizes_shared_narrow_tag_without_vectors(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_io(*a, **kw):
        return None

    monkeypatch.setattr("app.mixes.wave_pool.gather", no_io)
    st = wave_state.State(taste_model="v2")
    p = V2Profile(user_id=1, now=NOW)
    rt = wave_state.Runtime(user_id=1, mode="discover", state=st, profile=p)
    skipped = _cand(1, "Король и Шут")
    st.out[skipped.track.ref] = skipped
    rt.cand_tags[skipped.track.ref] = ("genre:Панк", "genre:Рок", "mood:Мрачное")

    ev = PlayEvent(
        user_id=1, event_id="skip-punk", ts=NOW, received_at=NOW,
        kind="skip", ref=skipped.track.ref, position_s=8.0, duration_s=200,
        client="pwa", target_type="track",
    )
    await wave_events.learn("sid", rt, [ev])

    assert "genre:Панк" in st.neg_tags and "genre:Рок" not in st.neg_tags
    other_punk = _cand(2, "Другой Панк")
    indie_rock = _cand(3, "Автоспорт")
    v_punk = wave_picking.value(
        other_punk, st, {}, None, None, cand_tags=("genre:Панк", "genre:Рок"), profile=p,
    )
    v_indie = wave_picking.value(
        indie_rock, st, {}, None, None, cand_tags=("genre:Инди", "genre:Рок"), profile=p,
    )
    assert v_punk < v_indie

    # State JSON preserves tag signals across restarts.
    reloaded = wave_state.State.load(st.dump())
    assert reloaded.neg_tags == st.neg_tags and reloaded.pos_tags == st.pos_tags


def test_genre_mood_mismatch_penalizes_inside_same_base_genre() -> None:
    p = V2Profile(user_id=1, now=NOW)
    sad_session = wave_state.State(
        taste_model="v2",
        pos_tags={"genre:Эмо-рэп": 1.0, "mood:Грустное": 1.0, "mood:Мрачное": 1.0},
        pos_pairs={"Эмо-рэп|Грустное": 1.0},
        pos_moods_by_genre={"Эмо-рэп": ["Грустное", "Мрачное"]},
    )
    c_dance = _cand(1, "Тусовщик")
    c_sad = _cand(2, "Лирик")
    v_dance = wave_picking.value(
        c_dance, sad_session, {}, None, None, cand_tags=("genre:Хип-хоп", "mood:Танцевальное"), profile=p,
    )
    v_sad = wave_picking.value(
        c_sad, sad_session, {}, None, None, cand_tags=("genre:Хип-хоп", "mood:Грустное"), profile=p,
    )
    assert v_dance < v_sad

    # Reverse direction: sad rap is penalized in a dance session.
    dance_session = wave_state.State(
        taste_model="v2",
        pos_tags={"genre:Хип-хоп": 1.0, "mood:Танцевальное": 1.0},
        pos_pairs={"Хип-хоп|Танцевальное": 1.0},
        pos_moods_by_genre={"Хип-хоп": ["Танцевальное"]},
    )
    assert wave_picking.value(
        c_sad, dance_session, {}, None, None, cand_tags=("genre:Хип-хоп", "mood:Грустное"), profile=p,
    ) < wave_picking.value(
        c_dance, dance_session, {}, None, None, cand_tags=("genre:Хип-хоп", "mood:Танцевальное"), profile=p,
    )


def test_anti_macro_genre_penalizes_pure_pop_without_hurting_indie_or_synthpop() -> None:
    p = V2Profile(user_id=1, now=NOW, anti_macro_genres={"Поп", "Эстрада", "Шансон"})
    st = wave_state.State(taste_model="v2")
    c = _cand(1, "Кто-то")
    v_pop = wave_picking.value(c, st, {}, None, None, cand_tags=("genre:Поп",), profile=p)
    v_indie_pop = wave_picking.value(c, st, {}, None, None, cand_tags=("genre:Инди", "genre:Поп"), profile=p)
    v_synth = wave_picking.value(c, st, {}, None, None, cand_tags=("genre:Синтпоп",), profile=p)
    assert v_pop == pytest.approx(c.score - wave_tags.ANTI_MACRO_PENALTY)
    assert v_indie_pop == pytest.approx(c.score)
    assert v_synth == pytest.approx(c.score)
    # Familiar tracks are exempt.
    c_fam = _cand(2, "Свой", familiar=True)
    assert wave_picking.value(c_fam, st, {}, None, None, cand_tags=("genre:Поп",), profile=p) == pytest.approx(c_fam.score)


def test_deezer_radio_zero_lastfm_match_loses_to_matched_or_ytm_confirmed() -> None:
    p = V2Profile(user_id=1, now=NOW)
    st = wave_state.State(taste_model="v2")
    dz_miss = _cand(1, "Чужой", gens={"deezer_radio": 0})
    dz_hit = _cand(2, "Близкий", gens={"deezer_radio": 0})
    ytm_ok = _cand(3, "Подтверждён", gens={"deezer_radio": 0, "ytm_radio": 2})
    match = {artist_key("Близкий"): 0.85}
    st.pool = {c.track.ref: c for c in (dz_miss, dz_hit, ytm_ok)}

    picked = wave_picking.pick(st, p, "discover", {}, n=3, artist_match=match)
    assert picked[2].track.ref == "dz:1"
    assert picked[0].track.ref == "dz:2"


def test_era_penalty_skips_unknown_date_and_matches_old_seed_era() -> None:
    assert wave_tags.era_penalty(None, 2023.0, 900_000) == 0.0
    assert wave_tags.era_penalty(date(2005, 1, 1), 2023.0, 900_000, seed_year=2002) == 0.0
    assert wave_tags.era_penalty(date(2005, 1, 1), 2023.0, 50_000) == 0.0
    assert wave_tags.era_penalty(date(2005, 1, 1), 2023.0, 900_000) > 0.30
    assert wave_tags.era_penalty(date(2022, 6, 1), 2023.0, 900_000) == 0.0


def test_v1_rollback_ignores_all_v2_tag_match_and_era_adjustments() -> None:
    st_v1 = wave_state.State(taste_model="v1", neg_tags={"genre:Панк": 2.0})
    c = _cand(1, "Старый Хит", gens={"deezer_radio": 0}, rank=900_000, release_date=date(2003, 1, 1), score=1.0)
    assert wave_picking.value(
        c, st_v1, {}, None, None,
        cand_tags=("genre:Панк", "genre:Поп"),
        profile=Profile(user_id=1, now=NOW),
        artist_match=0.0,
        focus_active=True,
    ) == pytest.approx(1.0)


def test_focus_active_amplifies_session_vector_closeness() -> None:
    st = wave_state.State(taste_model="v2", positive_weights={"p1": 2.0, "p2": 2.0})
    c = _cand(1, "A", score=1.0)
    vectors = {"dz:1": [1.0, 0.0], "p1": [1.0, 0.0]}
    normal_v = wave_picking.value(c, st, vectors, [1.0, 0.0], None, focus_active=False)
    focused_v = wave_picking.value(c, st, vectors, [1.0, 0.0], None, focus_active=True)
    assert focused_v > normal_v
    assert focused_v - normal_v == pytest.approx(wave_picking.FOCUS_SOUND_WEIGHT - wave_picking.SOUND_WEIGHT)


def test_personal_wave_sources_include_library_audio_nn_when_embedder_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(embedder, "configured", lambda: True)
    p = V2Profile(user_id=1, now=NOW)
    seed = TasteTrack(key="nd:1", ref="dz:1", artist="Автоспорт", title="Трек", score=2.0)
    gens = wave_sources.generators(p, None, None, [seed])
    assert "library_audio_nn" in gens


def test_calculate_profile_computes_tag_pair_anti_macro_and_median_year() -> None:
    events = tuple(
        TasteEvent(
            user_id=1, event_id=f"e-{i}", ts=NOW, received_at=NOW,
            kind="finish", ref=f"dz:{i}", position_s=200.0, duration_s=200.0,
        )
        for i in range(6)
    )
    meta = tuple(
        TrackMetadata(
            ref=f"dz:{i}", artist=f"Indie {i}", title=f"Song {i}",
            tags=("genre:Инди", "mood:Грустное"),
            release_year=2020 + (i % 4),
        )
        for i in range(6)
    )
    p = calculate_profile(TasteSnapshot(user_id=1, events=events, metadata=meta), now=NOW, timezone="UTC")
    assert p.tag_weights["genre:Инди"] > 0
    assert p.pair_weights["Инди|Грустное"] > 0
    assert "Поп" in p.anti_macro_genres and "Эстрада" in p.anti_macro_genres
    assert p.median_release_year == pytest.approx(2021.0)


async def test_load_candidate_tags_uses_track_tags_and_artist_cache(hub_env) -> None:
    from app import db, tags
    from app.models.artists import Artist, ArtistName
    from app.models.library import Track

    db.init_engine()
    try:
        async with db.session_scope() as s:
            t_lib = Track(
                artist="Автоспорт", title="Песня", fingerprint="autosport|pesnya",
                genre_sources={"spotify": ["indie rock", "shoegaze"]},
            )
            art = Artist(name="Овсянкин", genre_sources={"lastfm": ["abstract hip hop"]})
            s.add_all([t_lib, art])
            await s.flush()
            s.add(ArtistName(artist_id=art.id, name="Овсянкин", key="овсянкин", source="library"))
            await tags.sync(s, [t_lib.id])
            await s.flush()

            c_lib = _cand(1, "Автоспорт", library_track_id=t_lib.id)
            c_ext = _cand(2, "Овсянкин")
            loaded = await wave_tags.load_candidate_tags(s, [c_lib, c_ext])
            assert set(loaded["dz:1"]) == {"genre:Инди", "genre:Шугейз"}
            assert loaded["dz:2"] == ("genre:Абстрактный хип-хоп",)
    finally:
        await db.dispose()


def test_tag_filter_validation_and_scoring() -> None:
    clean = wave_tags.validate_tag_filter({"genre:инди": "yes", "mood:Грустное": "yes", "genre:Панк": "no"})
    assert clean == {"genre:Инди": "yes", "mood:Грустное": "yes", "genre:Панк": "no"}
    with pytest.raises(ValueError):
        wave_tags.validate_tag_filter({"genre:НесуществующийЖанр": "yes"})
    with pytest.raises(ValueError):
        wave_tags.validate_tag_filter({"context:Аниме": "yes"})

    assert wave_tags.filter_adjustment(("genre:Инди", "mood:Грустное"), clean) == pytest.approx(
        2 * wave_tags.FILTER_YES_BONUS
    )
    assert wave_tags.filter_adjustment(("genre:Панк",), clean) == pytest.approx(
        -wave_tags.FILTER_NO_PENALTY - wave_tags.FILTER_MISS_PENALTY
    )


async def test_wave_api_tag_filter_roundtrip_and_validation(hub_env, monkeypatch: pytest.MonkeyPatch) -> None:
    import respx

    from app import listen
    from app.main import create_app
    from app.services import svc
    from tests.support import FakeDeezer, app_client
    from tests.test_mixes import ND, history, user_id
    from tests.test_wave import fake_sources, tr

    monkeypatch.setattr("app.listen.ahead.prefetch", lambda uid, refs: len(refs))
    monkeypatch.setattr(listen, "warm_light", lambda refs: None)
    nd = ND()
    app = create_app()
    async with app.router.lifespan_context(app):
        svc.deezer = FakeDeezer()
        with respx.mock(assert_all_called=False) as mock:
            mock.route(host="navidrome.test").mock(side_effect=nd.handler)
            async with app_client(app) as client:
                await history(await user_id("admin"))
                fake_sources(monkeypatch, [tr(5000 + i) for i in range(30)])
                bad = await client.post("/api/wave/start", json={"tag_filter": {"genre:InvalidTag": "yes"}})
                assert bad.status_code == 422

                started = await client.post("/api/wave/start", json={"tag_filter": {"genre:Инди": "yes", "genre:Панк": "no"}})
                assert started.status_code == 200, started.text
                data = started.json()
                assert data["tag_filter"] == {"genre:Инди": "yes", "genre:Панк": "no"}

                sid = data["session_id"]
                cleared = await client.post(f"/api/wave/{sid}/next", json={"tag_filter": {}})
                assert cleared.status_code == 200 and cleared.json()["tag_filter"] == {}
