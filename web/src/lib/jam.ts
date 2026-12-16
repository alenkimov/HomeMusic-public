import { useSyncExternalStore } from 'react';
import { request } from '../api/client';
import type { JamAnchor, JamRoom, JamSummary, JamTrack } from '../api/types';
import { hubEvents } from './events';
import { getListenState, listen, listenAudio, seek, subscribeListening } from './listen';
import { pause, resume } from './listenControls';
import type { ListenTrack } from './listenTrack';
import { localDeviceId } from './playbackDevices';
import { copyText } from './share';
import { toast, toastError } from './ui';
import { computeJamSyncAction, type JamSyncDecision } from './jamMath';

export { computeJamSyncAction, type JamSyncDecision };

export interface JamState {
  room: JamRoom | null;
  rooms: JamSummary[];
  busy: boolean;
  isHost: boolean;
}

const initial: JamState = { room: null, rooms: [], busy: false, isHost: false };
let state: JamState = initial;
let serverOffsetMs = 0;
let applyingGuestAnchor = false;
let lastHostSyncSig = '';
let lastHostSyncAt = 0;

const listeners = new Set<() => void>();

function update(patch: Partial<JamState>) {
  const nextRoom = patch.room !== undefined ? patch.room : state.room;
  state = {
    ...state,
    ...patch,
    room: nextRoom,
    isHost: !!nextRoom && nextRoom.host_device_id === localDeviceId(),
  };
  listeners.forEach((fn) => fn());
}

export function useJam(): JamState {
  return useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    () => state,
    () => initial,
  );
}

export function getJamState(): JamState {
  return state;
}

function toJamTrack(t: ListenTrack): JamTrack {
  return {
    ref: t.ref,
    title: t.title,
    artist: t.artist,
    album: t.album ?? null,
    cover_url: t.cover_url ?? null,
    cover_small_url: t.cover_small_url ?? null,
    duration_s: t.duration_s ?? null,
    nd_song_id: t.nd_song_id ?? null,
    library_track_id: t.library_track_id ?? null,
  };
}

function fromJamTrack(t: JamTrack): ListenTrack {
  return {
    ref: t.ref,
    title: t.title,
    artist: t.artist,
    album: t.album ?? undefined,
    cover_url: t.cover_url ?? undefined,
    cover_small_url: t.cover_small_url ?? undefined,
    duration_s: t.duration_s ?? undefined,
    nd_song_id: t.nd_song_id ?? undefined,
    library_track_id: t.library_track_id ?? undefined,
  };
}

function buildLocalAnchor(): JamAnchor {
  const s = getListenState();
  const track = s.track ? toJamTrack(s.track) : null;
  const queue = s.queue.slice(0, 200).map(toJamTrack);
  const index = Math.max(0, Math.min(s.index, Math.max(0, queue.length - 1)));
  return {
    track,
    queue: queue.length ? queue : track ? [track] : [],
    index,
    playing: s.phase === 'playing',
    position_ms: Math.max(0, Math.round((s.position || 0) * 1000)),
    server_time_ms: Date.now() + serverOffsetMs,
  };
}

function noteServerTime(serverTimeMs: number | undefined) {
  if (typeof serverTimeMs === 'number' && Number.isFinite(serverTimeMs) && serverTimeMs > 0) {
    serverOffsetMs = serverTimeMs - Date.now();
  }
}

function expectedAnchorPositionMs(anchor: JamAnchor): number {
  if (!anchor.playing) return Math.max(0, anchor.position_ms);
  const elapsed = Math.max(0, Date.now() + serverOffsetMs - anchor.server_time_ms);
  return Math.max(0, anchor.position_ms + elapsed);
}

function applyGuestAnchor(room: JamRoom) {
  if (room.host_device_id === localDeviceId()) return;
  const anchor = room.anchor;
  if (!anchor.track) return;

  applyingGuestAnchor = true;
  try {
    const s = getListenState();
    const targetSec = expectedAnchorPositionMs(anchor) / 1000;
    const queue = (anchor.queue.length ? anchor.queue : [anchor.track]).map(fromJamTrack);
    const targetTrack = queue.find((t) => t.ref === anchor.track!.ref) ?? fromJamTrack(anchor.track);

    if (s.track?.ref !== targetTrack.ref) {
      listen(targetTrack, queue, `jam:${room.code}`, undefined, null);
      if (targetSec > 1) seek(targetSec);
      if (!anchor.playing) pause();
      return;
    }

    const audio = listenAudio();
    if (anchor.playing && s.phase === 'paused') {
      resume();
    } else if (!anchor.playing && (s.phase === 'playing' || s.phase === 'loading')) {
      pause();
    }

    if (audio) {
      const decision = computeJamSyncAction(expectedAnchorPositionMs(anchor), audio.currentTime * 1000);
      if (decision.kind === 'seek' && decision.seekToSec !== undefined) {
        audio.playbackRate = 1;
        seek(decision.seekToSec);
      } else {
        audio.playbackRate = decision.playbackRate;
      }
    }
  } finally {
    applyingGuestAnchor = false;
  }
}

