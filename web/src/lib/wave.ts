import { useSyncExternalStore } from 'react';
import { ApiError, api } from '../api/client';
import type { MixMode, PlayEventIn, WaveOrigin, WaveOut, WaveSeedIn, WaveTagFilter, WaveTrackOut } from '../api/types';
import { ofHiddenArtist } from './dislikes';
import { hubEvents } from './events';
import { getListenState, listStamp, listenAll, next, onListeningRestored, replaceUpcoming, subscribeListening } from './listen';
import { type ListenTrack } from './listenTrack';
import { heardWaveTrack, notePersonalWave, OFFLINE_WAVE, offlineWaveTracks, waveAudio, waveReserveEnabled } from './offlineWave';
import { onPlayEvent } from './plays';
import { navigate } from './router';
import { tastePath } from './taste';
import { toast, toastError } from './ui';
import { hubReachable, onHubBack, onHubReach } from './reach';

/** «Моя волна»: an endless stream the Hub picks for the user, 5 tracks at a time
 * (`POST /api/wave/start`, then `POST /api/wave/{id}/next`).
 *
 * The page's own mini player plays it (`lib/listen.ts`, context `wave:<id>`): each time a wave track starts, and after a ♥ of one, the events since the
 * last call go to the Hub with the refs still ahead, and the answer replaces them (`replaceUpcoming`) — so the
 * stream is picked again after every action. The same events go to /api/plays/events as always (the Hub stores an
 * event_id once).
 *
 * Another list started in the page player ends the wave. */

const RETRY_MS = 4000;

interface Session {
  id: string;
  title: string;
  context: string;
  personal: boolean;
  mode?: MixMode;
  pendingMode?: MixMode;
  tagFilter?: WaveTagFilter;
  pendingTagFilter?: WaveTagFilter;
  usingReserve?: boolean;
  refs: Set<string>;
  songs: Set<string>;
  /** events of the wave's tracks not yet handed to the Hub */
  pending: PlayEventIn[];
  inFlight: PlayEventIn[];
  busy: boolean;
  again: boolean;
  refillAt?: ListenTrack;
}

let session: Session | null = null;
let pendingSession: Session | null = null;
let sessionAccount: number | null = null;
let draftTagFilter: WaveTagFilter = {};
const SESSION_KEY = 'hm-wave-session:';
let starting: string | null = null; // the seed being started ('' — the user's own wave)
const subscribers = new Set<() => void>();
let snapshot: { title: string | null; personal: boolean; starting: string | null; usingReserve: boolean; mode: MixMode | null; tagFilter: WaveTagFilter } = {
  title: null, personal: false, starting: null, usingReserve: false, mode: null, tagFilter: {},
};

function emit() {
  persistWave();
  snapshot = { title: session?.title ?? null, personal: !!session?.personal, starting, usingReserve: !!session?.usingReserve,
    mode: session?.mode ?? null, tagFilter: session?.tagFilter ?? draftTagFilter };
  for (const fn of subscribers) fn();
}

function persistWave() {
  if (sessionAccount === null) return;
  try {
    const key = SESSION_KEY + sessionAccount;
    if (!session) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify({ id: session.id, title: session.title, personal: session.personal,
      mode: session.mode, tagFilter: session.tagFilter,
      refs: [...session.refs], songs: [...session.songs], pending: [...session.inFlight, ...session.pending] }));
  } catch { /* The current wave can still play without storage. */ }
}

/** Continue the same server session, including events that were still awaiting acknowledgement. */
export function restoreWave(account: number | null) {
  if (sessionAccount === account) return;
  sessionAccount = account;
  draftTagFilter = {};
  restorePlayerWave();
}

