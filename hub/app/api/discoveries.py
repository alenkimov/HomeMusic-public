"""«Открытия недели» (app/mixes/discover.py): an issue built now — the issues themselves are «Для вас» (`for_you.py`)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas.common import OkOut
from app.auth import current_user
from app.db import get_session
from app.jobs.queue import notify
from app.mixes import discover
from app.models.accounts import User

router = APIRouter(prefix="/api/discoveries", tags=["discoveries"])


@router.post("/build")
async def build(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    """Build this week's issue now (anew, if the week has one)."""
    queued = await discover.enqueue_build(s, user.id)
    await s.commit()
    if queued:
        notify()
    return OkOut()
