"""Files uploaded by the user, waiting in the staging area (`staging_dir/uploads/<user>`) until they are taken into
the library or thrown away."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.accounts import User
from app.models.downloads import Upload


def staging(user_id: int | None = None) -> Path:
    """Where uploads wait: all of them, or the user's."""
    root = get_settings().staging_dir / "uploads"
    return root if user_id is None else root / str(user_id)


def purge_stale(days: int = 7) -> int:
    """Remove staged upload files never committed (called by the daily housekeeping)."""
    root = staging()
    if not root.is_dir():
        return 0
    cutoff = time.time() - days * 86400
    n = 0
    for p in root.rglob("*"):
        if p.is_file() and p.stat().st_mtime < cutoff:
            p.unlink(missing_ok=True)
            n += 1
    shutil.rmtree(root / "_tmp", ignore_errors=True)
    return n


async def of_user(s: AsyncSession, user: User, status: str | None) -> list[Upload]:
    """The user's uploads (with this status, if one is given), in the order they came."""
    q = select(Upload).where(Upload.user_id == user.id)
    if status:
        q = q.where(Upload.status == status)
    return list((await s.execute(q.order_by(Upload.id).limit(5000))).scalars())


async def chroma(s: AsyncSession, u: Upload) -> bytes | None:
    """The upload's acoustic fingerprint, read alone (it is not loaded with its row)."""
    return (await s.execute(select(Upload.chroma).where(Upload.id == u.id))).scalar_one_or_none()
