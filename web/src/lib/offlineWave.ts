import { useSyncExternalStore } from 'react';
import { api, apiSessionSignal, errorMessage, listenStreamUrl } from '../api/client';
import type { ListenOut, WaveTrackOut } from '../api/types';
import { cachedAudioBlob, clearAudioBlobs, isAudioBlobPinned, openAudioBlob, releaseAudioBlob } from './audioBlobs';
import { readFile, removeFile, writeFile } from './deviceFiles';
import { cantPlayType } from './formats';
import { offlineSupported } from './offline';
import { hubFetch, hubReachable, onHubBack } from './reach';

/** Offline reserve for «Моя волна»: stores audio in OPFS (`wave/`) instead of Cache Storage so iOS WebKit
 * never hits Cache Storage limits or requires Service Worker Range-slicing. */

export const OFFLINE_WAVE = 'wave:offline';
export const WAVE_SIZES = [0, 10, 20, 30] as const;
type WaveSize = (typeof WAVE_SIZES)[number];
export const waveBudget = (size: WaveSize) => size * 12 * 1024 * 1024;
const LEGACY_CACHE = 'hm-wave-audio-v1';
const KEY = 'hm-offline-wave:';
const RETRY_MS = 5 * 60 * 1000;
const RECENT_LIMIT = 120;

interface Entry { track: WaveTrackOut; info: ListenOut; bytes: number; type?: string }
interface Saved { size: WaveSize; entries: Entry[]; recent: string[] }
interface Scope { account: number; session?: string; attemptedAt: number; job?: AbortController; primed?: ServiceWorker }

const EMPTY: Saved = { size: 0, entries: [], recent: [] };
let scope: Scope | null = null;
let saved = EMPTY;
let problem: string | null = null;
let version = 0;
const listeners = new Set<() => void>();

const emit = () => { version++; listeners.forEach((fn) => fn()); };
const subscribe = (fn: () => void) => {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
};
const fileKey = (account: number, ref: string) => `${account}:${ref}`;
const isUnplayed = (entry: Entry) => !saved.recent.includes(entry.track.ref);
const space = () => saved.entries.reduce((sum, entry) => sum + entry.bytes, 0);

function read(account: number): Saved {
  try {
    const data = JSON.parse(localStorage.getItem(KEY + account) ?? 'null') as Saved | null;
    if (data && WAVE_SIZES.includes(data.size) && Array.isArray(data.entries) && Array.isArray(data.recent)) {
      return { size: data.size,
        entries: data.entries.filter((entry) => typeof entry?.track?.ref === 'string' && !!entry.info
          && Number.isFinite(entry.bytes) && entry.bytes > 0),
        recent: data.recent.filter((ref) => typeof ref === 'string').slice(0, RECENT_LIMIT) };
    }
  } catch { /* The browser may have cleared storage. */ }
  return EMPTY;
}

function write(active: Scope, data: Saved) {
  if (scope !== active) return;
  localStorage.setItem(KEY + active.account, JSON.stringify(data));
  saved = data;
  emit();
}

async function withLock(active: Scope, run: () => Promise<void>, ifAvailable = false) {
  if (navigator.locks) {
    await navigator.locks.request(KEY + active.account, { ifAvailable }, async (lock) => {
      if (lock) await run();
    });
  } else {
    await run();
  }
}

async function deleteEntryFile(account: number, ref: string) {
  const key = fileKey(account, ref);
  releaseAudioBlob('wave', key);
  await removeFile('wave', key).catch((e) => console.debug('offline wave: file delete failed', key, e));
}

