"""2D Community Taste Map projection (Jacobi MDS, genre anchors, edge pruning, and node assembly)."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app import avatars, social
from app.models.accounts import User, UserRole
from app.permissions import effective_role
from app.playback_devices import online_user_ids


@dataclass(frozen=True, slots=True)
class CommunityMapNode:
    id: int
    username: str
    role: UserRole
    avatar_url: str | None
    online: bool
    x: float
    y: float
    has_taste: bool
    match_with_me: int | None
    top_genres: list[str]
    top_artists: list[str]


@dataclass(frozen=True, slots=True)
class CommunityMapEdge:
    source: int
    target: int
    match_pct: int
    shared_artists: list[str]


@dataclass(frozen=True, slots=True)
class CommunityMapAnchor:
    label: str
    x: float
    y: float


@dataclass(frozen=True, slots=True)
class CommunityMapData:
    me_id: int
    nodes: list[CommunityMapNode]
    edges: list[CommunityMapEdge]
    anchors: list[CommunityMapAnchor]


def _jacobi_eigen_top2(mat: list[list[float]]) -> list[tuple[float, list[float]]]:
    """Deterministic Jacobi symmetric eigensolver returning top 2 `(eigenvalue, eigenvector)` pairs."""
    n = len(mat)
    a = [row[:] for row in mat]
    v = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    max_sweeps = min(40, max(12, n * 3))
    for _ in range(max_sweeps):
        max_val = 0.0
        p, q = 0, 1
        for i in range(n):
            for j in range(i + 1, n):
                val = abs(a[i][j])
                if val > max_val:
                    max_val = val
                    p, q = i, j
        if max_val < 1e-9:
            break
        app, aqq, apq = a[p][p], a[q][q], a[p][q]
        tau = (aqq - app) / (2.0 * apq)
        t = (1.0 if tau >= 0 else -1.0) / (abs(tau) + math.sqrt(1.0 + tau * tau))
        c = 1.0 / math.sqrt(1.0 + t * t)
        s = t * c
        a[p][p] = app - t * apq
        a[q][q] = aqq + t * apq
        a[p][q] = a[q][p] = 0.0
        for r in range(n):
            if r != p and r != q:
                arp, arq = a[r][p], a[r][q]
                a[r][p] = a[p][r] = c * arp - s * arq
                a[r][q] = a[q][r] = s * arp + c * arq
        for r in range(n):
            vrp, vrq = v[r][p], v[r][q]
            v[r][p] = c * vrp - s * vrq
            v[r][q] = s * vrp + c * vrq

    pairs = [(a[i][i], [v[r][i] for r in range(n)]) for i in range(n)]
    pairs.sort(key=lambda item: -item[0])
    # Fix sign deterministically so layout doesn't flip between refreshes
    out: list[tuple[float, list[float]]] = []
    for eig, vec in pairs[:2]:
        for x in vec:
            if abs(x) > 1e-6:
                if x < 0:
                    vec = [-u for u in vec]
                break
        out.append((eig, vec))
    return out


def mds_2d(sim_matrix: list[list[float]]) -> list[tuple[float, float]]:
    """Project an N×N similarity matrix into deterministic 2D coordinates in `[-0.75, 0.75]^2`."""
    n = len(sim_matrix)
    if n == 0:
        return []
    if n == 1:
        return [(0.0, 0.0)]
    if n == 2:
        dist = max(0.22, min(0.72, 0.72 * (1.0 - sim_matrix[0][1])))
        return [(-dist / 2.0, 0.0), (dist / 2.0, 0.0)]

    # D^2_ij = 2 * (1 - S_ij)
    d2 = [[0.0 if i == j else max(0.0, 2.0 * (1.0 - sim_matrix[i][j])) for j in range(n)] for i in range(n)]
    row_mean = [sum(row) / n for row in d2]
    total_mean = sum(row_mean) / n
    b = [
        [-0.5 * (d2[i][j] - row_mean[i] - row_mean[j] + total_mean) for j in range(n)]
        for i in range(n)
    ]

    top2 = _jacobi_eigen_top2(b)
    l0 = max(top2[0][0], 0.0)
    l1 = max(top2[1][0], 0.0) if len(top2) > 1 else 0.0
    v0 = top2[0][1]
    v1 = top2[1][1] if len(top2) > 1 else [0.0] * n

    pts: list[list[float]] = [[v0[i] * math.sqrt(l0), v1[i] * math.sqrt(l1)] for i in range(n)]
    max_r = max((math.hypot(x, y) for x, y in pts), default=0.0)
    if max_r > 1e-6:
        scale = 0.70 / max_r
        for p in pts:
            p[0] *= scale
            p[1] *= scale
    else:
        for i, p in enumerate(pts):
            ang = 2.0 * math.pi * i / n
            p[0] = 0.45 * math.cos(ang)
            p[1] = 0.45 * math.sin(ang)

    # Gentle deterministic anti-overlap repulsion so avatars never stack on top of each other
    min_dist = 0.17
    for _ in range(18):
        moved = False
        for i in range(n):
            for j in range(i + 1, n):
                dx = pts[j][0] - pts[i][0]
                dy = pts[j][1] - pts[i][1]
                d = math.hypot(dx, dy)
                if d < min_dist:
                    if d < 1e-6:
                        ang = (i * 2.39996 + j * 1.1) % (2.0 * math.pi)
                        dx, dy, d = math.cos(ang), math.sin(ang), 1.0
                    push = (min_dist - d) * 0.52
                    ux, uy = dx / d, dy / d
                    pts[i][0] -= ux * push
                    pts[i][1] -= uy * push
                    pts[j][0] += ux * push
                    pts[j][1] += uy * push
                    moved = True
        if not moved:
            break

    max_r = max((math.hypot(x, y) for x, y in pts), default=0.0)
    if max_r > 0.76:
        s_cl = 0.76 / max_r
        for p in pts:
            p[0] *= s_cl
            p[1] *= s_cl

    return [(round(p[0], 4), round(p[1], 4)) for p in pts]


def genre_anchors_for_map(
    coords: dict[int, tuple[float, float]],
    tastes: dict[int, social.UserTaste],
    *,
    limit: int = 8,
) -> list[tuple[str, float, float]]:
    """Place top community genre labels around the perimeter circle at the weighted mean angle of their listeners."""
    genre_totals: dict[str, float] = defaultdict(float)
    genre_vec: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])

    for uid, (x, y) in coords.items():
        u = tastes.get(uid)
        if not u or not u.genre_weights:
            continue
        r = math.hypot(x, y)
        ux, uy = (x / r, y / r) if r > 1e-4 else (1.0, 0.0)
        total_g = sum(u.genre_weights.values()) or 1.0
        for gname, w in u.genre_weights.items():
            share = w / total_g
            genre_totals[gname] += share
            genre_vec[gname][0] += ux * share
            genre_vec[gname][1] += uy * share

    top_genres = sorted(genre_totals.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    placed: list[tuple[str, float]] = []
    for gname, _tot in top_genres:
        vx, vy = genre_vec[gname]
        ang = math.atan2(vy, vx) if math.hypot(vx, vy) > 1e-5 else 0.0
        placed.append((gname, ang))

    # Spread angles slightly so labels don't collide around the circle
    placed.sort(key=lambda item: item[1])
    if len(placed) >= 2:
        min_gap = (2.0 * math.pi) / max(len(placed) + 2, 8)
        angles = [a for _, a in placed]
        for _ in range(8):
            for i in range(len(angles)):
                nxt = (i + 1) % len(angles)
                diff = angles[nxt] - angles[i]
                if nxt == 0:
                    diff += 2.0 * math.pi
                if diff < min_gap:
                    shift = (min_gap - diff) * 0.5
                    angles[i] -= shift
                    angles[nxt] += shift
        placed = [(placed[i][0], angles[i]) for i in range(len(placed))]

    return [(name, round(0.92 * math.cos(ang), 4), round(0.92 * math.sin(ang), 4)) for name, ang in placed]


async def build_community_map(s: AsyncSession, viewer: User) -> CommunityMapData:
    """Compute the 2D taste similarity map (MDS coordinates, top-3 edges per user, genre anchors)."""
    users = await social.all_users(s)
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
            pair_pct[(ui.id, uj.id)] = social.score_pct_from_raw(raw) or 0

    pts = mds_2d(sim_matrix)
    coords: dict[int, tuple[float, float]] = {with_taste[i].id: pts[i] for i in range(n)}

    # Place users with little/no taste data neatly on an outer arc so everyone is visible
    for idx, u in enumerate(without_taste):
        ang = -math.pi * 0.85 + (2.0 * math.pi * (idx + 0.5) / max(len(without_taste), 1))
        coords[u.id] = (round(0.82 * math.cos(ang), 4), round(0.82 * math.sin(ang), 4))

    nodes: list[CommunityMapNode] = []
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
        nodes.append(CommunityMapNode(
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

    edges: list[CommunityMapEdge] = []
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
        edges.append(CommunityMapEdge(
            source=a_id,
            target=b_id,
            match_pct=pair_pct[(a_id, b_id)],
            shared_artists=shared_a,
        ))

    active_coords = {u.id: coords[u.id] for u in with_taste}
    anchors = [
        CommunityMapAnchor(label=label, x=ax, y=ay)
        for label, ax, ay in genre_anchors_for_map(active_coords, snap.users)
    ]
    return CommunityMapData(me_id=viewer.id, nodes=nodes, edges=edges, anchors=anchors)
