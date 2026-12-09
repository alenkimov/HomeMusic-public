"""Unified transactional audit log for tracks, albums, and artists (`library_events`).

Every mutation — manual edits, Tidy rules/AI, GPU audio analysis, file/trash lifecycle, merges, version links,
lyrics upgrades, tag updates, and library imports — writes a `LibraryEvent` inside the same database transaction.

Callers set the current actor/reason once at the entry boundary with `as_actor(...)` (stored in a `ContextVar`,
just like `app.outbound.purpose`), so domain functions simply call `audit.record(...)` or `audit.record_edit(...)`
without threading actor arguments through every helper.
"""

from __future__ import annotations

import contextvars
import uuid
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.library.artwork import album_cover_url, track_cover_url
from app.models.artists import Artist
from app.models.base import utcnow
from app.models.library import ActorKind, Album, EntityType, EventCategory, LibraryEvent, Track
from app.models.tidy import TidyProposal


@dataclass(frozen=True)
class ActorContext:
    kind: ActorKind
    user_id: int | None = None
    label: str | None = None
    reason: str | None = None
    via: str | None = None
    ref_type: str | None = None
    ref_id: int | None = None
    batch_id: str | None = None


_actor_var: contextvars.ContextVar[ActorContext | None] = contextvars.ContextVar("audit_actor", default=None)


@contextmanager
def as_actor(
    kind: ActorKind,
    *,
    user_id: int | None = None,
    label: str | None = None,
    reason: str | None = None,
    via: str | None = None,
    ref_type: str | None = None,
    ref_id: int | None = None,
    batch_id: str | None = None,
) -> Generator[ActorContext]:
    """Bind the actor and context for all `audit.record*` calls inside this block."""
    ctx = ActorContext(
        kind=kind,
        user_id=user_id,
        label=label[:80] if label else None,
        reason=reason,
        via=via,
        ref_type=ref_type,
        ref_id=ref_id,
        batch_id=batch_id,
    )
    tok = _actor_var.set(ctx)
    try:
        yield ctx
    finally:
        _actor_var.reset(tok)


def current_actor() -> ActorContext | None:
    return _actor_var.get()


def new_batch_id() -> str:
    return str(uuid.uuid4())


def classify_changes(entity_type: EntityType, changes: Mapping[str, object]) -> tuple[EventCategory, str]:
    """Infer `(category, kind)` from a legacy `{field: [was, became]}` diff dictionary."""
    keys = set(changes)
    if "merged" in keys:
        return "merge", f"{entity_type}.merged"
    if keys & {"cover", "photo", "banner"}:
        if "photo" in keys:
            return "cover", "photo.changed"
        if "banner" in keys:
            return "cover", "banner.changed"
        return "cover", "cover.changed"
    if "album_id" in keys:
        return "link", "album.assigned"
    if "version_of" in keys:
        return "link", "version.linked"
    if "different_song_from" in keys:
        return "link", "version.unlinked"
    if "version_label" in keys:
        return "link", "version.labeled"
    if keys & {"tags", "tags_added", "tags_removed"}:
        return "tags", "tags.updated"
    if "main" in keys and entity_type == "artist":
        return "meta", "artist.renamed"
    if "name" in keys and entity_type == "artist":
        return "meta", "artist.alias_added"
    return "meta", "meta.edited"


