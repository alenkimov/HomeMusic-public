import { api } from '../api/client';
import type { LaunchOrigin } from '../api/types';
import { FINISH_SHARE, getListenState, rt, type ManualClaim } from './listenState';
import type { ListenTrack } from './listenTrack';
import { newEventId, playEvent, type Launch } from './plays';
import { hubFetch } from './reach';

/** The track being played, as reported to the Hub: `started` once its `start` was sent. */
export type OpenPlay = {
  ref: string;
  context: string;
  page?: string;
  launch: Launch;
  started: boolean;
  playbackId: string;
  listenedMs: number;
  lastReportedMs?: number;
  anchor: number | null;
  account: number | null;
  ndSongId?: string | null;
  trackId?: number | null;
  manual?: ManualClaim;
};

let played: OpenPlay | null = null;
export const getPlayed = () => played;
export const setPlayed = (next: OpenPlay | null) => { played = next; };

let OPEN_PLAY_KEY = (() => {
  try {
    let tabId = sessionStorage.getItem('hm-listening-tab');
    if (!tabId) { tabId = newEventId(); sessionStorage.setItem('hm-listening-tab', tabId); }
    return `hm-open-play:${tabId}`;
  } catch { return `hm-open-play:${newEventId()}`; }
})();

const DEVICE_KEY = 'hm-listening-device';
const deviceId = (() => {
  try {
    const existing = localStorage.getItem(DEVICE_KEY);
    if (existing) return existing;
    const id = newEventId();
    localStorage.setItem(DEVICE_KEY, id);
    return id;
  } catch { return newEventId(); }
})();

function metadata() {
  const t = getListenState().track;
  return t
    ? { title: t.title, artist_credit: t.artist, duration_s: t.duration_s, album: t.album,
        isrc: t.isrc, year: t.year, ...(t.artists?.length ? { artists: t.artists } : {}) }
    : undefined;
}

export function accrue(p: OpenPlay) {
  if (p.anchor !== null) {
    const now = performance.now();
    p.listenedMs += Math.max(0, now - p.anchor);
    p.anchor = now;
  }
}

export function checkpoint(forceLocal = false) {
  const p = played;
  if (!p?.started) return;
  accrue(p);
  const roundedMs = Math.round(p.listenedMs);
  const progressed = roundedMs > (p.lastReportedMs ?? -1);
  if (!progressed && !forceLocal && typeof navigator !== 'undefined' && !!navigator.locks) return;
  const snapshot = {
    ref: p.ref, context: p.context, page: p.page, playback_id: p.playbackId, device_id: deviceId,
    listened_ms: roundedMs, nd_song_id: p.ndSongId, track_metadata: metadata(), account: p.account, updated_ms: Date.now(),
    launch_id: p.launch.id, launch_origin: p.launch.origin,
  };
  try { localStorage.setItem(OPEN_PLAY_KEY, JSON.stringify(snapshot)); } catch (e) { console.error('Could not persist listening checkpoint', e); }
  if (!progressed) return;
  p.lastReportedMs = roundedMs;
  playEvent('progress', { ref: p.ref, nd_song_id: p.ndSongId, track_id: p.trackId }, snapshot);
}

type SavedPlay = {
  ref: string; context: string; playback_id: string; device_id: string; listened_ms: number;
  nd_song_id?: string | null; account?: number | null; updated_ms?: number; launch_id?: string | null; launch_origin?: LaunchOrigin | null;
};

function recover(key: string) {
  try {
    const old = JSON.parse(localStorage.getItem(key) ?? 'null') as SavedPlay | null;
    if (old?.ref && old.playback_id && old.device_id && old.account != null && Number.isFinite(old.listened_ms)) {
      if (playEvent('interrupted', { ref: old.ref, nd_song_id: old.nd_song_id }, old)) localStorage.removeItem(key);
    }
  } catch (e) { console.error('Could not recover listening checkpoint', e); }
}

let releaseTabLock: (() => void) | null = null;
export function releaseTabLockNow() {
  releaseTabLock?.();
  releaseTabLock = null;
}

export function scanAbandoned() {
  try {
    const keys = Array.from({ length: localStorage.length }, (_, i) => localStorage.key(i))
      .filter((key): key is string => !!key && key.startsWith('hm-open-play:') && key !== OPEN_PLAY_KEY);
    for (const key of keys) {
      if (navigator.locks) {
        void navigator.locks.request(key, { ifAvailable: true }, (lock) => { if (lock) recover(key); });
      } else {
        const old = JSON.parse(localStorage.getItem(key) ?? 'null') as SavedPlay | null;
        if (old?.updated_ms && Date.now() - old.updated_ms > 300_000) recover(key);
      }
    }
  } catch (e) { console.error('Could not inspect listening checkpoints', e); }
}

