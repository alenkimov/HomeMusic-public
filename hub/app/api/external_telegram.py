"""Worker-side router for `POST /api/ext/v1/social/send-track`.

Mounted directly on `hub-worker` (`app.api.main_worker`) and `app.main` (dev/tests/OpenAPI), while
`app.api.main_api` proxies this path via `app.api.telegram_proxy` so `aiogram` stays out of the API container.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app import external_telegram
from app.auth import ext_bot_user
from app.db import get_session
from app.models.accounts import User

router = APIRouter(prefix="/api/ext/v1", tags=["external"])


@router.post("/social/send-track", response_model=external_telegram.ExtSendTrackOut)
async def ext_send_track(
    request: Request,
    body: external_telegram.ExtSendTrackIn,
    user: User = Depends(ext_bot_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> external_telegram.ExtSendTrackOut:
    """Delegate single-track Telegram audio delivery to the Hub's shared bot (or return clean fallback reason)."""
    is_pat = bool(getattr(request.state, "is_pat", False))
    return await external_telegram.send_track_via_bot(s, user, body, is_pat=is_pat)
