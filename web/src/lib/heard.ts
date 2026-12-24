import type { DBSchema } from 'idb';
import { useSyncExternalStore } from 'react';
import { api, listenStreamUrl } from '../api/client';
import type { ListenOut } from '../api/types';
import { cachedAudioBlob, clearAudioBlobs, openAudioBlob, releaseAudioBlob } from './audioBlobs';
import { readFile, removeFile, removeFolder, roomRanOut, writeFile } from './deviceFiles';
import { cantPlayType } from './formats';
import { createCachedDb } from './idb';
import { fileReplaced as keptFileReplaced, isKeptRef, offlineSupported } from './offline';
import { hubReachable } from './reach';
import type { LikeTarget } from './stars';

/** «Кеш прослушанного»: recently played tracks kept in OPFS (`heard/`) so replaying them starts immediately
 * and works offline, separate from pinned offline lists (`lib/offline.ts`). Evicts oldest non-favorite tracks first
 * once the user's configured storage limit is reached. */

const DB = 'homemusic-heard';
const LEGACY_CACHE = 'hm-heard-v1';
const LIMIT_KEY = 'hm-heard-limit-gb';
export const HEARD_LIMITS_GB = [0, 1, 2, 5, 10, 20, 50] as const;
const DEFAULT_GB = 5;
const WAIT_MS = 5000; // let playback start first before writing the local copy

interface HeardTrack {
  ref: string; // playback ref (`lib:<id>` for library tracks)
  alias: string; // row's ref
  info: ListenOut;
  like: LikeTarget;
  songId: string | null;
  size: number;
  type?: string;
  at: number; // last heard timestamp
}

interface QueuedHeardItem {
  ref: string;
  alias: string;
  like: LikeTarget;
  songId: string | null;
  uid: string | null;
  cancelled?: boolean;
}

const index = new Map<string, HeardTrack>();
const byAlias = new Map<string, string>();
const queue: QueuedHeardItem[] = [];
const pendingTimers = new Map<string, number>();
let running = false;
let activeFetch: AbortController | null = null;
let activeItem: QueuedHeardItem | null = null;
let pausedUntil = 0;
let resumeTimer: number | undefined;
let version = 0;
let ready: Promise<void> | null = null;
const subs = new Set<() => void>();
const emit = () => {
  version++;
  subs.forEach((f) => f());
};
const subscribe = (cb: () => void) => {
  subs.add(cb);
  return () => void subs.delete(cb);
};

interface HeardSchema extends DBSchema {
  tracks: { key: string; value: HeardTrack };
}

const heardDb = createCachedDb<HeardSchema>(DB, 1, (db) => {
  db.createObjectStore('tracks', { keyPath: 'ref' });
});

function put(h: HeardTrack) {
  index.set(h.ref, h);
  byAlias.set(h.alias, h.ref);
}

/** Verify IndexedDB entries against OPFS `'heard'` files and purge legacy Cache Storage bucket once. */
async function reconcileHeard() {
  if (typeof caches !== 'undefined') {
    await caches.delete(LEGACY_CACHE).catch((e) => console.debug('heard: legacy cache delete failed', e));
  }
  const all = [...index.values()];
  const gone: string[] = [];
  for (const h of all) {
    try {
      const file = await readFile('heard', h.ref);
      if (!file || file.size !== h.size || cantPlayType(h.type)) gone.push(h.ref);
    } catch (e) {
      console.debug('heard: reconcile read skipped', h.ref, e);
    }
  }
  if (!gone.length) return;
  for (const ref of gone) await drop(ref);
  emit();
}

/** Reads what was kept (once). */
export function initHeard(): Promise<void> {
  if (!offlineSupported()) return Promise.resolve();
  ready ??= (async () => {
    try {
      for (const h of await heardDb.run((db) => db.getAll('tracks'))) put(h);
    } catch (e) {
      console.warn('heard: what was kept could not be read', e);
    }
    emit();
    void reconcileHeard().catch((e) => console.debug('heard reconcile failed', e));
  })();
  return ready;
}

function heardLimit(): number {
  try {
    const v = Number(localStorage.getItem(LIMIT_KEY));
    if (localStorage.getItem(LIMIT_KEY) !== null && Number.isFinite(v) && v >= 0) return v * 2 ** 30;
  } catch { /* storage unavailable */ }
  return DEFAULT_GB * 2 ** 30;
}

export function setHeardLimit(gb: number) {
  try { localStorage.setItem(LIMIT_KEY, String(gb)); } catch { /* storage unavailable */ }
  emit();
  void evict();
}

const uidOf = (file: { uid?: string | null } | null | undefined) => file?.uid ?? null;

/** The copy is the track's file (a track that does not say its file is taken to be the same), or the Hub cannot be
 * reached (the old file is better than none). */
export function heardPlays(ref: string, file?: { uid?: string | null } | null, audioRef?: string | null): boolean {
  const h = index.get(ref);
  if (!h || cantPlayType(h.type)) return false;
  const uid = uidOf(file);
  return !hubReachable() || (uid ? (!h.info.file_uid || h.info.file_uid === uid) : !audioRef || h.info.audio_ref === audioRef);
}

