"""Persistent 7-day journal of tracks shared to Telegram group chats (`TelegramRecentShare`).

Used by both single-track and collection Telegram delivery (`hub` API and `hub-worker` deferred sends)
and read via `GET /api/ext/v1/social/recent-shares` so external bots in the same group can react.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import has_engine, session_scope
from app.models.accounts import User
from app.models.integrations import TelegramRecentShare
from app.permissions import effective_role
from app.schema import Schema

RECENT_SHARES_RETENTION = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class SharedTrackEntry:
    ref: str
    artist: str
    title: str
    open_url: str | None = None


class ExtRecentShareItemOut(Schema):
    shared_at: datetime
    chat_id: str
    sender_telegram_id: str | None = None
    sender_username: str | None = None
    ref: str
    artist: str
    title: str
    open_url: str | None = None


class ExtRecentSharesOut(Schema):
    chat_id: str
    since_minutes: int
    items: list[ExtRecentShareItemOut] = []


def is_group_chat_id(target_chat_id: str, sender_telegram_id: str | None = None) -> bool:
    cleaned = target_chat_id.strip()
    if not cleaned:
        return False
    if sender_telegram_id and cleaned == sender_telegram_id.strip():
        return False
    return cleaned.startswith("-") and cleaned[1:].isdigit()


async def record_recent_shares(
    *,
    target_chat_id: str,
    sender_telegram_id: str | None,
    sender_username: str | None,
    anonymous: bool,
    entries: Sequence[SharedTrackEntry],
) -> None:
    """Persist group-chat share entries in an isolated session and prune rows older than 7 days."""
    if not entries or not has_engine() or not is_group_chat_id(target_chat_id, sender_telegram_id):
        return
    now_aware = datetime.now(UTC)
    cutoff = now_aware - RECENT_SHARES_RETENTION
    recorded_tg_id = None if anonymous else (sender_telegram_id.strip()[:32] if sender_telegram_id else None)
    recorded_uname = None if anonymous else (sender_username.strip()[:128] if sender_username else None)
    chat_str = target_chat_id.strip()[:32]

    async with session_scope() as s:
        await s.execute(delete(TelegramRecentShare).where(TelegramRecentShare.shared_at < cutoff))
        for entry in entries:
            s.add(
                TelegramRecentShare(
                    shared_at=now_aware,
                    chat_id=chat_str,
                    sender_telegram_id=recorded_tg_id,
                    sender_username=recorded_uname,
                    ref=entry.ref[:255],
                    artist=entry.artist[:512],
                    title=entry.title[:512],
                    open_url=entry.open_url[:1024] if entry.open_url else None,
                )
            )
        await s.commit()


async def list_recent_shares(
    s: AsyncSession,
    viewer: User,
    *,
    chat_id: str,
    since_minutes: int = 60,
    limit: int = 50,
) -> ExtRecentSharesOut:
    if not (viewer.is_admin or effective_role(viewer) == "admin"):
        raise HTTPException(403, "Журнал общих отправок в чаты доступен только администратору сервера")
    cleaned_chat = chat_id.strip()
    if not cleaned_chat.startswith("-") or not cleaned_chat[1:].isdigit():
        raise HTTPException(400, "Укажите числовой chat_id группового чата (например, -1001234567890)")

    cutoff = datetime.now(UTC) - timedelta(minutes=since_minutes)
    rows = (
        await s.scalars(
            select(TelegramRecentShare)
            .where(TelegramRecentShare.chat_id == cleaned_chat, TelegramRecentShare.shared_at >= cutoff)
            .order_by(TelegramRecentShare.shared_at.desc(), TelegramRecentShare.id.desc())
            .limit(limit)
        )
    ).all()
    return ExtRecentSharesOut(
        chat_id=cleaned_chat,
        since_minutes=since_minutes,
        items=[
            ExtRecentShareItemOut(
                shared_at=r.shared_at,
                chat_id=r.chat_id,
                sender_telegram_id=r.sender_telegram_id,
                sender_username=r.sender_username,
                ref=r.ref,
                artist=r.artist,
                title=r.title,
                open_url=r.open_url,
            )
            for r in rows
        ],
    )
