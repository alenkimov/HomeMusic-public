"""Songs placed in the sound space of a listener's taste by the embedder (`/v2/project`): their coordinates and
their cosines to the taste's facets."""

from __future__ import annotations

import asyncio

from app.mixes import embedder
from app.mixes.taste import Profile
from app.mixes.taste_math import V2Profile
from app.mixes.taste_select import prepare

PROJECT_TIMEOUT_S = 12


async def project(p: V2Profile, keys: list[str], *, basis: str = "global",
                  fit_keys: list[str] | None = None) -> tuple[embedder.GeometryProjection | None, str | None]:
    """`/v2/project` of `keys` against the profile's facets. The profile's geometry must be prepared; an expired space
    is rebuilt once (`/v2/profile`), then the answer is (None, reason)."""
    for attempt in range(2):
        if p.geometry is None:
            return None, "down"
        try:
            async with embedder.EmbedderClient() as client:
                return await asyncio.wait_for(client.project_v2(keys, p.geometry, basis=basis, fit_keys=fit_keys),
                                              PROJECT_TIMEOUT_S), None
        except embedder.EmbedderSpaceExpired:
            if attempt:
                return None, "stale_space"
            await prepare(p)
        except embedder.EmbedderDown:
            return None, "down"
        except TimeoutError:
            return None, "timeout"
    return None, "down"


async def track_facet_cos(p: Profile, key: str) -> dict[str, float] | None:
    """The cosine of one track to every facet of the profile (facet id -> cos), or None without sound or a v2 profile."""
    if not isinstance(p, V2Profile) or p.geometry is None or not p.geometry.facets:
        return None
    result, _ = await project(p, [key])
    got = result.facet_cos.get(key) if result else None
    return dict(zip((f.id for f in p.geometry.facets), got, strict=True)) if got else None