/** What the Hub said of the file when it was kept: the player shows it when the Hub cannot be asked. */
export const heardInfo = (ref: string): ListenOut | null => index.get(ref)?.info ?? null;

/** Synchronous lookup of an already-opened heard audio `blob:` URL. */
export const heardAudioUrl = (ref: string): string | undefined => cachedAudioBlob('heard', ref);

/** Open a heard track's OPFS file on demand as a `blob:` URL. */
export async function openHeard(ref: string): Promise<string | null> {
  const h = index.get(ref);
  if (!h) return null;
  const result = await openAudioBlob('heard', ref, h.type, h.size);
  if (result.status === 'ok') return result.url;
  if (result.status === 'missing') {
    await drop(ref);
    emit();
  } else {
    console.warn('heard: OPFS file could not be read', ref, result.error);
  }
  return null;
}

/** Drop a corrupt or unplayable heard copy. */
export async function dropHeard(ref: string): Promise<void> {
  await drop(ref);
  emit();
}

/** A track is played (or is next): touched if it is kept, else fetched — once it has had its moment to start. */
export function noteHeard(ref: string, alias: string, like: LikeTarget, songId: string | null, file?: { uid?: string | null } | null,
  audioRef?: string | null, now = false) {
  if (!offlineSupported() || ref.startsWith('upload:') || heardLimit() === 0) return;
  void initHeard().then(() => {
    const h = index.get(ref);
    if (h && heardPlays(ref, file, audioRef)) {
      const next = { ...h, at: Date.now(), like, songId: songId ?? h.songId };
      put(next);
      void heardDb.run((db) => db.put('tracks', next)).catch((e) => console.debug('heard store write failed', e));
      return;
    }
    if (isKeptRef(ref) || isKeptRef(alias) || queue.some((q) => q.ref === ref) || pendingTimers.has(ref)) return;
    const item: QueuedHeardItem = { ref, alias, like, songId, uid: uidOf(file) };
    const timer = window.setTimeout(() => {
      pendingTimers.delete(ref);
      if (!item.cancelled && !queue.some((q) => q.ref === ref)) queue.push(item);
      void pump();
    }, now ? 0 : WAIT_MS);
    pendingTimers.set(ref, timer);
  });
}

function scheduleResume() {
  if (resumeTimer !== undefined || !queue.length) return;
  const delay = Math.max(0, pausedUntil - Date.now());
  resumeTimer = window.setTimeout(() => {
    resumeTimer = undefined;
    void pump();
  }, delay);
}

/** Abort any active background heard-cache download and hold off briefly so live playback/shuffle gets the link. */
export function pauseHeard(ms = 15_000) {
  pausedUntil = Math.max(pausedUntil, Date.now() + ms);
  activeFetch?.abort();
  if (resumeTimer !== undefined) {
    window.clearTimeout(resumeTimer);
    resumeTimer = undefined;
  }
  if (queue.length) scheduleResume();
}

async function pump() {
  if (running) return;
  if (Date.now() < pausedUntil) {
    scheduleResume();
    return;
  }
  running = true;
  try {
    while (queue.length && hubReachable()) {
      if (Date.now() < pausedUntil) {
        scheduleResume();
        break;
      }
      const q = queue.shift();
      if (!q) break;
      if (q.cancelled) continue;
      const ctl = new AbortController();
      activeFetch = ctl;
      activeItem = q;
      try {
        await fetchOne(q.ref, q.alias, q.like, q.songId, ctl.signal);
      } catch (e) {
        if (ctl.signal.aborted && !q.cancelled && Date.now() < pausedUntil) {
          if (!queue.some((item) => item.ref === q.ref)) queue.unshift(q);
          scheduleResume();
          break;
        }
        if (roomRanOut(e)) {
          queue.length = 0;
          break;
        }
        if (!q.cancelled) console.info('heard: not kept', q.ref, e);
      } finally {
        if (activeFetch === ctl) {
          activeFetch = null;
          activeItem = null;
        }
      }
    }
  } finally {
    running = false;
  }
}

async function fetchOne(ref: string, alias: string, like: LikeTarget, songId: string | null, signal: AbortSignal) {
  const info = await api.listen(ref, signal, undefined, true);
  // `X-HomeMusic-Prefetch`: no listen of its own (the Hub counts a stream as one)
  const res = await fetch(listenStreamUrl(ref, undefined, info.file_uid), { signal, credentials: 'include', headers: { 'X-HomeMusic-Prefetch': '1' } });
  if (!res.ok) throw new Error(`сервер ответил ${res.status}`);
  const blob = await res.blob();
  if (!blob.size) throw new Error('пустой файл');
  const type = res.headers.get('content-type') || 'audio/mpeg';
  const audioRef = res.headers.get('x-homemusic-audio-ref');
  await writeFile('heard', ref, blob);
  releaseAudioBlob('heard', ref);
  const h: HeardTrack = { ref, alias, info: { ...info, audio_ref: audioRef }, like, songId, size: blob.size, type, at: Date.now() };
  await heardDb.run((db) => db.put('tracks', h));
  // the same track kept under another address (heard from the catalog, now the library's): one copy of it is enough
  const before = byAlias.get(alias);
  put(h);
  if (before && before !== ref) await drop(before);
  void navigator.storage?.persist?.().catch((e) => console.debug('storage persist failed', e));
  emit();
  await evict();
}

