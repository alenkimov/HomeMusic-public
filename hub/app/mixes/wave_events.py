"""«Моя волна»: what the listener did since the last call — skips, likes, plays to the end."""

from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.models import CatalogTrack
from app.config import get_settings
from app.mixes import build, candidates, wave_picking, wave_pool, wave_sources
from app.mixes.taste import EARLY_SKIP_S, heard_seconds
from app.mixes.wave_picking import _as_played, _learn_v2, _match, _start
from app.mixes.wave_state import BATCH, PLAY_KINDS, SESSION_RADIO, SIGNALS_MAX, Played, Runtime, played_artist_keys
from app.models.plays import PlayEvent
from app.plays import record_events


def _signal(keys: list[str], key: str) -> None:
    if key in keys:
        keys.remove(key)
    keys.append(key)
    del keys[:-SIGNALS_MAX]


async def learn(sid: str, rt: Runtime, events: list[PlayEvent]) -> None:
    """What the session's events say: starts, early skips, likes, tracks played to the end."""
    if rt.state.taste_model == "v2":
        await _learn_v2(sid, rt, events)
        return
    st = rt.state
    liked: list[Played] = []
    for e in events:
        if e.event_id and e.event_id in st.seen:
            continue
        if e.event_id:
            st.seen.add(e.event_id)
        if (e.target_type or "track") != "track" or e.reverts_event_id:
            continue  # Typed subjects and causal rollbacks are journal data, not a track playback signal.
        m = _match(st, e.ref, e.nd_song_id)
        if m is None:
            continue
        x = m[1]
        if isinstance(x, candidates.Cand):  # handed out: it starts now (a ♥ of a track ahead doesn't start it)
            x = _start(st, x) if e.kind in PLAY_KINDS else _as_played(x)
        if e.kind in ("skip", "finish"):
            x.kind, x.position_s = e.kind, e.position_s
        heard = heard_seconds(e.position_s, e.listened_ms)
        if (e.kind == "skip" and (heard or 0) < EARLY_SKIP_S) or e.kind == "dislike":
            for artist in played_artist_keys(x):
                st.skips[artist] = st.skips.get(artist, 0) + 1
            _signal(st.neg, x.key)
            if x.key in st.pos:
                st.pos.remove(x.key)
        elif e.kind in ("finish", "like"):
            _signal(st.pos, x.key)
            if x.key in st.neg:
                st.neg.remove(x.key)
            liked.append(x)
            if e.kind == "finish":
                await wave_picking.download_played(sid, rt, x)
    radios: list[tuple[str, build.Gen]] = []
    for x in liked:
        if x.ref in st.radios or not x.track:
            continue
        st.radios.append(x.ref)
        t = CatalogTrack.model_validate(x.track)
        radios.append((SESSION_RADIO, lambda t=t: wave_sources.radio_of(t)))
    wait_s = min(get_settings().wave_wait_s, 1.0) if len(st.pool) >= 4 * BATCH else None
    await wave_pool.gather(sid, rt, radios, lambda: False, wait_s=wait_s)


async def record(s: AsyncSession, sid: str, user_id: int, raw: list[Any], *, prefix: str = "wave"):
    """The session's events into the listening history (`play_events`, context `<prefix>:<id>`); one the client stored
    already through `/api/plays/events` (the same `event_id`) gets that context. Returns the stored events too."""

    context = f"{prefix}:{sid}"
    events = [{**x, "context": context} if isinstance(x, dict) else x for x in raw]
    out = await record_events(s, user_id, events)
    ids = [x["event_id"] for x in events if isinstance(x, dict) and isinstance(x.get("event_id"), str)]
    rows: list[PlayEvent] = []
    if ids:
        await s.execute(update(PlayEvent).where(PlayEvent.user_id == user_id, PlayEvent.event_id.in_(ids),
                        or_(PlayEvent.context.is_(None), ~PlayEvent.context.like(f"{prefix}:%"), PlayEvent.context == context))
                        .values(context=context))
        rows = list((await s.execute(select(PlayEvent).where(PlayEvent.user_id == user_id,
                                                             PlayEvent.event_id.in_(ids), PlayEvent.context == context)
                                     .order_by(PlayEvent.ts, PlayEvent.id))).scalars())
    return out, rows
