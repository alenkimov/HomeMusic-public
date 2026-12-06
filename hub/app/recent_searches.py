"""«Недавнее» of the search: the results a user opened and the queries they asked with Enter, the latest first; a
thing found again moves up, it is not listed twice."""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounts import RecentKind, SearchHistory
from app.models.base import utcnow

HISTORY_KEPT = 300


def _latest(user_id: int):
    return select(SearchHistory).where(SearchHistory.user_id == user_id).order_by(
        SearchHistory.searched_at.desc(), SearchHistory.key
    )


async def recent(s: AsyncSession, user_id: int, limit: int) -> list[SearchHistory]:
    return list((await s.execute(_latest(user_id).limit(limit))).scalars())


async def _lock(s: AsyncSession, user_id: int) -> None:
    await s.execute(select(func.pg_advisory_xact_lock(7013424, user_id)))


async def remember(s: AsyncSession, user_id: int, *, kind: RecentKind, title: str, subtitle: str | None, ref: str | None,
                   cover_url: str | None, link: str | None) -> None:
    """A result opened, or a query asked for: to the top (once), and only the latest `HISTORY_KEPT` are kept."""
    key = f"q:{title.casefold()}" if kind == "query" else f"{kind}:{ref}"
    await _lock(s, user_id)
    stmt = insert(SearchHistory).values(
        user_id=user_id, key=key, kind=kind, title=title, subtitle=subtitle or None, ref=ref,
        cover_url=cover_url, link=link, searched_at=utcnow()
    )
    await s.execute(stmt.on_conflict_do_update(
        index_elements=[SearchHistory.user_id, SearchHistory.key],
        set_={c: stmt.excluded[c] for c in ("kind", "title", "subtitle", "ref", "cover_url", "link", "searched_at")},
    ))
    keep = _latest(user_id).limit(HISTORY_KEPT).with_only_columns(SearchHistory.key)
    await s.execute(delete(SearchHistory).where(
        SearchHistory.user_id == user_id, SearchHistory.key.not_in(keep)
    ))


async def forget(s: AsyncSession, user_id: int, key: str | None) -> None:
    """All of «Недавнее», or the one line `key`."""
    await _lock(s, user_id)
    gone = delete(SearchHistory).where(SearchHistory.user_id == user_id)
    await s.execute(gone if key is None else gone.where(SearchHistory.key == key))