export function lockTab() {
  if (!navigator.locks) { recover(OPEN_PLAY_KEY); scanAbandoned(); return; }
  void navigator.locks.request(OPEN_PLAY_KEY, { ifAvailable: true }, async (lock) => {
    if (!lock) {
      OPEN_PLAY_KEY = `hm-open-play:${newEventId()}`;
      try { sessionStorage.setItem('hm-listening-tab', OPEN_PLAY_KEY.slice('hm-open-play:'.length)); } catch (e) { console.debug('sessionStorage tab id write failed', e); }
      lockTab();
      return;
    }
    recover(OPEN_PLAY_KEY);
    scanAbandoned();
    const held = Promise.withResolvers<void>();
    releaseTabLock = held.resolve;
    await held.promise;
  });
}

const warmedArtists = new Set<string>();

/** The artists of what plays and of the next two: their pages put together on the Hub beforehand — the player's
 * artist is what is tapped most. Each once a session (the Hub keeps the page for hours after). */
function warmArtists() {
  const s = getListenState();
  const refs: string[] = [];
  for (const t of s.queue.slice(Math.max(0, s.index), s.index + 3)) {
    const credited = t.artists?.length ? t.artists.map((a) => (a.id != null ? String(a.id) : a.ref)) : [t.hub_artist_id != null ? String(t.hub_artist_id) : t.artist_ref];
    for (const r of credited) if (r && !warmedArtists.has(r)) { warmedArtists.add(r); refs.push(r); }
  }
  if (warmedArtists.size > 2000) warmedArtists.clear();
  if (refs.length) api.warmArtists(refs.slice(0, 20)).catch((e) => console.debug('warm artists failed', e));
}

/** Sends `start` once the track sounds and the Hub has said what plays. */
export function reportStart() {
  const p = played;
  const s = getListenState();
  if (!p || p.started || s.track?.ref !== p.ref || !s.info) return;
  if (s.phase !== 'playing') return;
  p.started = true;
  rt.startedAt = performance.now();
  p.ndSongId = s.info.nd_song_id;
  p.trackId = s.info.track_id ?? s.track?.library_track_id ?? null;
  p.anchor = performance.now();
  p.lastReportedMs = 0;
  warmArtists();
  playEvent('start', { ref: p.ref, nd_song_id: p.ndSongId, track_id: p.trackId }, {
    context: p.context, page: p.page, playback_id: p.playbackId, device_id: deviceId, listened_ms: 0, track_metadata: metadata(), account: p.account,
    launch_id: p.launch.id, launch_origin: p.launch.origin,
    ...(p.manual?.server ? { queue_entry_id: p.manual.server.id, queue_claim: p.manual.server.token } : {}),
  });
  checkpoint(true);
}

/** The current track is left (`ended`: it played to its end): `finish` or `skip` by where the player was. */
export function reportEnd(ended = false, failed = false, interrupted = false) {
  const p = played;
  const s = getListenState();
  if (p?.started) accrue(p);
  played = null;
  if (!p?.started || s.track?.ref !== p.ref) return;
  const duration = s.duration || s.track.duration_s || 0;
  const position = ended ? duration : s.position;
  const kind = interrupted ? 'interrupted' : failed ? 'error' : ended || (duration > 0 && position >= duration * FINISH_SHARE) ? 'finish' : 'skip';
  const persisted = playEvent(kind, { ref: p.ref, nd_song_id: p.ndSongId, track_id: p.trackId }, {
    position_s: position, duration_s: duration || null, context: p.context, page: p.page, playback_id: p.playbackId, device_id: deviceId,
    listened_ms: Math.round(p.listenedMs), track_metadata: metadata(), account: p.account, launch_id: p.launch.id, launch_origin: p.launch.origin,
  });
  if (persisted) try { localStorage.removeItem(OPEN_PLAY_KEY); } catch (e) { console.error('Could not close listening checkpoint', e); }
}

export function suspendClock() {
  if (!played?.started) return;
  accrue(played);
  played.anchor = null;
  checkpoint();
}

// --- why a track is replaced: a track that played for a moment and gave way though nobody touched anything is told
// to the Hub with what replaced it — the cause of a «tapped a track, the next one started» is found from there
let touchedAt = 0; // the listener's last touch, click or key
for (const kind of ['pointerdown', 'keydown'] as const) document.addEventListener(kind, () => { touchedAt = performance.now(); }, { capture: true, passive: true });
const SOON_MS = 3000;

export function notePlayer(note: Record<string, unknown>) {
  void hubFetch('/api/system/client-player', {
    method: 'POST', credentials: 'include', keepalive: true, headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note: { ...note, touched_ms_ago: Math.round(performance.now() - touchedAt), context: getListenState().context, visible: document.visibilityState } }),
  }).catch((e) => console.debug('client-player telemetry failed', e));
}

export function noteReplaced(to: ListenTrack, why: string) {
  const now = performance.now();
  if (!played?.started || now - rt.startedAt > SOON_MS || why === 'next' || why === 'prev' || why === 'list-tap'
      || why === 'queue-tap' || why === 'manual-queue-tap') return;
  notePlayer({ why, after_ms: Math.round(now - rt.startedAt), from: played.ref, to: to.ref, phase: getListenState().phase, pending: !!rt.pendingPlayback });
}