export function restorePlayerWave() {
  session = null;
  pendingSession = null;
  const account = sessionAccount;
  const st = getListenState();
  if (account !== null && st.track && st.context.startsWith('wave:') && st.context !== OFFLINE_WAVE) {
    const id = st.context.slice('wave:'.length);
    let saved: { id?: string; title?: string; personal?: boolean; mode?: MixMode; tagFilter?: WaveTagFilter; refs?: string[]; songs?: string[]; pending?: PlayEventIn[] } | null = null;
    try { saved = JSON.parse(localStorage.getItem(SESSION_KEY + account) ?? 'null'); } catch { /* rebuild from the queue */ }
    if (saved?.id !== id) saved = null;
    session = { id, title: typeof saved?.title === 'string' ? saved.title : 'Моя волна', context: st.context,
      personal: saved?.personal === true, mode: saved?.mode,
      tagFilter: saved?.tagFilter && typeof saved.tagFilter === 'object' ? saved.tagFilter : {},
      refs: new Set([...(Array.isArray(saved?.refs) ? saved.refs.filter((r) => typeof r === 'string') : []), ...st.queue.map((t) => t.ref)]),
      songs: new Set(Array.isArray(saved?.songs) ? saved.songs.filter((r) => typeof r === 'string') : []),
      pending: Array.isArray(saved?.pending) ? saved.pending.filter((e) => e && typeof e.event_id === 'string') : [],
      inFlight: [], busy: false, again: false };
    if (session.personal) {
      notePersonalWave(id);
      if (!hubReachable()) playFromReserve(session);
    }
  }
  emit();
}

// the player's saved session is played on from a moment after the page is up: its wave is picked up with it
onListeningRestored(restorePlayerWave);
window.addEventListener('pagehide', persistWave);

function subscribe(fn: () => void) {
  subscribers.add(fn);
  return () => {
    subscribers.delete(fn);
  };
}

/** The playing wave's title (null — none), whether it is the listener's own («Моя волна», not one of a seed), and
 * the seed being started. */
export function useWave() {
  return useSyncExternalStore(subscribe, () => snapshot);
}

export const seedKey = (seed?: WaveSeedIn | null) => (seed?.by_artist ? 'artist:' : '') + (seed?.ref ?? seed?.nd_song_id ?? seed?.artist_ref ?? seed?.nd_artist_id ?? '');

type SeedTrack = { ref?: string | null; nd_song_id?: string | null; artist_ref?: string | null };
export function trackSeed(t: SeedTrack): WaveSeedIn | null {
  const ref = t.ref?.trim();
  if (ref && /^(dz|sp|ym|lib|nd):.+/.test(ref)) return { ref };
  const id = t.nd_song_id?.trim();
  if (id) return { nd_song_id: id };
  return ref && /^file:[^:]+:.+/.test(ref) ? { ref } : null;
}
export function artistSeed(t: SeedTrack): WaveSeedIn | null {
  const ref = t.artist_ref?.trim();
  if (ref && /^(dz|sp|ym|artist):.+/.test(ref)) return { artist_ref: ref };
  const track = trackSeed(t);
  return track && !track.ref?.startsWith('file:') ? { ...track, by_artist: true } : null;
}

const listenTrack = (t: WaveTrackOut): ListenTrack => ({
  ref: t.ref,
  nd_song_id: t.nd_song_id,
  library_track_id: t.library_track_id,
  title: t.title,
  artist: t.artists?.length ? t.artists.join(', ') : t.artist,
  cover_url: t.cover_url,
  cover_small_url: t.cover_small_url,
  album_ref: t.album_ref,
  artist_ref: t.artist_ref,
  artists: (t.artists?.length ? t.artists : [t.artist]).map((name) =>
    ({ name, ...(t.artists?.length && name === t.artist && t.artist_ref ? { ref: t.artist_ref } : {}) })),
  album: t.album_title ?? undefined, isrc: t.isrc ?? undefined,
  year: t.release_date ? Number(t.release_date.slice(0, 4)) || undefined : undefined,
  duration_s: t.duration_s,
});

function remember(s: Session, w: WaveOut) {
  for (const t of w.tracks) {
    s.refs.add(t.ref);
    if (t.nd_song_id) s.songs.add(t.nd_song_id);
  }
}

/** A finite queue on this device. Its actual plays still go to the normal history outbox. */
export function startOfflineWave(): boolean {
  const tracks = offlineWaveTracks().map(listenTrack).filter((track) => !ofHiddenArtist(track));
  if (!tracks.length) return false;
  end();
  listenAll(tracks, { shuffle: false, context: OFFLINE_WAVE, origin: 'offline_wave', page: '/' });
  return true;
}

