"""Proposals about a transfer's probable match, to look over."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.imports import review as import_review
from app.models.accounts import User
from app.models.imports import ImportItem
from app.models.tidy import TidyProposal
from app.tidy.outcome import After, Changed


async def import_now(s: AsyncSession, p: TidyProposal) -> dict[str, Any] | None:
    """The song of a listener's transfer (a playlist, the likes of Spotify, Yandex, VK) was matched with this track
    probably, not surely: still so, and not looked over."""
    item_id = int(p.was_json.get("item") or 0)
    row = (await s.execute(import_review.pending().where(ImportItem.id == item_id))).first()
    if row is None or row[0].track_id != p.subject_id:
        return None
    return {"item": item_id, "probable": True}


async def import_apply(s: AsyncSession, user: User, p: TidyProposal, after: After, skip: frozenset[str]) -> dict[str, Any]:
    """«Совпадает»: the match is the song — for every transfer of the listener that has it from the same service."""
    marked = await import_review.acknowledge(s, p.user_id or user.id, int(p.was_json["item"]), track_id=p.subject_id)
    if not marked:
        raise Changed("Это совпадение уже проверили")
    return {"items": marked}


async def import_revert(s: AsyncSession, user: User, p: TidyProposal, after: After) -> None:
    await import_review.unacknowledge(s, [int(i) for i in (p.undo_json or {}).get("items") or []])