/** Remove spent entries first. A smaller user-selected limit can also remove old unplayed entries. */
async function fit(active: Scope, count: number, bytes: number, resize: boolean) {
  let total = space();
  const kept = [...saved.entries];
  const removed: Entry[] = [];
  while (kept.length > count || total > bytes) {
    // Keep the most recent and actively pinned track available so reconnect refreshes never drop live playback.
    let at = kept.findIndex((entry) => !isUnplayed(entry)
      && entry.track.ref !== saved.recent[0]
      && !isAudioBlobPinned('wave', fileKey(active.account, entry.track.ref)));
    if (at === -1 && resize) at = kept.findIndex((entry) => !isAudioBlobPinned('wave', fileKey(active.account, entry.track.ref)));
    if (at === -1) return false;
    const [entry] = kept.splice(at, 1);
    removed.push(entry);
    total -= entry.bytes;
  }
  if (removed.length) {
    write(active, { ...saved, entries: kept });
    for (const entry of removed) await deleteEntryFile(active.account, entry.track.ref);
  }
  return true;
}

async function checkFiles(active: Scope) {
  await withLock(active, async () => {
    if (scope !== active) return;
    if (typeof caches !== 'undefined') {
      await caches.delete(LEGACY_CACHE).catch((e) => console.debug('offline wave: legacy cache delete failed', e));
    }
    saved = read(active.account);
    const verified: Entry[] = [];
    for (const entry of saved.entries) {
      if (cantPlayType(entry.type)) {
        await deleteEntryFile(active.account, entry.track.ref);
        continue;
      }
      try {
        const file = await readFile('wave', fileKey(active.account, entry.track.ref));
        if (file && file.size === entry.bytes) verified.push(entry);
      } catch (e) {
        console.debug('offline wave: reconcile read skipped', entry.track.ref, e);
        verified.push(entry);
      }
    }
    if (scope !== active) return;
    if (verified.length !== saved.entries.length) write(active, { ...saved, entries: verified });
    await fit(active, saved.size, waveBudget(saved.size), true);
  });
}

export function setOfflineWaveAccount(account: number | null, clearPrevious = false) {
  if (scope?.account === account || (!scope && account == null)) return;
  const previous = scope;
  if (previous) {
    previous.job?.abort();
    if (clearPrevious || (account != null && previous.account !== account)) {
      const prevEntries = read(previous.account).entries;
      void withLock(previous, async () => {
        if (scope?.account === previous.account) return;
        localStorage.removeItem(KEY + previous.account);
        for (const entry of prevEntries) await deleteEntryFile(previous.account, entry.track.ref);
        clearAudioBlobs('wave');
        if (typeof caches !== 'undefined') {
          await caches.delete(LEGACY_CACHE).catch((e) => console.debug('offline wave: legacy cache delete failed', e));
        }
      }).catch(console.warn);
    }
  }
  scope = account != null && offlineSupported() ? { account, attemptedAt: 0 } : null;
  saved = scope ? read(scope.account) : EMPTY;
  problem = null;
  emit();
  if (scope) void checkFiles(scope).then(() => refreshWaveReserve()).catch(console.warn);
}

// On the first launch /me may finish before the new worker claims the page. Warm its offline copy as soon as it can.
function warmOfflineIdentity(active: Scope) {
  const controller = navigator.serviceWorker.controller;
  if (!controller || controller === active.primed) return;
  active.primed = controller;
  void api.me(apiSessionSignal()).catch(() => { if (active.primed === controller) active.primed = undefined; });
}

export function useWaveReserve() {
  useSyncExternalStore(subscribe, () => version, () => 0);
  return { size: saved.size, ready: saved.entries.filter(isUnplayed).length, bytes: space(),
    busy: !!scope?.job, problem };
}

export const offlineWaveTracks = (): WaveTrackOut[] => saved.size ? saved.entries.filter(isUnplayed).map((entry) => entry.track) : [];
export const waveReserveEnabled = () => saved.size > 0;

export function waveAudio(ref: string): { key: string; url?: string; info: ListenOut } | null {
  const entry = saved.entries.find((e) => e.track.ref === ref);
  if (!scope || !saved.size || !entry || cantPlayType(entry.type)) return null;
  const key = fileKey(scope.account, ref);
  return { key, url: cachedAudioBlob('wave', key), info: entry.info };
}