function playFromReserve(s: Session): boolean {
  const state = getListenState();
  if (!s.personal || !waveReserveEnabled() || state.context !== s.context || !state.track) return false;
  const heard = new Set(state.queue.slice(0, state.index + 1).map((track) => track.ref));
  const nextUp = new Map(state.queue.slice(state.index + 1).filter((track) => waveAudio(track.ref))
    .map((track) => [track.ref, track]));
  for (const item of offlineWaveTracks()) {
    if (!heard.has(item.ref) && !nextUp.has(item.ref)) nextUp.set(item.ref, listenTrack(item));
  }
  s.usingReserve = true;
  for (const track of nextUp.values()) {
    s.refs.add(track.ref);
    if (track.nd_song_id) s.songs.add(track.nd_song_id);
  }
  replaceUpcoming([...nextUp.values()]);
  emit();
  return true;
}

/** Starts the user's own wave, or one from a track or an artist («Волна по треку»). `origin` — where it was started
 * (analytics only, the Hub keeps it with the session). */
export async function startWave(seed: WaveSeedIn | null | undefined, origin: WaveOrigin): Promise<boolean> {
  if (starting !== null) return false;
  if (!seed && !hubReachable()) {
    if (startOfflineWave()) return true;
    toast('Нет сохранённых треков для офлайн-волны', 'info');
    return false;
  }
  starting = seedKey(seed);
  emit();
  const stamp = listStamp();
  try {
    const tagFilter = !seed && Object.keys(draftTagFilter).length ? draftTagFilter : undefined;
    const w = await api.waveStart({ seed: seed ?? null, origin, client: 'pwa', ...(tagFilter ? { tag_filter: tagFilter } : {}) });
    // something else was started while the wave was being picked: that is what the listener wants now
    if (listStamp() !== stamp) return false;
    if (!w.tracks.length) {
      toast('Волна пока пустая: попробуйте чуть позже', 'error');
      return false;
    }
    const s: Session = { id: w.session_id, title: w.title, context: `wave:${w.session_id}`, personal: !w.seed, mode: w.mode,
      tagFilter: w.tag_filter ?? tagFilter ?? {},
      refs: new Set(), songs: new Set(), pending: [], inFlight: [], busy: false, again: false };
    remember(s, w);
    const tracks = w.tracks.map(listenTrack);
    // A wave is a new list even when its seed is already playing; listen() would only toggle pause.
    listenAll(tracks, { shuffle: false, context: s.context });
    if (getListenState().context === s.context) activate(s);
    else if (getListenState().pending?.context === s.context) pendingSession = s;
    return true;
  } catch (e) {
    if (listStamp() !== stamp) return false;
    if (!seed && e instanceof ApiError && e.status === 0 && startOfflineWave()) return true;
    // the user's own wave has nothing to start from: the artists are picked first, and the wave starts from there
    if (!seed && e instanceof ApiError && e.status === 409) navigate(tastePath('wave'));
    else toastError(e);
    return false;
  } finally {
    starting = null;
    emit();
  }
}

/** Switches the active personal wave's character mode immediately, rebuilding its upcoming queue. */
export function setWaveMode(mode: MixMode): boolean {
  const s = session;
  if (!s || !s.personal || s.usingReserve || !hubReachable()) return false;
  if (getListenState().context !== s.context) return false;
  s.mode = mode;
  s.pendingMode = mode;
  emit();
  void ask();
  return true;
}

/** Updates `yes`/`no` tag chips for the active personal wave (or saves them for the next wave start). */
export function setWaveTagFilter(nextFilter: WaveTagFilter): boolean {
  draftTagFilter = { ...nextFilter };
  const s = session;
  if (!s || !s.personal || s.usingReserve || !hubReachable() || getListenState().context !== s.context) {
    emit();
    return false;
  }
  s.tagFilter = { ...nextFilter };
  s.pendingTagFilter = { ...nextFilter };
  emit();
  void ask();
  return true;
}

