import { ApiError, api } from '../api/client';
import type { PlayEventIn, WaveOut, WaveSeedIn, WaveTrackOut } from '../api/types';
import { ofHiddenArtist } from './dislikes';
import { getListenState, listStamp, subscribeListening } from './listen';
import { appendAutoplay, clearUpcomingAutoplay, replaceAutoplay } from './listenQueue';
import { isUpload, type ListenTrack } from './listenTrack';
import { isFilteredListId } from './playbackModes';
import { onPlayEvent } from './plays';
import { hubReachable } from './reach';

/** Continuous autoplay after any finite list ends (playlist, album, Liked, search track, artist…).
 *
 * Pre-warms a multi-seed autoplay session (`POST /api/wave/start` with `autoplay: true`) as soon as
 * 1 or fewer original tracks remain in the queue, so playback transitions smoothly without a gap or
 * mobile autoplay lock. Finished autoplay tracks are streamed only and never auto-downloaded to disk. */

const RETRY_MS = 4000;
const SEED_MAX = 20;
const EXCLUDE_MAX = 180;

interface AutoplaySession {
  id: string;
  stamp: number;
  label: string;
  refs: Set<string>;
  songs: Set<string>;
  pending: PlayEventIn[];
  inFlight: PlayEventIn[];
  busy: boolean;
  again: boolean;
  refillAt?: ListenTrack;
}

let session: AutoplaySession | null = null;
let startingStamp: number | null = null;
let failedStamp: number | null = null;
let generation = 0;

function trackRefForSeed(t: ListenTrack): string {
  if (t.nd_song_id) return `nd:${t.nd_song_id}`;
  if (t.library_track_id != null && !t.ref.startsWith('file:')) return `lib:${t.library_track_id}`;
  return t.ref;
}

function asAutoplayTrack(t: WaveTrackOut, sessionId: string, label: string): ListenTrack {
  return {
    ref: t.ref,
    nd_song_id: t.nd_song_id,
    library_track_id: t.library_track_id,
    autoplay: { session: sessionId, label },
    title: t.title,
    artist: t.artists?.length ? t.artists.join(', ') : t.artist,
    cover_url: t.cover_url,
    cover_small_url: t.cover_small_url,
    album_ref: t.album_ref,
    artist_ref: t.artist_ref,
    artists: (t.artists?.length ? t.artists : [t.artist]).map((name) =>
      ({ name, ...(t.artists?.length && name === t.artist && t.artist_ref ? { ref: t.artist_ref } : {}) })),
    album: t.album_title ?? undefined,
    isrc: t.isrc ?? undefined,
    year: t.release_date ? Number(t.release_date.slice(0, 4)) || undefined : undefined,
    duration_s: t.duration_s,
  };
}

function remember(s: AutoplaySession, w: WaveOut) {
  for (const t of w.tracks) {
    s.refs.add(t.ref);
    if (t.nd_song_id) s.songs.add(t.nd_song_id);
  }
}

function reset() {
  generation++;
  session = null;
  startingStamp = null;
  failedStamp = null;
}

function buildSeed(queue: readonly ListenTrack[], listId: string | null): WaveSeedIn | null {
  const own = queue.filter((t) => !t.autoplay && !t.queued && !isUpload(t));
  if (!own.length) return null;
  const tracks = Array.from(new Set(own.slice(-SEED_MAX).map(trackRefForSeed)));
  const exclude = Array.from(new Set([
    ...own.slice(-EXCLUDE_MAX).map((t) => t.ref),
    ...own.slice(-EXCLUDE_MAX).map(trackRefForSeed),
  ])).slice(0, EXCLUDE_MAX);

  let playlist_id: number | null = null;
  if (listId?.startsWith('playlist:')) {
    const raw = listId.slice('playlist:'.length);
    if (/^\d+$/.test(raw)) playlist_id = Number(raw);
  }

  return {
    tracks,
    exclude,
    ...(playlist_id != null ? { playlist_id } : {}),
  };
}