export async function openWaveAudio(key: string): Promise<string | null> {
  if (!scope) return null;
  const prefix = `${scope.account}:`;
  if (!key.startsWith(prefix)) return null;
  const ref = key.slice(prefix.length);
  const entry = saved.entries.find((e) => e.track.ref === ref);
  if (!entry) return null;
  const result = await openAudioBlob('wave', key, entry.type, entry.bytes);
  if (result.status === 'ok') return result.url;
  if (result.status === 'missing') await dropWaveAudio(key);
  else console.warn('offline wave: OPFS file could not be read', key, result.error);
  return null;
}

export async function dropWaveAudio(key: string): Promise<void> {
  const active = scope;
  if (!active) return;
  const prefix = `${active.account}:`;
  if (!key.startsWith(prefix)) return;
  const ref = key.slice(prefix.length);
  await deleteEntryFile(active.account, ref);
  const latest = read(active.account);
  const next = latest.entries.filter((e) => e.track.ref !== ref);
  if (next.length !== latest.entries.length) write(active, { ...latest, entries: next });
}

export async function setWaveReserveSize(size: WaveSize) {
  const active = scope;
  if (!active) return;
  active.job?.abort();
  active.job = undefined;
  active.attemptedAt = 0;
  problem = null;
  try {
    // Persist the new limit immediately so a downloader in another tab stops on its next check.
    write(active, { ...read(active.account), size });
    if (size) void navigator.storage?.persist?.().catch((e) => console.debug('storage persist failed', e));
    await checkFiles(active);
    if (scope === active && saved.size) await refreshWaveReserve(true);
  } catch (e) {
    if (scope === active) { problem = errorMessage(e); emit(); }
  }
}

export function heardWaveTrack(ref: string) {
  const active = scope;
  if (!active || !saved.size || saved.recent[0] === ref) return;
  try {
    const data = read(active.account);
    if (!data.size) return;
    write(active, { ...data, recent: [ref, ...data.recent.filter((old) => old !== ref)].slice(0, RECENT_LIMIT) });
    void refreshWaveReserve();
  } catch (e) { console.warn('offline wave: could not remember a played track', e); }
}

export function notePersonalWave(session: string) {
  if (scope && scope.session !== session) {
    scope.session = session;
    scope.attemptedAt = 0;
  }
  void refreshWaveReserve();
}

async function download(active: Scope, track: WaveTrackOut, signal: AbortSignal, limit: number) {
  const ref = track.library_track_id ? `lib:${track.library_track_id}` : track.ref;
  const info = await api.listen(ref, signal, undefined, true);
  const response = await hubFetch(listenStreamUrl(ref), { signal, background: true, cache: 'no-store', credentials: 'include', headers: {
    'X-HomeMusic-Account': String(active.account), 'X-HomeMusic-Prefetch': '1',
  } });
  if (response.status !== 200 || !response.body) throw new Error('Не удалось скачать аудио целиком');
  const declared = Number(response.headers.get('content-length'));
  if (declared > limit) {
    await response.body.cancel();
    return null;
  }
  const reader = response.body.getReader();
  const chunks: Uint8Array<ArrayBuffer>[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > limit) { await reader.cancel(); return null; }
    chunks.push(value as Uint8Array<ArrayBuffer>);
  }
  if (!size || (declared && declared !== size && !response.headers.get('content-encoding'))) throw new Error('Аудиофайл скачался не полностью');
  const type = response.headers.get('content-type') ?? 'audio/mpeg';
  return { info, type, blob: new Blob(chunks, { type }) };
}