/** The events since the last call and the refs still ahead go to the Hub; its picks replace them. */
async function ask() {
  const s = session;
  if (!s || !hubReachable()) return;
  if (s.busy) {
    s.again = true;
    return;
  }
  const wasReserve = s.usingReserve;
  s.busy = true;
  const played = s.pending.splice(0);
  const mode = s.pendingMode;
  s.pendingMode = undefined;
  const tagFilter = s.pendingTagFilter;
  s.pendingTagFilter = undefined;
  s.inFlight = played;
  persistWave();
  const st = getListenState();
  const queued = st.queue.slice(st.index + 1).map((t) => t.ref);
  try {
    const w = await api.waveNext(s.id, {
      played,
      queued,
      ...(mode ? { mode } : {}),
      ...(tagFilter !== undefined ? { tag_filter: tagFilter } : {}),
    });
    if (session !== s || getListenState().context !== s.context) return;
    s.personal = !w.seed;
    s.mode = w.mode;
    if (w.tag_filter) s.tagFilter = w.tag_filter;
    remember(s, w);
    emit();
    if (s.personal) notePersonalWave(s.id);
    if (s.usingReserve && (!wasReserve || !hubReachable())) return;
    const after = getListenState();
    const stillQueued = new Set(after.queue.slice(after.index + 1).map((t) => t.ref));
    const removed = new Set(queued.filter((ref) => !stillQueued.has(ref)));
    const heard = new Set(after.queue.slice(0, after.index + 1).filter((t) => !t.queued).map((t) => t.ref));
    const tracks = w.tracks.filter((t) => !removed.has(t.ref) && !heard.has(t.ref));
    if (tracks.length) {
      if (s.usingReserve) {
        s.usingReserve = false;
        emit();
      }
      replaceUpcoming(tracks.map(listenTrack));
    } else if (w.pending || w.tracks.length) {
      setTimeout(() => { if (session === s) void ask(); }, RETRY_MS);
    }
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      end(); // the session is over (a day without it): the queue plays out
    } else {
      s.pending.unshift(...played); // offline: with the next call
      if (mode && !s.pendingMode) s.pendingMode = mode;
      if (tagFilter !== undefined && s.pendingTagFilter === undefined) s.pendingTagFilter = tagFilter;
      if (session === s && e instanceof ApiError && e.status === 0 && !s.usingReserve) playFromReserve(s);
    }
  } finally {
    s.inFlight = [];
    persistWave();
    s.busy = false;
    if (s.again && session === s) {
      s.again = false;
      void ask();
    }
  }
}

function activate(s: Session) {
  session = s;
  if (s.personal) notePersonalWave(s.id);
  emit();
}

function end() {
  session = null;
  emit();
}

subscribeListening(() => {
  const st = getListenState();
  if (pendingSession && st.pending?.context !== pendingSession.context) {
    const nextSession = pendingSession;
    pendingSession = null;
    if (st.context === nextSession.context) activate(nextSession);
  }
  const s = session;
  if (s && (!st.track || st.context !== s.context)) return end();
  if (st.track && st.phase === 'error' && (st.context === OFFLINE_WAVE || s?.usingReserve)
      && st.index + 1 < st.queue.length) {
    queueMicrotask(() => {
      const current = getListenState();
      if (current.track === st.track && current.phase === 'error' && !current.pending) next();
    });
  }
  // A quick skip can exhaust the queue without producing a playback start event.
  if (!s || st.context !== s.context || !st.track || st.track.queued || st.track === s.refillAt
    || st.index + 1 < st.queue.length) return;
  s.refillAt = st.track;
  queueMicrotask(() => { if (session === s && getListenState().context === s.context) void ask(); });
});

onPlayEvent((e) => {
  if (e.kind === 'start' && e.ref && (e.context === OFFLINE_WAVE || (session?.personal && e.context === session.context))) heardWaveTrack(e.ref);
  if (e.context === 'queue') return;
  if (e.kind === 'progress' || e.kind === 'interrupted' || e.kind === 'error') return;
  if ((e.target_type && e.target_type !== 'track') || e.reverts_event_id) return;
  const s = session;
  if (!s) return;
  if (getListenState().context !== s.context) return end();
  if (!(e.ref && s.refs.has(e.ref)) && !(e.nd_song_id && s.songs.has(e.nd_song_id))) return;
  s.pending.push(e);
  persistWave();
  if (e.kind === 'start' || e.kind === 'like' || e.kind === 'dislike') void ask();
});

onHubReach((reachable) => { if (!reachable && session) playFromReserve(session); });
const reconnectWave = () => {
  const s = session;
  if (!s || getListenState().context !== s.context || !hubReachable()) return;
  void ask();
};
onHubBack(reconnectWave);
hubEvents.on('reconnect', () => { if (session?.usingReserve) reconnectWave(); });