export async function refreshJamRooms(): Promise<void> {
  try {
    const res = await request<{ rooms: JamSummary[] }>('GET', '/api/jam/rooms');
    update({ rooms: res.rooms ?? [] });
  } catch {
    /* ignore */
  }
}

export async function createJam(): Promise<JamRoom | null> {
  update({ busy: true });
  try {
    const room = await request<JamRoom>('POST', '/api/jam', {
      json: { device_id: localDeviceId(), anchor: buildLocalAnchor() },
    });
    noteServerTime(room.server_time_ms);
    update({ room, busy: false });
    void refreshJamRooms();
    toast(`Джем ${room.code} запущен`, 'success');
    return room;
  } catch (e) {
    update({ busy: false });
    toastError(e);
    return null;
  }
}

export async function joinJam(codeRaw: string): Promise<JamRoom | null> {
  const code = codeRaw.trim().toUpperCase();
  if (!code) return null;
  update({ busy: true });
  try {
    const room = await request<JamRoom>('POST', `/api/jam/${encodeURIComponent(code)}/join`, {
      json: { device_id: localDeviceId() },
    });
    noteServerTime(room.server_time_ms);
    update({ room, busy: false });
    applyGuestAnchor(room);
    toast(`Вы вошли в Джем ${room.code}`, 'success');
    return room;
  } catch (e) {
    update({ busy: false });
    toastError(e);
    return null;
  }
}

export async function leaveJam(): Promise<void> {
  const cur = state.room;
  const audio = listenAudio();
  if (audio) audio.playbackRate = 1;
  update({ room: null });
  if (!cur) return;
  try {
    await request<void>('POST', `/api/jam/${encodeURIComponent(cur.code)}/leave`, {
      json: { device_id: localDeviceId() },
    });
  } catch { /* ignore */ }
  void refreshJamRooms();
}

export function jamShareUrl(code: string): string {
  const base = typeof window !== 'undefined' ? `${window.location.origin}${window.location.pathname}` : '';
  return `${base}#/jam/${encodeURIComponent(code)}`;
}

export async function copyJamLink(code?: string): Promise<void> {
  const target = code ?? state.room?.code;
  if (!target) return;
  const ok = await copyText(jamShareUrl(target));
  if (ok) toast('Ссылка на Джем скопирована', 'success');
}

function pushHostSync(force = false) {
  const cur = state.room;
  if (!cur || !state.isHost || applyingGuestAnchor) return;
  const anchor = buildLocalAnchor();
  const sig = `${anchor.track?.ref ?? ''}|${anchor.playing}|${Math.round(anchor.position_ms / 1500)}`;
  const now = performance.now();
  if (!force && sig === lastHostSyncSig && now - lastHostSyncAt < 4500) return;
  lastHostSyncSig = sig;
  lastHostSyncAt = now;
  void request<JamRoom>('POST', `/api/jam/${encodeURIComponent(cur.code)}/sync`, {
    json: { device_id: localDeviceId(), anchor },
  }).then((room) => {
    noteServerTime(room.server_time_ms);
    if (state.room?.code === room.code) update({ room });
  }).catch(() => { /* retry on next tick */ });
}

export function watchJam(): () => void {
  const offSync = hubEvents.on('jam_sync', ({ room }) => {
    if (!room || state.room?.code !== room.code) return;
    noteServerTime(room.server_time_ms);
    update({ room });
    applyGuestAnchor(room);
  });

  const offUpdate = hubEvents.on('jam_update', ({ room, code }) => {
    if (!room) {
      if (state.room && (!code || state.room.code === code)) {
        const audio = listenAudio();
        if (audio) audio.playbackRate = 1;
        update({ room: null });
        toast('Джем завершён', 'info');
      }
      return;
    }
    if (state.room?.code === room.code) {
      noteServerTime(room.server_time_ms);
      update({ room });
      if (room.host_device_id !== localDeviceId()) applyGuestAnchor(room);
    }
  });

  const offListen = subscribeListening(() => {
    if (state.isHost) pushHostSync(false);
  });

  const driftTimer = window.setInterval(() => {
    const cur = state.room;
    if (!cur) return;
    if (state.isHost) {
      if (getListenState().phase === 'playing') pushHostSync(false);
      return;
    }
    const audio = listenAudio();
    if (!audio || !cur.anchor.playing || audio.paused) return;
    const expectedMs = expectedAnchorPositionMs(cur.anchor);
    const decision = computeJamSyncAction(expectedMs, audio.currentTime * 1000);
    if (decision.kind === 'seek' && decision.seekToSec !== undefined) {
      audio.playbackRate = 1;
      seek(decision.seekToSec);
    } else {
      audio.playbackRate = decision.playbackRate;
    }
  }, 1000);

  return () => {
    offSync();
    offUpdate();
    offListen();
    window.clearInterval(driftTimer);
    const audio = listenAudio();
    if (audio) audio.playbackRate = 1;
  };
}