export async function refreshWaveReserve(force = false) {
  const active = scope;
  if (!active || !saved.size || !hubReachable() || document.hidden || active.job) return;
  warmOfflineIdentity(active);
  if (!force && (saved.entries.filter(isUnplayed).length >= saved.size / 2
    || Date.now() - active.attemptedAt < RETRY_MS)) return;
  const job = new AbortController();
  const signal = AbortSignal.any([job.signal, apiSessionSignal()]);
  active.job = job;
  problem = null;
  emit();
  try {
    await withLock(active, async () => {
      signal.throwIfAborted();
      saved = read(active.account);
      const size = saved.size;
      const remaining = size - saved.entries.filter(isUnplayed).length;
      if (remaining <= 0) return;
      active.attemptedAt = Date.now();
      const known = saved.entries.flatMap(({ track }) => [
        track.ref,
        track.nd_song_id ? `nd:${track.nd_song_id}` : track.library_track_id ? `lib:${track.library_track_id}` : track.ref,
      ]);
      const tracks = await api.waveReserve({ limit: Math.min(60, remaining * 2),
        exclude: [...new Set([...saved.recent, ...known])], session_id: active.session }, signal);
      if (!tracks.length) {
        if (!saved.entries.length) problem = 'Запустите «Мою волну» с интернетом, чтобы собрать запас';
        return;
      }
      let added = 0;
      for (const track of tracks) {
        signal.throwIfAborted();
        saved = read(active.account);
        if (saved.size !== size || saved.entries.filter(isUnplayed).length >= size) break;
        const occupied = saved.entries.filter((entry) => isUnplayed(entry)
          || entry.track.ref === saved.recent[0]
          || isAudioBlobPinned('wave', fileKey(active.account, entry.track.ref)))
          .reduce((sum, entry) => sum + entry.bytes, 0);
        const max = waveBudget(size) - occupied;
        if (max <= 0) break;
        if (saved.recent.includes(track.ref) || saved.entries.some((entry) => entry.track.ref === track.ref)) continue;
        let ready: Awaited<ReturnType<typeof download>>;
        try {
          ready = await download(active, track, AbortSignal.any([signal, AbortSignal.timeout(90000)]), max);
        } catch (e) {
          signal.throwIfAborted();
          if (!hubReachable()) return;
          console.info('offline wave: track skipped', errorMessage(e));
          continue;
        }
        signal.throwIfAborted();
        saved = read(active.account);
        if (saved.size !== size) break;
        if (!ready || saved.recent.includes(track.ref)) continue;
        if (!await fit(active, size - 1, waveBudget(size) - ready.blob.size, false)) continue;
        const key = fileKey(active.account, track.ref);
        signal.throwIfAborted();
        await writeFile('wave', key, ready.blob);
        releaseAudioBlob('wave', key);
        try {
          signal.throwIfAborted();
          const latest = read(active.account);
          if (latest.size !== size || latest.recent.includes(track.ref)) {
            await deleteEntryFile(active.account, track.ref);
            continue;
          }
          write(active, { ...latest, entries: [...latest.entries, { track, info: ready.info, bytes: ready.blob.size, type: ready.type }] });
          added++;
        } catch (e) {
          await deleteEntryFile(active.account, track.ref);
          throw e;
        }
      }
      if (!added && !saved.entries.length) problem = 'Пока не удалось скачать треки для запаса';
    }, !force);
  } catch (e) {
    if (!signal.aborted) problem = errorMessage(e);
  } finally {
    if (scope === active && active.job === job) { active.job = undefined; emit(); }
  }
}

if (typeof window !== 'undefined' && typeof document !== 'undefined') {
  window.addEventListener('storage', (event) => {
    const active = scope;
    if (!active || event.key !== KEY + active.account) return;
    const data = read(active.account);
    if (data.size !== saved.size) active.job?.abort();
    saved = data;
    emit();
  });
  let backTimer: number | undefined;
  onHubBack(() => {
    // Brief settle delay prevents flaky reconnect bursts from hammering OPFS/network mid-track.
    if (backTimer !== undefined) window.clearTimeout(backTimer);
    backTimer = window.setTimeout(() => {
      backTimer = undefined;
      if (hubReachable()) void refreshWaveReserve();
    }, 2_000);
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) void refreshWaveReserve(); });
  navigator.serviceWorker?.addEventListener('controllerchange', () => {
    if (scope && saved.size && hubReachable()) warmOfflineIdentity(scope);
  });
  window.setInterval(() => void refreshWaveReserve(), RETRY_MS);
}