async function prewarm(stamp: number) {
  const st = getListenState();
  if (!st.track || !st.autoplay || st.repeat !== 'off' || !hubReachable()) return;
  const seed = buildSeed(st.queue, st.listId);
  if (!seed) return;
  const mine = ++generation;
  startingStamp = stamp;
  try {
    const w = await api.waveStart({ seed, autoplay: true, origin: 'autoplay', client: 'pwa' });
    const after = getListenState();
    if (mine !== generation || listStamp() !== stamp || !after.autoplay || after.repeat !== 'off' || !after.track) return;
    const label = w.title || 'Похожие треки';
    const nextSession: AutoplaySession = {
      id: w.session_id,
      stamp,
      label,
      refs: new Set(),
      songs: new Set(),
      pending: [],
      inFlight: [],
      busy: false,
      again: false,
    };
    remember(nextSession, w);
    session = nextSession;
    const tracks = w.tracks
      .map((t) => asAutoplayTrack(t, w.session_id, label))
      .filter((t) => !ofHiddenArtist(t));
    if (tracks.length) appendAutoplay(tracks);
    else if (w.pending) setTimeout(() => { if (session === nextSession) void ask(); }, RETRY_MS);
  } catch (e) {
    if (mine === generation && listStamp() === stamp) {
      failedStamp = stamp;
      console.debug('autoplay: failed to start', e);
    }
  } finally {
    if (startingStamp === stamp) startingStamp = null;
  }
}

async function ask() {
  const s = session;
  const st = getListenState();
  if (!s || !hubReachable() || !st.autoplay || st.repeat !== 'off' || listStamp() !== s.stamp) return;
  if (s.busy) {
    s.again = true;
    return;
  }
  s.busy = true;
  const played = s.pending.splice(0);
  s.inFlight = played;
  const queued = st.queue.slice(st.index + 1).filter((t) => !!t.autoplay).map((t) => t.ref);
  try {
    const w = await api.waveNext(s.id, { played, queued });
    const after = getListenState();
    if (session !== s || listStamp() !== s.stamp || !after.autoplay || after.repeat !== 'off') return;
    remember(s, w);
    const stillQueued = new Set(after.queue.slice(after.index + 1).filter((t) => !!t.autoplay).map((t) => t.ref));
    const removed = new Set(queued.filter((ref) => !stillQueued.has(ref)));
    const heard = new Set(after.queue.slice(0, after.index + 1).filter((t) => !t.queued).map((t) => t.ref));
    const tracks = w.tracks
      .filter((t) => !removed.has(t.ref) && !heard.has(t.ref))
      .map((t) => asAutoplayTrack(t, s.id, s.label))
      .filter((t) => !ofHiddenArtist(t));
    if (tracks.length) replaceAutoplay(tracks);
    else if (w.pending || w.tracks.length) {
      setTimeout(() => { if (session === s) void ask(); }, RETRY_MS);
    }
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      session = null;
    } else {
      s.pending.unshift(...played);
    }
  } finally {
    s.inFlight = [];
    s.busy = false;
    if (s.again && session === s) {
      s.again = false;
      void ask();
    }
  }
}

subscribeListening(() => {
  const st = getListenState();
  const stamp = listStamp();

  if (!st.track || st.context.startsWith('wave:') || st.context.startsWith('continuous:') || isUpload(st.track) || isFilteredListId(st.listId)) {
    if (session || startingStamp !== null) reset();
    return;
  }
  if (!st.autoplay || st.repeat !== 'off') {
    if (session || startingStamp !== null) {
      reset();
      clearUpcomingAutoplay();
    }
    return;
  }
  if (session && session.stamp !== stamp) reset();
  if (failedStamp !== null && failedStamp !== stamp) failedStamp = null;

  const upcomingOwn = st.queue.slice(st.index + 1).filter((t) => !t.autoplay && !t.unavailable).length;
  const upcomingAuto = st.queue.slice(st.index + 1).filter((t) => !!t.autoplay && !t.unavailable).length;

  // Pre-warm as soon as 1 or fewer original tracks remain in the queue (works for 1-track plays too).
  if (!session && startingStamp !== stamp && failedStamp !== stamp && upcomingOwn <= 1 && upcomingAuto === 0 && hubReachable()) {
    queueMicrotask(() => {
      if (listStamp() === stamp && !session && startingStamp !== stamp) void prewarm(stamp);
    });
    return;
  }

  // Keep infinite tail topped up when the listener skips rapidly through autoplay tracks.
  const s = session;
  if (s && st.track.autoplay?.session === s.id && st.track !== s.refillAt && upcomingAuto <= 1) {
    s.refillAt = st.track;
    queueMicrotask(() => { if (session === s && listStamp() === s.stamp) void ask(); });
  }
});

onPlayEvent((e) => {
  if (e.context === 'queue') return;
  if (e.kind === 'progress' || e.kind === 'interrupted' || e.kind === 'error') return;
  if ((e.target_type && e.target_type !== 'track') || e.reverts_event_id) return;
  const s = session;
  if (!s || listStamp() !== s.stamp) return;
  if (!(e.ref && s.refs.has(e.ref)) && !(e.nd_song_id && s.songs.has(e.nd_song_id))) return;
  s.pending.push(e);
  if (e.kind === 'start' || e.kind === 'like' || e.kind === 'dislike') void ask();
});
