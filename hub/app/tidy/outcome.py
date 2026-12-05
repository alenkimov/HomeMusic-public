"""How doing a proposal ends: the subject changed under it (`Changed`), it is no longer for the autopilot
(`NeedsReview`), and what has to follow once it is committed (`After`)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.queue import enqueue
from app.jobs.scan_schedule import enqueue_scan
from app.models.accounts import User
from app.playlists_mirror import enqueue_mirror


class Changed(ValueError):
    """The subject is not what the proposal is about any more (somebody changed it, or it is gone)."""


class NeedsReview(ValueError):
    """An open proposal no longer qualifies for automatic application."""


@dataclass
class After:
    """What has to follow a change once it is committed: the library written in an artist's name, a scan of the
    files for Navidrome, the playlists mirrored."""

    rewrite: set[int]
    scan: bool = False
    playlists: set[int] | None = None

    async def queue(self, s: AsyncSession, user: User | None) -> None:
        for artist_id in sorted(self.rewrite):
            await enqueue(s, "artist_rewrite", {"artist_id": artist_id, "user_id": user.id if user else None})
        for playlist_id in sorted(self.playlists or ()):
            await enqueue_mirror(s, playlist_id)
        if self.scan:
            await enqueue_scan(s)