def record(
    s: AsyncSession,
    entity_type: EntityType,
    entity_id: int,
    *,
    category: EventCategory,
    kind: str,
    diff: dict[str, object] | None = None,
    meta: dict[str, object] | None = None,
    reason: str | None = None,
    actor_kind: ActorKind | None = None,
    actor_user_id: int | None = None,
    actor_label: str | None = None,
    ref_type: str | None = None,
    ref_id: int | None = None,
    batch_id: str | None = None,
    file_id: int | None = None,
    trash_path: str | None = None,
    star_from: str | None = None,
    download_item_id: int | None = None,
    at: datetime | None = None,
) -> LibraryEvent:
    """Append a `LibraryEvent` to `s` (committed atomically with the caller's transaction)."""
    ctx = _actor_var.get()
    resolved_kind: str
    resolved_user: int | None
    resolved_label: str | None

    if actor_kind is not None:
        resolved_kind = actor_kind
        resolved_user = actor_user_id
        resolved_label = actor_label
    elif ctx is not None:
        resolved_kind = ctx.kind
        resolved_user = ctx.user_id if ctx.user_id is not None else actor_user_id
        resolved_label = actor_label or ctx.label
    elif actor_user_id is not None:
        resolved_kind = "user"
        resolved_user = actor_user_id
        resolved_label = actor_label
    else:
        resolved_kind = "system"
        resolved_user = None
        resolved_label = actor_label

    resolved_meta: dict[str, object] = dict(meta or {})
    if ctx is not None and ctx.via and "via" not in resolved_meta:
        resolved_meta["via"] = ctx.via

    event = LibraryEvent(
        entity_type=entity_type,
        entity_id=entity_id,
        at=at or utcnow(),
        category=category,
        kind=kind[:32],
        actor_kind=resolved_kind,
        actor_user_id=resolved_user,
        actor_label=resolved_label[:80] if resolved_label else None,
        reason=reason if reason is not None else (ctx.reason if ctx is not None else None),
        diff_json=dict(diff or {}),
        meta_json=resolved_meta,
        ref_type=ref_type if ref_type is not None else (ctx.ref_type if ctx is not None else None),
        ref_id=ref_id if ref_id is not None else (ctx.ref_id if ctx is not None else None),
        batch_id=batch_id if batch_id is not None else (ctx.batch_id if ctx is not None else None),
        file_id=file_id,
        trash_path=trash_path,
        star_from=star_from,
        download_item_id=download_item_id,
    )
    s.add(event)
    return event


def record_edit(
    s: AsyncSession,
    entity_type: EntityType,
    entity_id: int,
    changes: Mapping[str, object],
    *,
    user_id: int | None = None,
    reason: str | None = None,
    meta: dict[str, object] | None = None,
) -> LibraryEvent | None:
    """Record a field-level diff (replaces legacy `Edit(...)` rows)."""
    if not changes:
        return None
    category, kind = classify_changes(entity_type, changes)
    return record(
        s,
        entity_type,
        entity_id,
        category=category,
        kind=kind,
        diff=dict(changes),
        meta=meta,
        reason=reason,
        actor_user_id=user_id,
    )


def record_birth(
    s: AsyncSession,
    entity_type: EntityType,
    entity_id: int,
    *,
    actor_kind: ActorKind | None = None,
    actor_user_id: int | None = None,
    actor_label: str | None = None,
    reason: str | None = None,
    meta: dict[str, object] | None = None,
    ref_type: str | None = None,
    ref_id: int | None = None,
) -> LibraryEvent:
    """Record the creation/arrival of a track, album, or artist in the library."""
    return record(
        s,
        entity_type,
        entity_id,
        category="birth",
        kind=f"{entity_type}.created",
        meta=meta,
        reason=reason,
        actor_kind=actor_kind,
        actor_user_id=actor_user_id,
        actor_label=actor_label,
        ref_type=ref_type,
        ref_id=ref_id,
    )


async def transfer_on_merge(
    s: AsyncSession,
    entity_type: EntityType,
    gone_id: int,
    keep_id: int,
    *,
    summary_diff: dict[str, object] | None = None,
    meta: dict[str, object] | None = None,
    reason: str | None = None,
    user_id: int | None = None,
) -> list[int]:
    """Preserve all history of `gone_id` when merged into `keep_id` (marking `merged_from_id`), and record a merge
    event on `keep_id`. Returns the transferred event IDs so undo/unmerge can move them back."""
    transferred = list((await s.execute(
        update(LibraryEvent)
        .where(LibraryEvent.entity_type == entity_type, LibraryEvent.entity_id == gone_id)
        .values(
            entity_id=keep_id,
            merged_from_id=func.coalesce(LibraryEvent.merged_from_id, gone_id),
        )
        .returning(LibraryEvent.id)
    )).scalars())
    if summary_diff is not None or meta is not None:
        record(
            s,
            entity_type,
            keep_id,
            category="merge",
            kind=f"{entity_type}.merged",
            diff=summary_diff,
            meta={**(meta or {}), "merged_id": gone_id, "transferred_events": len(transferred)},
            reason=reason,
            actor_user_id=user_id,
        )
    return transferred


