"""Unified entity history API (`/api/library/history/{entity_type}/{entity_id}`) for tracks, albums, and artists."""

from __future__ import annotations

from datetime import datetime
from pathlib import PurePosixPath

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts, audit
from app.api.schemas.catalog import TrackFileOut
from app.auth import current_user
from app.config import get_settings
from app.db import get_session
from app.jobs import download_items
from app.library import files as library_files
from app.library.owned import file_out
from app.models.accounts import User
from app.models.library import EntityType, LibraryEvent
from app.permissions import has_perm
from app.schema import Schema

router = APIRouter(prefix="/api/library/history", tags=["history"])


class HistoryEventOut(Schema):
    id: int
    at: datetime
    category: str
    kind: str
    actor_kind: str  # user | ai | rule | system
    actor_name: str | None = None
    actor_is_me: bool = False
    via: str | None = None
    reason: str | None = None
    diff: dict[str, object] = {}
    meta: dict[str, object] = {}
    ref_type: str | None = None
    ref_id: int | None = None
    merged_from_id: int | None = None
    file_id: int | None = None
    download_id: int | None = None
    can_restore: bool = False
    can_revert_proposal: bool = False


class EntityHistoryOut(Schema):
    entity_type: EntityType
    entity_id: int
    title: str
    subtitle: str | None = None
    cover_url: str | None = None
    created_at: datetime
    files: list[TrackFileOut] = []
    trash_days: int = 30
    events: list[HistoryEventOut] = []
    has_more: bool = False
    next_before_id: int | None = None


def _album_ids_in(events: list[LibraryEvent]) -> set[int]:
    out: set[int] = set()
    for e in events:
        pair = (e.diff_json or {}).get("album_id")
        if isinstance(pair, list):
            for val in pair:
                if isinstance(val, int):
                    out.add(val)
    return out


@router.get("/{entity_type}/{entity_id}", response_model=EntityHistoryOut)
async def entity_history(
    entity_type: EntityType,
    entity_id: int,
    category: str | None = Query(default=None),
    actor: str | None = Query(default=None),
    limit: int = Query(default=80, ge=1, le=200),
    before_id: int | None = Query(default=None),
    user: User = Depends(current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> EntityHistoryOut:
    """Unified history timeline for a track, album, or artist (including live file cards for tracks)."""
    header = await audit.load_entity_header(s, entity_type, entity_id)
    if header is None:
        raise HTTPException(404, "Запись не найдена")
    canonical_id, title, subtitle, cover_url, created_at = header

    events, has_more = await audit.query_history(
        s, entity_type, canonical_id, category=category, actor_kind=actor, limit=limit, before_id=before_id,
    )
    user_ids = {e.actor_user_id for e in events if e.actor_user_id is not None}
    usernames = await accounts.usernames(s, user_ids) if user_ids else {}

    prop_ids = {e.ref_id for e in events if e.ref_type == "tidy_proposal" and e.ref_id is not None}
    revertible = await audit.revertible_proposals(s, prop_ids)

    alb_map = await audit.album_titles_map(s, _album_ids_in(events))

    files_out: list[TrackFileOut] = []
    told_downloads: set[int] = set()
    if entity_type == "track" and before_id is None:
        have = await library_files.of_track(s, canonical_id)
        file_events = await library_files.history(s, canonical_id)
        came = {e.file_id: e.download_item_id for e in file_events if e.kind == "file.added" and e.file_id and e.download_item_id}
        dl_ids = set(came.values()) | {e.download_item_id for e in events if e.download_item_id is not None}
        told_downloads = await download_items.with_steps(s, dl_ids)
        for f in have:
            row = file_out(f)
            files_out.append(TrackFileOut(
                **row.model_dump(),
                id=f.id,
                main=f.main,
                name=PurePosixPath(f.path).name,
                acquired_at=f.acquired_at,
                source_url=f.source_url,
                download_id=came.get(f.id) if came.get(f.id) in told_downloads else None,
            ))
    else:
        dl_ids = {e.download_item_id for e in events if e.download_item_id is not None}
        if dl_ids:
            told_downloads = await download_items.with_steps(s, dl_ids)

    out_events: list[HistoryEventOut] = []
    for e in events:
        meta = dict(e.meta_json or {})
        diff = dict(e.diff_json or {})
        alb_diff = diff.get("album_id")
        if isinstance(alb_diff, list) and len(alb_diff) == 2:
            a_was, a_now = alb_diff
            if isinstance(a_was, int) and a_was in alb_map:
                meta.setdefault("album_from", alb_map[a_was])
            if isinstance(a_now, int) and a_now in alb_map:
                meta.setdefault("album_to", alb_map[a_now])
        if e.category == "file":
            raw_path = e.file_data.get("path")
            if isinstance(raw_path, str) and raw_path:
                meta.setdefault("file_name", PurePosixPath(raw_path).name)
        actor_is_me = e.actor_kind == "user" and e.actor_user_id == user.id
        actor_name = (
            usernames.get(e.actor_user_id) if e.actor_kind == "user" and e.actor_user_id is not None else e.actor_label
        )
        via_val = meta.get("via")
        out_events.append(HistoryEventOut(
            id=e.id,
            at=e.at,
            category=e.category,
            kind=e.kind,
            actor_kind=e.actor_kind,
            actor_name=actor_name,
            actor_is_me=actor_is_me,
            via=str(via_val) if isinstance(via_val, str) and via_val else None,
            reason=e.reason,
            diff=diff,
            meta=meta,
            ref_type=e.ref_type,
            ref_id=e.ref_id,
            merged_from_id=e.merged_from_id,
            file_id=e.file_id,
            download_id=e.download_item_id if e.download_item_id in told_downloads else None,
            can_restore=has_perm(user, "manage_files") and library_files.kept(e) is not None,
            can_revert_proposal=has_perm(user, "manage_tidy") and e.ref_type == "tidy_proposal" and e.ref_id in revertible,
        ))

    return EntityHistoryOut(
        entity_type=entity_type,
        entity_id=canonical_id,
        title=title,
        subtitle=subtitle,
        cover_url=cover_url,
        created_at=created_at,
        files=files_out,
        trash_days=get_settings().cfg.library.trash_days,
        events=out_events,
        has_more=has_more,
        next_before_id=events[-1].id if has_more and events else None,
    )