/** Past the limit: the longest unheard go, the ones neither liked nor in a playlist first. */
async function evict() {
  const limit = heardLimit();
  let total = [...index.values()].reduce((n, h) => n + h.size, 0);
  if (total <= limit) return;
  const [{ isLiked }, { inPlaylists }] = await Promise.all([import('./stars'), import('./inPlaylists')]);
  const valued = (h: HeardTrack) => isLiked(h.like) || inPlaylists(h.songId) || isKeptRef(h.alias);
  const order = [...index.values()].sort((a, b) => Number(valued(a)) - Number(valued(b)) || a.at - b.at);
  for (const h of order) {
    if (total <= limit) break;
    await drop(h.ref);
    total -= h.size;
  }
  emit();
}

async function drop(ref: string) {
  const h = index.get(ref);
  if (!h) return;
  index.delete(ref);
  if (byAlias.get(h.alias) === ref) byAlias.delete(h.alias);
  releaseAudioBlob('heard', ref);
  try {
    await removeFile('heard', ref);
    await heardDb.run((db) => db.delete('tracks', ref));
  } catch (e) {
    console.debug('heard: drop failed', ref, e);
  }
}

function matchesReplacedTrack(ref: string, alias: string, track: { ref?: string | null; library_track_id?: number | null }): boolean {
  const libRef = track.library_track_id != null ? `lib:${track.library_track_id}` : null;
  return Boolean(
    (track.ref && (ref === track.ref || alias === track.ref))
    || (libRef && (ref === libRef || alias === libRef)),
  );
}

/** The file of a track was put another in its place: its copy here goes (the next listen fetches the new one). */
function heardFileReplaced(track: { ref?: string | null; library_track_id?: number | null }) {
  for (const [pendingRef, timer] of pendingTimers) {
    if (matchesReplacedTrack(pendingRef, pendingRef, track)) {
      window.clearTimeout(timer);
      pendingTimers.delete(pendingRef);
    }
  }
  for (let i = queue.length - 1; i >= 0; i--) {
    if (matchesReplacedTrack(queue[i].ref, queue[i].alias, track)) {
      queue[i].cancelled = true;
      queue.splice(i, 1);
    }
  }
  if (activeItem && matchesReplacedTrack(activeItem.ref, activeItem.alias, track)) {
    activeItem.cancelled = true;
    activeFetch?.abort();
  }
  const refs = [...index.values()]
    .filter((h) => matchesReplacedTrack(h.ref, h.alias, track))
    .map((h) => h.ref);
  if (!refs.length) return;
  void Promise.all(refs.map(drop)).then(emit);
}

/** The file of a track was put another in its place here (`FindFile`, «Качество звука»): what the device has of it,
 * kept or heard, is fetched anew. */
export function fileReplaced(track: { ref?: string | null; library_track_id?: number | null }) {
  keptFileReplaced(track);
  heardFileReplaced(track);
}

export async function clearHeard() {
  pausedUntil = 0;
  if (resumeTimer !== undefined) {
    window.clearTimeout(resumeTimer);
    resumeTimer = undefined;
  }
  for (const timer of pendingTimers.values()) window.clearTimeout(timer);
  pendingTimers.clear();
  if (activeItem) activeItem.cancelled = true;
  activeFetch?.abort();
  activeFetch = null;
  activeItem = null;
  index.clear();
  byAlias.clear();
  queue.length = 0;
  clearAudioBlobs('heard');
  try {
    await heardDb.run((db) => db.clear('tracks'));
    await removeFolder('heard');
    if (typeof caches !== 'undefined') await caches.delete(LEGACY_CACHE);
  } catch (e) {
    console.warn('heard: could not clear', e);
  }
  emit();
}

/** The track (by the ref a row has, or the library's id) is on the device from listening. */
export function heardRef(ref: string, libraryId?: number | null): string | undefined {
  if (index.has(ref)) return ref;
  const lib = libraryId == null ? undefined : `lib:${libraryId}`;
  return byAlias.get(ref) ?? (lib && index.has(lib) ? lib : undefined);
}

const isHeard = (ref: string, libraryId?: number | null): boolean => heardRef(ref, libraryId) !== undefined;

export function useHeard(ref: string, libraryId?: number | null): boolean {
  useSyncExternalStore(subscribe, () => version, () => 0);
  return isHeard(ref, libraryId);
}

export function useHeardUsage(): { count: number; bytes: number; limit: number } {
  useSyncExternalStore(subscribe, () => version, () => 0);
  return { count: index.size, bytes: [...index.values()].reduce((n, h) => n + h.size, 0), limit: heardLimit() };
}
