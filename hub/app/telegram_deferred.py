"""Single-track Telegram audio delivery and deferred post-download delivery job."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass

from fastapi import HTTPException
from mutagen import MutagenError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import links, quotas, telegram, telegram_chats, telegram_share, telegram_share_log
from app.catalog.models import CatalogNotFound
from app.config import get_settings
from app.db import session_scope
from app.errors import EXTERNAL_ERRORS
from app.jobs import download_requests
from app.jobs.queue import RetryLater, enqueue, handler, notify
from app.jobs.schemas import DownloadIn
from app.library import tagger
from app.library.files import main_of
from app.library.owned import ACTIVE_STATUSES
from app.library.versions import label_of
from app.lyrics import service as lyrics_service
from app.models.accounts import User
from app.models.downloads import DownloadItem
from app.models.library import Track, TrackCatalogRef
from app.models.system import Job
from app.schema import Schema
from app.services import svc

log = logging.getLogger(__name__)

DEFERRED_TIMEOUT_S = 240.0
DEFERRED_POLL_S = 3.0
CATALOG_PREFIXES = frozenset({"dz", "ym", "sp", "am", "hm"})


@dataclass(frozen=True)
class SingleTrackSent:
    title: str
    version_label: str | None
    light: bool
    lyrics: bool


class DeferredTelegramPayload(Schema):
    user_id: int
    dl_ref: str
    batch_id: int
    title: str
    target_chat_id: str
    sender_id: str
    anonymous: bool = False
    want_lyrics: bool = False
    deadline_ts: float


async def deliver_single_track(
    s: AsyncSession,
    *,
    bot_token: str,
    track: Track,
    rel_path: str,
    target_chat_id: str,
    sender_id: str,
    sender_username: str | None = None,
    anonymous: bool,
    want_lyrics: bool,
) -> SingleTrackSent:
    if not rel_path:
        raise HTTPException(404, "Трек ещё не скачан на сервер")
    src = get_settings().library_dir / rel_path
    if not await asyncio.to_thread(src.is_file):
        raise HTTPException(404, "Файл трека не найден в библиотеке")

    path, is_light = await telegram_share.prepare_audio(src, track.id)
    try:
        cover = await asyncio.to_thread(tagger.read_cover, src)
    except (tagger.UnsupportedFormat, MutagenError, OSError, ValueError) as e:
        log.info("telegram: no cover of %s: %r", rel_path, e)
        cover = None

    text = ""
    if want_lyrics:
        try:
            text = lyrics_service.text_of(await lyrics_service.ensure(s, track))
            await s.commit()
        except (*EXTERNAL_ERRORS, SQLAlchemyError, ValueError) as e:
            log.info("telegram: no lyrics of %s: %r", rel_path, e)

    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", f"{track.artist} - {track.title}").strip()[:120] or "track"
    service_links: list[tuple[str, str]] = []
    open_url: str | None = None
    try:
        resolved = await links.of_track(s, track)
        await s.commit()
        if hm_url := resolved.get("homemusic"):
            open_url = str(hm_url)
        service_links.extend(
            (str(item["title"]), str(item["url"]))
            for item in (resolved.get("links") or [])
            if item.get("service") in {"spotify", "yandex", "ytm", "deezer", "youtube", "soundcloud"}
            and item.get("title") and item.get("url")
        )
    except (*EXTERNAL_ERRORS, SQLAlchemyError, ValueError) as e:
        log.info("telegram: no links of %s: %r", rel_path, e)

    version_label = await label_of(s, track.id)
    display_title = f"{track.title} ({version_label})" if version_label else track.title
    await s.commit()
    try:
        await telegram.send_audio(
            bot_token,
            target_chat_id,
            path,
            filename=f"{name}{path.suffix.lower()}",
            title=display_title,
            performer=track.artist,
            duration_s=track.duration_s,
            cover=cover,
            lyrics=text,
            service_links=service_links,
            open_url=open_url,
            favorite_data=telegram_chats.track_button_data(track, "like"),
            queue_data=telegram_chats.track_button_data(track, "queue"),
            sender_id=None if anonymous else int(sender_id),
        )
    except telegram.TelegramError as e:
        raise HTTPException(502, str(e)) from e
    try:
        await telegram_share_log.record_recent_shares(
            target_chat_id=target_chat_id,
            sender_telegram_id=sender_id,
            sender_username=sender_username,
            anonymous=anonymous,
            entries=(
                telegram_share_log.SharedTrackEntry(
                    ref=f"lib:{track.id}",
                    artist=track.artist,
                    title=track.title,
                    open_url=open_url,
                ),
            ),
        )
    except SQLAlchemyError as e:
        log.warning("telegram: could not record recent group share for track %s: %r", track.id, e)
    return SingleTrackSent(title=track.title, version_label=version_label, light=is_light, lyrics=bool(text))


async def enqueue_deferred_track_send(
    s: AsyncSession,
    *,
    user: User,
    track: Track | None,
    raw_ref: str | None,
    target_chat_id: str,
    sender_id: str,
    anonymous: bool,
    want_lyrics: bool,
) -> str:
    dl_ref = ((track.ref if track else None) or raw_ref or "").strip()
    track_title = track.title if track is not None else ""
    can_enqueue = False
    if dl_ref and dl_ref.partition(":")[0] in CATALOG_PREFIXES:
        if track is not None:
            can_enqueue = True
        else:
            try:
                cat_track = await svc.track(dl_ref)
            except (CatalogNotFound, *EXTERNAL_ERRORS, AssertionError, RuntimeError, ValueError, KeyError, TypeError):
                cat_track = None
            if cat_track is not None:
                can_enqueue = True
                track_title = cat_track.title

    if not can_enqueue:
        raise HTTPException(404, "Трек ещё не скачан на сервер — отправить его можно, когда загрузка закончится")

    await quotas.check_download_quota(s, user)
    batch = await download_requests.create_batch(s, user, DownloadIn(track_refs=[dl_ref]), origin="catalog")
    track_title = track_title or "Трек"

    payload = DeferredTelegramPayload(
        user_id=user.id,
        dl_ref=dl_ref,
        batch_id=batch.batch_id,
        title=track_title,
        target_chat_id=target_chat_id,
        sender_id=sender_id,
        anonymous=anonymous,
        want_lyrics=want_lyrics,
        deadline_ts=time.time() + DEFERRED_TIMEOUT_S,
    )
    await enqueue(s, "telegram_deferred_send", payload.model_dump(mode="json"), delay_s=2.0)
    await s.commit()
    notify()
    return track_title


async def _track_with_main_path(s: AsyncSession, track: Track | None) -> tuple[Track, str] | None:
    if track is None:
        return None
    mf = await main_of(s, track.id)
    if mf is None or not mf.path:
        return None
    return track, mf.path


async def _find_ready_track(
    s: AsyncSession,
    batch_id: int,
    dl_ref: str,
) -> tuple[tuple[Track, str] | None, list[DownloadItem]]:
    items = list((await s.scalars(select(DownloadItem).where(DownloadItem.batch_id == batch_id))).all())
    for item in items:
        if item.track_id is not None:
            hit = await _track_with_main_path(s, await s.get(Track, item.track_id))
            if hit is not None:
                return hit, items
    hit = await _track_with_main_path(s, await lyrics_service.track_of(s, ref=dl_ref))
    if hit is not None:
        return hit, items
    mapped = (await s.execute(
        select(Track)
        .join(TrackCatalogRef, TrackCatalogRef.track_id == Track.id)
        .where(TrackCatalogRef.ref == dl_ref)
        .limit(1)
    )).scalar_one_or_none()
    hit = await _track_with_main_path(s, mapped)
    if hit is not None:
        return hit, items
    return None, items


@handler("telegram_deferred_send")
async def handle_deferred_telegram_send(job: Job) -> None:
    p = DeferredTelegramPayload.model_validate(job.payload_json)
    try:
        bot = await telegram.shared_bot()
    except telegram.TelegramError as e:
        log.warning("telegram: shared bot unavailable for deferred send %s: %s", job.id, e)
        return
    if bot is None:
        return

    async with session_scope() as s:
        ready, items = await _find_ready_track(s, p.batch_id, p.dl_ref)
        if ready is not None:
            track, rel_path = ready
            src = get_settings().library_dir / rel_path
            if await asyncio.to_thread(src.is_file):
                sender_user = await s.get(User, p.user_id)
                await deliver_single_track(
                    s,
                    bot_token=bot.token,
                    track=track,
                    rel_path=rel_path,
                    target_chat_id=p.target_chat_id,
                    sender_id=p.sender_id,
                    sender_username=sender_user.nd_username if sender_user is not None else None,
                    anonymous=p.anonymous,
                    want_lyrics=p.want_lyrics,
                )
                return

        batch_active = any(it.status in ACTIVE_STATUSES for it in items)
        expanding_active = not items and bool(await s.scalar(
            select(Job.id)
            .where(
                Job.kind == "expand_batch",
                Job.status.in_(("queued", "running")),
                Job.payload_json["batch_id"].as_integer() == p.batch_id,
            )
            .limit(1)
        ))
        joined_active = not items and bool(await s.scalar(
            select(DownloadItem.id)
            .where(DownloadItem.user_id == p.user_id, DownloadItem.status.in_(ACTIVE_STATUSES))
            .limit(1)
        ))
        if (batch_active or expanding_active or joined_active) and time.time() < p.deadline_ts:
            raise RetryLater(DEFERRED_POLL_S, "ожидание загрузки трека для отправки в Telegram")

    try:
        async with telegram.bot_of(bot.token, 15) as client:
            await client.send_message(p.sender_id, f"Не удалось скачать «{p.title}» для отправки в Telegram.")
    except telegram.TelegramError as e:
        log.warning("telegram: could not send deferred failure notice to %s: %s", p.sender_id, e)
