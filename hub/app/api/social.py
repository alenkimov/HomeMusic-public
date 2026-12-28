"""Social API: users directory, profiles, avatars/banners, taste compatibility (Euler/Venn), and Community Map."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from PIL import Image
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import avatars, playlists, quotas, social
from app.api.playback_devices import online_user_ids
from app.api.playlists import _outs as playlist_outs
from app.api.schemas.admin import QuotaSummaryOut
from app.api.schemas.common import OkOut
from app.api.schemas.playlists import PlaylistOut
from app.auth import current_user
from app.db import get_session
from app.library.artists import key as artist_name_key
from app.library.cards import tracks_out
from app.library.looks import spotify_photos
from app.library.schemas import NdSongOut
from app.models.accounts import User, UserRole
from app.models.library import Track
from app.models.playlists import Playlist, SavedPlaylist
from app.permissions import effective_role
from app.schema import Schema

router = APIRouter(tags=["social"])


class SocialArtistOut(Schema):
    id: int
    name: str
    photo_url: str | None = None


class UserCardOut(Schema):
    id: int
    username: str
    role: UserRole
    is_admin: bool
    avatar_url: str | None = None
    bio: str | None = None
    online: bool = False
    last_seen_at: datetime | None = None
    last_seen_label: str = ""
    public_playlists_count: int = 0
    liked_count: int = 0
    plays_count: int = 0
    match_pct: int | None = None
    top_genres: list[str] = []


class UserStatsSummaryOut(Schema):
    plays_count: int = 0
    hours_listened: float = 0.0
    liked_count: int = 0
    top_artists: list[SocialArtistOut] = []
    top_genres: list[str] = []


class CompatibilityOut(Schema):
    score_pct: int | None = None
    verdict: str
    artist_pct: int = 0
    vibe_pct: int = 0
    track_pct: int = 0
    my_tracks_count: int = 0
    their_tracks_count: int = 0
    shared_tracks_count: int = 0
    shared_artists: list[SocialArtistOut] = []
    my_only_artists: list[SocialArtistOut] = []
    their_only_artists: list[SocialArtistOut] = []
    my_only_genres: list[str] = []
    shared_genres: list[str] = []
    their_only_genres: list[str] = []
    shared_tracks: list[NdSongOut] = []
    discover_tracks: list[NdSongOut] = []


class ProfilePrivacyOut(Schema):
    show_stats: bool
    show_playlists: bool
    show_online: bool


class UserProfileOut(Schema):
    id: int
    username: str
    role: UserRole
    is_admin: bool
    is_me: bool
    avatar_url: str | None = None
    banner_url: str | None = None
    bio: str | None = None
    online: bool = False
    last_seen_at: datetime | None = None
    last_seen_label: str = ""
    created_at: datetime
    show_stats: bool = True
    show_playlists: bool = True
    privacy: ProfilePrivacyOut | None = None
    quotas: QuotaSummaryOut | None = None
    stats: UserStatsSummaryOut | None = None
    playlists: list[PlaylistOut] = []
    compatibility: CompatibilityOut | None = None


class ProfileUpdateIn(Schema):
    bio: str | None = Field(default=None, max_length=280)
    show_stats: bool | None = None
    show_playlists: bool | None = None
    show_online: bool | None = None


class MapNodeOut(Schema):
    id: int
    username: str
    role: UserRole
    avatar_url: str | None = None
    online: bool = False
    x: float
    y: float
    has_taste: bool = True
    match_with_me: int | None = None
    top_genres: list[str] = []
    top_artists: list[str] = []


class MapEdgeOut(Schema):
    source: int
    target: int
    match_pct: int
    shared_artists: list[str] = []


class MapAnchorOut(Schema):
    label: str
    x: float
    y: float


class CommunityMapOut(Schema):
    me_id: int
    nodes: list[MapNodeOut] = []
    edges: list[MapEdgeOut] = []
    anchors: list[MapAnchorOut] = []


@router.get("/api/users", response_model=list[UserCardOut])
async def list_users(
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> list[UserCardOut]:
    """Community directory: all users with online status, roles, avatars, and taste match % with viewer."""
    users = list((await s.scalars(select(User).order_by(User.id))).all())
    tg_keys = await avatars.load_tg_photo_keys(s, [u.id for u in users])
    snap = await social.load_all_tastes(s)
    active = online_user_ids()

    pub_counts = dict((await s.execute(
        select(Playlist.user_id, func.count(Playlist.id))
        .where(Playlist.kind == playlists.USER, Playlist.is_public.is_(True))
        .group_by(Playlist.user_id)
    )).all())

    my_taste = snap.users.get(viewer.id)
    out: list[UserCardOut] = []
    for u in users:
        is_on, seen_at, label = social.online_status(u, viewer, active_ids=active)
        ut = snap.users.get(u.id)
        match_pct: int | None = None
        if u.id != viewer.id:
            raw, _, _, _ = social.raw_similarity(my_taste, ut)
            match_pct = social.score_pct_from_raw(raw)
        top_genres = [
            g for g, _ in sorted((ut.genre_weights if ut else {}).items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        ]
        can_show_stats = u.show_stats or u.id == viewer.id or viewer.is_admin
        out.append(UserCardOut(
            id=u.id,
            username=u.nd_username,
            role=effective_role(u),
            is_admin=u.is_admin,
            avatar_url=social.avatar_url(u, tg_keys.get(u.id)),
            bio=u.bio,
            online=is_on,
            last_seen_at=seen_at,
            last_seen_label=label,
            public_playlists_count=int(pub_counts.get(u.id, 0)) if (u.show_playlists or u.id == viewer.id) else 0,
            liked_count=len(ut.liked_tracks) if (ut and can_show_stats) else 0,
            plays_count=ut.plays_count if (ut and can_show_stats) else 0,
            match_pct=match_pct,
            top_genres=top_genres if can_show_stats else [],
        ))

    out.sort(key=lambda c: (
        not c.online,
        c.id != viewer.id,
        -(c.match_pct if c.match_pct is not None else -1),
        c.username.casefold(),
    ))
    return out


async def _build_profile(s: AsyncSession, target: User, viewer: User) -> UserProfileOut:
    is_me = target.id == viewer.id
    snap = await social.load_all_tastes(s)
    active = online_user_ids()
    is_on, seen_at, label = social.online_status(target, viewer, active_ids=active)
    ut = snap.users.get(target.id)
    photos = await spotify_photos(s)

    def artist_card(aid: int) -> SocialArtistOut:
        name = snap.artist_names.get(aid, f"#{aid}")
        return SocialArtistOut(id=aid, name=name, photo_url=photos.get(artist_name_key(name)))

    stats_out: UserStatsSummaryOut | None = None
    if target.show_stats or is_me or viewer.is_admin:
        top_aids = [
            aid for aid, _ in sorted((ut.artist_weights if ut else {}).items(), key=lambda kv: (-kv[1], kv[0]))[:8]
        ]
        top_genres = [
            g for g, _ in sorted((ut.genre_weights if ut else {}).items(), key=lambda kv: (-kv[1], kv[0]))[:6]
        ]
        stats_out = UserStatsSummaryOut(
            plays_count=ut.plays_count if ut else 0,
            hours_listened=round((ut.listened_ms if ut else 0) / 3_600_000.0, 1),
            liked_count=len(ut.liked_tracks) if ut else 0,
            top_artists=[artist_card(aid) for aid in top_aids],
            top_genres=top_genres,
        )

    pl_out: list[PlaylistOut] = []
    if is_me or target.show_playlists:
        q = select(Playlist).where(Playlist.user_id == target.id, Playlist.kind == playlists.USER)
        if not is_me:
            q = q.where(Playlist.is_public.is_(True))
        rows = list((await s.scalars(q.order_by(Playlist.position, Playlist.id))).all())
        saved_ids: set[int] = set()
        if not is_me and rows:
            saved_ids = set((await s.scalars(
                select(SavedPlaylist.playlist_id).where(
                    SavedPlaylist.user_id == viewer.id,
                    SavedPlaylist.playlist_id.in_([p.id for p in rows]),
                )
            )).all())
        pl_out = await playlist_outs(s, rows, viewer_id=viewer.id, saved_ids=saved_ids)

    compat_out: CompatibilityOut | None = None
    if not is_me:
        my_taste = snap.users.get(viewer.id)
        comp = social.compute_compatibility(my_taste, ut, snap.track_primary_artist)
        needed_tids = list(dict.fromkeys([*comp.shared_track_ids, *comp.discover_track_ids]))
        cards_map: dict[int, NdSongOut] = {}
        if needed_tids:
            tracks_rows = {
                t.id: t for t in (await s.scalars(
                    select(Track).where(Track.id.in_(needed_tids), Track.personal_only.is_(False))
                )).all()
            }
            ordered = [tracks_rows[tid] for tid in needed_tids if tid in tracks_rows]
            if ordered:
                drawn = await tracks_out(s, viewer, ordered)
                cards_map = {t.id: card for t, card in zip(ordered, drawn, strict=True)}
        compat_out = CompatibilityOut(
            score_pct=comp.score_pct,
            verdict=comp.verdict,
            artist_pct=comp.artist_pct,
            vibe_pct=comp.vibe_pct,
            track_pct=comp.track_pct,
            my_tracks_count=comp.my_tracks_count,
            their_tracks_count=comp.their_tracks_count,
            shared_tracks_count=comp.shared_tracks_count,
            shared_artists=[artist_card(aid) for aid in comp.shared_artist_ids],
            my_only_artists=[artist_card(aid) for aid in comp.my_only_artist_ids],
            their_only_artists=[artist_card(aid) for aid in comp.their_only_artist_ids],
            my_only_genres=comp.my_only_genres,
            shared_genres=comp.shared_genres,
            their_only_genres=comp.their_only_genres,
            shared_tracks=[cards_map[tid] for tid in comp.shared_track_ids if tid in cards_map],
            discover_tracks=[cards_map[tid] for tid in comp.discover_track_ids if tid in cards_map],
        )

    quotas_out = QuotaSummaryOut(**(await quotas.quota_summary(s, target))) if (is_me or viewer.is_admin) else None
    privacy_out = (
        ProfilePrivacyOut(
            show_stats=target.show_stats,
            show_playlists=target.show_playlists,
            show_online=target.show_online,
        )
        if (is_me or viewer.is_admin)
        else None
    )

    tg_key = await avatars.load_tg_photo_key(s, target.id)

    return UserProfileOut(
        id=target.id,
        username=target.nd_username,
        role=effective_role(target),
        is_admin=target.is_admin,
        is_me=is_me,
        avatar_url=social.avatar_url(target, tg_key),
        banner_url=social.banner_url(target),
        bio=target.bio,
        online=is_on,
        last_seen_at=seen_at,
        last_seen_label=label,
        created_at=target.created_at,
        show_stats=target.show_stats,
        show_playlists=target.show_playlists,
        privacy=privacy_out,
        quotas=quotas_out,
        stats=stats_out,
        playlists=pl_out,
        compatibility=compat_out,
    )


@router.get("/api/users/me", response_model=UserProfileOut)
async def get_my_profile(
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> UserProfileOut:
    return await _build_profile(s, viewer, viewer)


@router.get("/api/users/{user_id:int}", response_model=UserProfileOut)
async def get_user_profile(
    user_id: int,
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> UserProfileOut:
    target = await s.get(User, user_id)
    if target is None:
        raise HTTPException(404, "Пользователь не найден")
    return await _build_profile(s, target, viewer)


@router.put("/api/profile", response_model=UserProfileOut)
async def update_my_profile(
    body: ProfileUpdateIn,
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> UserProfileOut:
    if body.bio is not None:
        viewer.bio = body.bio.strip() or None
    if body.show_stats is not None:
        viewer.show_stats = body.show_stats
    if body.show_playlists is not None:
        viewer.show_playlists = body.show_playlists
    if body.show_online is not None:
        viewer.show_online = body.show_online
    await s.commit()
    return await _build_profile(s, viewer, viewer)


@router.put("/api/profile/avatar", response_model=UserProfileOut)
async def upload_avatar(
    file: UploadFile = File(...),
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> UserProfileOut:
    data = await file.read()
    if len(data) > social.IMAGE_MAX_BYTES:
        raise HTTPException(413, "Картинка слишком большая (максимум 10 МБ)")
    try:
        image = await asyncio.to_thread(social.prepare_avatar, data)
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise HTTPException(400, "Не удалось прочитать картинку — нужен JPEG, PNG или WebP") from e
    viewer.avatar_image = image
    viewer.avatar_key = uuid.uuid4().hex[:12]
    await s.commit()
    return await _build_profile(s, viewer, viewer)


@router.delete("/api/profile/avatar", response_model=OkOut)
async def delete_avatar(
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    viewer.avatar_image = None
    viewer.avatar_key = None
    await s.commit()
    return OkOut()


@router.put("/api/profile/banner", response_model=UserProfileOut)
async def upload_banner(
    file: UploadFile = File(...),
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> UserProfileOut:
    data = await file.read()
    if len(data) > social.IMAGE_MAX_BYTES:
        raise HTTPException(413, "Картинка слишком большая (максимум 10 МБ)")
    try:
        image = await asyncio.to_thread(social.prepare_banner, data)
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise HTTPException(400, "Не удалось прочитать картинку — нужен JPEG, PNG или WebP") from e
    viewer.banner_image = image
    viewer.banner_key = uuid.uuid4().hex[:12]
    await s.commit()
    return await _build_profile(s, viewer, viewer)


@router.delete("/api/profile/banner", response_model=OkOut)
async def delete_banner(
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    viewer.banner_image = None
    viewer.banner_key = None
    await s.commit()
    return OkOut()


@router.get("/api/users/{user_id:int}/avatar", response_class=Response)
async def get_user_avatar(
    user_id: int,
    _viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> Response:
    img = await avatars.resolve_avatar_bytes(s, user_id)
    if not img:
        raise HTTPException(404, "Аватар не задан")
    return Response(img, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.get("/api/users/{user_id:int}/banner", response_class=Response)
async def get_user_banner(
    user_id: int,
    _viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> Response:
    img = await avatars.resolve_banner_bytes(s, user_id)
    if not img:
        raise HTTPException(404, "Баннер не задан")
    return Response(img, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.get("/api/community/map", response_model=CommunityMapOut)
async def community_map(
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> CommunityMapOut:
    """2D taste map placing listeners closer when their musical taste matches."""
    users = list((await s.scalars(select(User).order_by(User.id))).all())
    tg_keys = await avatars.load_tg_photo_keys(s, [u.id for u in users])
    snap = await social.load_all_tastes(s)
    active = online_user_ids()
    my_taste = snap.users.get(viewer.id)

    with_taste = [u for u in users if (ut := snap.users.get(u.id)) is not None and len(ut.track_weights) >= 3]
    without_taste = [u for u in users if u not in with_taste]

    n = len(with_taste)
    sim_matrix = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    pair_pct: dict[tuple[int, int], int] = {}
    for i in range(n):
        for j in range(i + 1, n):
            ui, uj = with_taste[i], with_taste[j]
            raw, _, _, _ = social.raw_similarity(snap.users.get(ui.id), snap.users.get(uj.id))
            val = raw or 0.0
            sim_matrix[i][j] = sim_matrix[j][i] = val
            pct = social.score_pct_from_raw(raw) or 0
            pair_pct[(ui.id, uj.id)] = pct

    pts = social.mds_2d(sim_matrix)
    coords: dict[int, tuple[float, float]] = {with_taste[i].id: pts[i] for i in range(n)}

    # Place users with little/no taste data neatly on an outer arc so everyone is visible
    import math
    for idx, u in enumerate(without_taste):
        ang = -math.pi * 0.85 + (2.0 * math.pi * (idx + 0.5) / max(len(without_taste), 1))
        coords[u.id] = (round(0.82 * math.cos(ang), 4), round(0.82 * math.sin(ang), 4))

    nodes: list[MapNodeOut] = []
    for u in users:
        is_on, _, _ = social.online_status(u, viewer, active_ids=active)
        ut = snap.users.get(u.id)
        has_taste = ut is not None and len(ut.track_weights) >= 3
        match_me: int | None = None
        if u.id != viewer.id:
            raw_m, _, _, _ = social.raw_similarity(my_taste, ut)
            match_me = social.score_pct_from_raw(raw_m)
        x, y = coords[u.id]
        top_genres = [
            g for g, _ in sorted((ut.genre_weights if ut else {}).items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        ]
        top_artists = [
            snap.artist_names[aid]
            for aid, _ in sorted((ut.artist_weights if ut else {}).items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            if aid in snap.artist_names
        ]
        nodes.append(MapNodeOut(
            id=u.id,
            username=u.nd_username,
            role=effective_role(u),
            avatar_url=social.avatar_url(u, tg_keys.get(u.id)),
            online=is_on,
            x=x,
            y=y,
            has_taste=has_taste,
            match_with_me=match_me,
            top_genres=top_genres,
            top_artists=top_artists,
        ))

    # Build top edges (keep pairs >= 25%, cap to top 3 strongest edges per user so the map stays crisp)
    per_user_edges: dict[int, list[tuple[int, int, int]]] = {}
    for (a_id, b_id), pct in pair_pct.items():
        if pct < 25:
            continue
        per_user_edges.setdefault(a_id, []).append((pct, a_id, b_id))
        per_user_edges.setdefault(b_id, []).append((pct, a_id, b_id))

    selected_pairs: set[tuple[int, int]] = set()
    for uid_edges in per_user_edges.values():
        uid_edges.sort(key=lambda x: -x[0])
        for _pct, a_id, b_id in uid_edges[:3]:
            selected_pairs.add((a_id, b_id))

    edges: list[MapEdgeOut] = []
    for a_id, b_id in sorted(selected_pairs):
        ta, tb = snap.users.get(a_id), snap.users.get(b_id)
        shared_a: list[str] = []
        if ta and tb:
            common = [
                (aid, (ta.artist_weights[aid] * tb.artist_weights[aid]))
                for aid in ta.artist_weights.keys() & tb.artist_weights.keys()
            ]
            common.sort(key=lambda x: -x[1])
            shared_a = [snap.artist_names[aid] for aid, _ in common[:3] if aid in snap.artist_names]
        edges.append(MapEdgeOut(
            source=a_id,
            target=b_id,
            match_pct=pair_pct[(a_id, b_id)],
            shared_artists=shared_a,
        ))

    active_coords = {u.id: coords[u.id] for u in with_taste}
    anchors = [
        MapAnchorOut(label=label, x=ax, y=ay)
        for label, ax, ay in social.genre_anchors_for_map(active_coords, snap.users)
    ]

    return CommunityMapOut(me_id=viewer.id, nodes=nodes, edges=edges, anchors=anchors)