async def revert_transfer(
    s: AsyncSession,
    entity_type: EntityType,
    keep_id: int,
    back_id: int,
    event_ids: list[int],
) -> None:
    """Move previously transferred history rows back to `back_id` when a merge is undone."""
    if not event_ids:
        return
    await s.execute(
        update(LibraryEvent)
        .where(
            LibraryEvent.id.in_(event_ids),
            LibraryEvent.entity_type == entity_type,
            LibraryEvent.entity_id == keep_id,
        )
        .values(entity_id=back_id, merged_from_id=None)
    )


async def delete_for(s: AsyncSession, entity_type: EntityType, entity_id: int) -> None:
    """Remove events belonging to an entity being permanently deleted/trashed."""
    await s.execute(
        delete(LibraryEvent).where(LibraryEvent.entity_type == entity_type, LibraryEvent.entity_id == entity_id)
    )


async def query_history(
    s: AsyncSession,
    entity_type: EntityType,
    entity_id: int,
    *,
    category: str | None = None,
    actor_kind: str | None = None,
    limit: int = 80,
    before_id: int | None = None,
) -> tuple[list[LibraryEvent], bool]:
    """Fetch paginated history rows for `(entity_type, entity_id)`, newest first."""
    lim = max(1, min(limit, 200))
    q = select(LibraryEvent).where(
        LibraryEvent.entity_type == entity_type,
        LibraryEvent.entity_id == entity_id,
    )
    if category:
        if category == "link":
            q = q.where(LibraryEvent.category.in_(("link", "merge")))
        else:
            q = q.where(LibraryEvent.category == category)
    if actor_kind:
        q = q.where(LibraryEvent.actor_kind == actor_kind)
    if before_id is not None:
        q = q.where(LibraryEvent.id < before_id)
    rows = list((await s.execute(
        q.order_by(LibraryEvent.at.desc(), LibraryEvent.id.desc()).limit(lim + 1)
    )).scalars())
    has_more = len(rows) > lim
    return rows[:lim], has_more


async def load_entity_header(
    s: AsyncSession,
    entity_type: EntityType,
    entity_id: int,
) -> tuple[int, str, str | None, str | None, datetime] | None:
    """Resolve `(canonical_id, title, subtitle, cover_url, created_at)` for a track, album, or artist."""
    if entity_type == "track":
        t = await s.get(Track, entity_id)
        if t is None:
            return None
        album = await s.get(Album, t.album_id) if t.album_id else None
        cat = t.catalog or {}
        cover = (
            track_cover_url(t)
            or (album_cover_url(album) if album else None)
            or (str(cat["cover_small_url"]) if isinstance(cat.get("cover_small_url"), str) else None)
            or (str(cat["cover_url"]) if isinstance(cat.get("cover_url"), str) else None)
        )
        return t.id, t.title, t.artist, cover, t.created_at
    if entity_type == "album":
        a = await s.get(Album, entity_id)
        if a is None:
            return None
        sub = f"{a.album_artist} · {a.year}" if a.year else a.album_artist
        return a.id, a.title, sub, album_cover_url(a), a.created_at
    ar = await s.get(Artist, entity_id)
    if ar is None:
        return None
    while ar.merged_into_id is not None:
        nxt = await s.get(Artist, ar.merged_into_id)
        if nxt is None or nxt.id == ar.id:
            break
        ar = nxt
    return ar.id, ar.name, "Исполнитель", None, ar.created_at


async def revertible_proposals(s: AsyncSession, proposal_ids: set[int]) -> set[int]:
    """Return subset of `proposal_ids` whose TidyProposal is currently accepted (can be reverted)."""
    if not proposal_ids:
        return set()
    return set((await s.scalars(
        select(TidyProposal.id).where(TidyProposal.id.in_(proposal_ids), TidyProposal.state == "accepted")
    )).all())


async def album_titles_map(s: AsyncSession, album_ids: set[int]) -> dict[int, str]:
    """Resolve album IDs to human-readable titles for album assignment diff rendering."""
    if not album_ids:
        return {}
    rows = (await s.execute(select(Album.id, Album.title).where(Album.id.in_(album_ids)))).all()
    return {aid: title for aid, title in rows}
