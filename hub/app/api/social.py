"""Social API: users directory, profiles, avatars/banners, taste compatibility (Euler/Venn), and Community Map."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from PIL import Image
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import avatars, quotas, social, social_map
from app.api.playlists import _outs as playlist_outs
from app.api.schemas.admin import QuotaSummaryOut
from app.api.schemas.common import OkOut
from app.api.schemas.playlists import PlaylistOut
from app.auth import current_user, invalidate_auth_cache
from app.db import get_session
from app.library.artists import key as artist_name_key
from app.library.cards import tracks_out
from app.library.looks import spotify_photos
from app.library.schemas import NdSongOut
from app.models.accounts import User, UserRole
from app.permissions import effective_role
from app.playback_devices import online_user_ids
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
    users = await social.all_users(s)
    tg_keys = await avatars.load_tg_photo_keys(s, [u.id for u in users])
    snap = await social.load_all_tastes(s)
    active = online_user_ids()

    pub_counts = await social.public_playlist_counts(s)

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
        rows, saved_ids = await social.profile_playlists(s, target.id, viewer.id)
        pl_out = await playlist_outs(s, rows, viewer_id=viewer.id, saved_ids=saved_ids)

    compat_out: CompatibilityOut | None = None
    if not is_me:
        my_taste = snap.users.get(viewer.id)
        comp = social.compute_compatibility(my_taste, ut, snap.track_primary_artist)
        needed_tids = list(dict.fromkeys([*comp.shared_track_ids, *comp.discover_track_ids]))
        cards_map: dict[int, NdSongOut] = {}
        if needed_tids:
            tracks_rows = await social.public_tracks_map(s, needed_tids)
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
    invalidate_auth_cache(user_id=viewer.id)
    return await _build_profile(s, viewer, viewer)


async def _upload_profile_image(
    file: UploadFile,
    viewer: User,
    s: AsyncSession,
    *,
    kind: Literal["avatar", "banner"],
) -> UserProfileOut:
    data = await file.read(social.IMAGE_MAX_BYTES + 1)
    if len(data) > social.IMAGE_MAX_BYTES:
        raise HTTPException(413, "Картинка слишком большая (максимум 10 МБ)")
    prep = social.prepare_avatar if kind == "avatar" else social.prepare_banner
    try:
        image = await asyncio.to_thread(prep, data)
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise HTTPException(400, "Не удалось прочитать картинку — нужен JPEG, PNG или WebP") from e
    key = uuid.uuid4().hex[:12]
    if kind == "avatar":
        viewer.avatar_image, viewer.avatar_key = image, key
    else:
        viewer.banner_image, viewer.banner_key = image, key
    await s.commit()
    invalidate_auth_cache(user_id=viewer.id)
    return await _build_profile(s, viewer, viewer)


async def _delete_profile_image(
    viewer: User,
    s: AsyncSession,
    *,
    kind: Literal["avatar", "banner"],
) -> OkOut:
    if kind == "avatar":
        viewer.avatar_image = viewer.avatar_key = None
    else:
        viewer.banner_image = viewer.banner_key = None
    await s.commit()
    invalidate_auth_cache(user_id=viewer.id)
    return OkOut()


@router.put("/api/profile/avatar", response_model=UserProfileOut)
async def upload_avatar(
    file: UploadFile = File(...),
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> UserProfileOut:
    return await _upload_profile_image(file, viewer, s, kind="avatar")


@router.delete("/api/profile/avatar", response_model=OkOut)
async def delete_avatar(
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    return await _delete_profile_image(viewer, s, kind="avatar")


@router.put("/api/profile/banner", response_model=UserProfileOut)
async def upload_banner(
    file: UploadFile = File(...),
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> UserProfileOut:
    return await _upload_profile_image(file, viewer, s, kind="banner")


@router.delete("/api/profile/banner", response_model=OkOut)
async def delete_banner(
    viewer: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    return await _delete_profile_image(viewer, s, kind="banner")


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
    data = await social_map.build_community_map(s, viewer)
    return CommunityMapOut(
        me_id=data.me_id,
        nodes=[
            MapNodeOut(
                id=n.id, username=n.username, role=n.role, avatar_url=n.avatar_url, online=n.online,
                x=n.x, y=n.y, has_taste=n.has_taste, match_with_me=n.match_with_me,
                top_genres=n.top_genres, top_artists=n.top_artists,
            )
            for n in data.nodes
        ],
        edges=[
            MapEdgeOut(source=e.source, target=e.target, match_pct=e.match_pct, shared_artists=e.shared_artists)
            for e in data.edges
        ],
        anchors=[MapAnchorOut(label=a.label, x=a.x, y=a.y) for a in data.anchors],
    )
