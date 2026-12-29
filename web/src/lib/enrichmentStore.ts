import type { DBSchema } from 'idb';
import { useSyncExternalStore } from 'react';
import { api } from '../api/client';
import type { EnrichmentBatchItemIn, EnrichmentBatchItemOut } from '../api/clientExtras';
import type { MusicVideoOut, SongFactsOut } from '../api/types';
import * as deviceFiles from './deviceFiles';
import { createCachedDb } from './idb';
import { isNativeApp } from './nativeAndroid';
import { isNativeIos } from './nativeIos';
import { iosFileDownload, iosFileStat } from './nativeIosFs';
import { hubFetch, hubReachable } from './reach';

export const FACTS_FRESH_MS = 14 * 24 * 60 * 60 * 1000;
export const VIDEO_FRESH_MS = 14 * 24 * 60 * 60 * 1000;
export const SPOTIFY_FRESH_MS = 24 * 60 * 60 * 1000;

const DB_NAME = 'homemusic-enrichment';
const BATCH_CHUNK = 150;
const THUMB_CONCURRENCY = 3;
const QUEUE_DEBOUNCE_MS = 250;
const MAX_UNPINNED_RECORDS = 1000;

export type EnrichmentPinSource = 'offline' | 'heard';

export interface EnrichmentTarget {
  trackId?: number | null;
  songId?: string | null;
  ref?: string | null;
  artist: string;
  title: string;
}

export interface EnrichmentSyncInput extends EnrichmentTarget {
  spotifyPlays?: number | null;
  pinOffline?: boolean;
  pinHeard?: boolean;
}

export interface StoredTrackEnrichment {
  id: string;
  trackId: number | null;
  songId: string | null;
  ref: string | null;
  artist: string;
  title: string;
  artistTitleKey: string;
  facts: SongFactsOut | null;
  factsAt: number | null;
  video: MusicVideoOut | null;
  videoAt: number | null;
  thumbSaved: boolean;
  spotifyPlays: number | null;
  spotifyId: string | null;
  spotifyAt: number | null;
  pinnedOffline: boolean;
  pinnedHeard: boolean;
  pending: boolean;
  updatedAt: number;
}

type LegacyStoredRow = Partial<StoredTrackEnrichment> & Pick<StoredTrackEnrichment, 'id' | 'artistTitleKey'> & { pinned?: boolean };

interface EnrichmentSchema extends DBSchema {
  records: {
    key: string;
    value: StoredTrackEnrichment;
    indexes: { 'by-track': number; 'by-song': string; 'by-ref': string; 'by-at': number };
  };
}

const enrichmentDb = createCachedDb<EnrichmentSchema>(DB_NAME, 1, (db) => {
  if (!db.objectStoreNames.contains('records')) {
    const store = db.createObjectStore('records', { keyPath: 'id' });
    store.createIndex('by-track', 'trackId');
    store.createIndex('by-song', 'songId');
    store.createIndex('by-ref', 'ref');
    store.createIndex('by-at', 'updatedAt');
  }
});

const hasIdb = (): boolean => typeof indexedDB !== 'undefined';
const supportsFiles = (): boolean =>
  'filesSupported' in deviceFiles && typeof deviceFiles.filesSupported === 'function' && deviceFiles.filesSupported();
const artistTitleOf = (artist: string, title: string): string => `${artist.trim().toLowerCase()}|${title.trim().toLowerCase()}`;
const isUploadRef = (ref: string | null | undefined): boolean => !!ref && (ref.startsWith('upload:') || ref.startsWith('up:'));
const isPinned = (rec: Pick<StoredTrackEnrichment, 'pinnedOffline' | 'pinnedHeard'> | undefined): boolean =>
  Boolean(rec && (rec.pinnedOffline || rec.pinnedHeard));
const pinFlags = (src?: EnrichmentPinSource) => ({ offline: src === 'offline', heard: src === 'heard' });

function splitArtistTitleKey(key: string): [string, string] {
  const sep = key.indexOf('|');
  return sep >= 0 ? [key.slice(0, sep), key.slice(sep + 1)] : [key, ''];
}

function canonicalId(target: EnrichmentTarget): string {
  if (target.trackId != null) return `t:${target.trackId}`;
  if (target.ref) return `r:${target.ref}`;
  if (target.songId) return `s:${target.songId}`;
  return `n:${artistTitleOf(target.artist, target.title)}`;
}

function idPriority(id: string): number {
  if (id.startsWith('t:')) return 4;
  if (id.startsWith('r:')) return 3;
  if (id.startsWith('s:')) return 2;
  return 1;
}

// --- in-memory store & indexes ----------------------------------------------------------------------

const records = new Map<string, StoredTrackEnrichment>();
const byTrackId = new Map<number, string>();
const bySongId = new Map<string, string>();
const byRef = new Map<string, string>();
const byArtistTitle = new Map<string, string>();
const inFlightSyncKeys = new Set<string>();
const inFlightThumbs = new Map<string, Promise<boolean>>();
const queuedSyncs = new Map<string, { target: EnrichmentSyncInput; offline: boolean; heard: boolean }>();
let queueTimer: ReturnType<typeof setTimeout> | undefined;
let hydrated = !hasIdb();
let hydrationFailed = false;
let hydrating: Promise<void> | null = null;
let clearEpoch = 0;
let version = 0;
const subs = new Set<() => void>();

function emit() {
  version += 1;
  subs.forEach((fn) => fn());
}

const subscribe = (cb: () => void) => {
  subs.add(cb);
  return () => {
    subs.delete(cb);
  };
};

function indexRecord(rec: StoredTrackEnrichment) {
  records.set(rec.id, rec);
  if (rec.trackId != null) byTrackId.set(rec.trackId, rec.id);
  if (rec.songId) bySongId.set(rec.songId, rec.id);
  if (rec.ref) byRef.set(rec.ref, rec.id);
  if (rec.artistTitleKey && rec.artistTitleKey !== '|') byArtistTitle.set(rec.artistTitleKey, rec.id);
}

function unindexRecord(rec: StoredTrackEnrichment) {
  records.delete(rec.id);
  if (rec.trackId != null && byTrackId.get(rec.trackId) === rec.id) byTrackId.delete(rec.trackId);
  if (rec.songId && bySongId.get(rec.songId) === rec.id) bySongId.delete(rec.songId);
  if (rec.ref && byRef.get(rec.ref) === rec.id) byRef.delete(rec.ref);
  if (rec.artistTitleKey && byArtistTitle.get(rec.artistTitleKey) === rec.id) byArtistTitle.delete(rec.artistTitleKey);
}

function findRecord(target: EnrichmentTarget): StoredTrackEnrichment | undefined {
  const direct = records.get(canonicalId(target));
  if (direct) return direct;
  if (target.trackId != null) {
    const id = byTrackId.get(target.trackId);
    if (id && records.has(id)) return records.get(id);
  }
  if (target.ref) {
    const id = byRef.get(target.ref);
    if (id && records.has(id)) return records.get(id);
  }
  if (target.songId) {
    const id = bySongId.get(target.songId);
    if (id && records.has(id)) return records.get(id);
  }
  const at = artistTitleOf(target.artist, target.title);
  if (at !== '|') {
    const id = byArtistTitle.get(at);
    if (id && records.has(id)) return records.get(id);
  }
  return undefined;
}

function registerVideoAlias(video: MusicVideoOut | null | undefined) {
  if (
    video?.found &&
    video.thumbnail_url &&
    video.direct_thumbnail_url &&
    'registerCoverAlias' in deviceFiles &&
    typeof deviceFiles.registerCoverAlias === 'function'
  ) {
    deviceFiles.registerCoverAlias(video.direct_thumbnail_url, video.thumbnail_url);
  }
}

function persistRecord(rec: StoredTrackEnrichment) {
  if (!hasIdb()) return;
  void enrichmentDb.run((db) => db.put('records', rec)).catch((e) => {
    console.debug('enrichment: idb write failed', rec.id, e);
  });
}

function deleteRecordIdb(id: string) {
  if (!hasIdb()) return;
  void enrichmentDb.run((db) => db.delete('records', id)).catch((e) => {
    console.debug('enrichment: idb delete failed', id, e);
  });
}

function isThumbReferenced(thumbUrl: string): boolean {
  for (const rec of records.values()) {
    if (rec.video?.found && rec.video.thumbnail_url === thumbUrl) return true;
  }
  return false;
}

function removeUnreferencedThumb(thumbUrl: string | null | undefined) {
  if (
    !thumbUrl ||
    !supportsFiles() ||
    !('removeFile' in deviceFiles) ||
    typeof deviceFiles.removeFile !== 'function' ||
    isThumbReferenced(thumbUrl)
  ) {
    return;
  }
  void deviceFiles.removeFile('covers', thumbUrl).catch((e) => {
    console.debug('enrichment: thumb remove failed', thumbUrl, e);
  });
}

function evictUnpinnedOverflow() {
  let unpinnedCount = 0;
  for (const r of records.values()) if (!isPinned(r)) unpinnedCount += 1;
  if (unpinnedCount <= MAX_UNPINNED_RECORDS) return;
  const victims = Array.from(records.values())
    .filter((r) => !isPinned(r))
    .sort((a, b) => a.updatedAt - b.updatedAt);
  let toDrop = unpinnedCount - MAX_UNPINNED_RECORDS;
  for (const victim of victims) {
    if (toDrop <= 0) break;
    unindexRecord(victim);
    deleteRecordIdb(victim.id);
    if (victim.thumbSaved) removeUnreferencedThumb(victim.video?.thumbnail_url);
    toDrop -= 1;
  }
}

function mergeHydratedRow(
  existing: StoredTrackEnrichment | undefined,
  raw: LegacyStoredRow,
): StoredTrackEnrichment {
  const [fallbackArtist, fallbackTitle] = splitArtistTitleKey(raw.artistTitleKey || '|');
  const row: StoredTrackEnrichment = {
    id: raw.id,
    trackId: raw.trackId ?? null,
    songId: raw.songId ?? null,
    ref: raw.ref ?? null,
    artist: raw.artist ?? fallbackArtist,
    title: raw.title ?? fallbackTitle,
    artistTitleKey: raw.artistTitleKey || '|',
    facts: raw.facts ?? null,
    factsAt: raw.factsAt ?? null,
    video: raw.video ?? null,
    videoAt: raw.videoAt ?? null,
    thumbSaved: Boolean(raw.thumbSaved),
    spotifyPlays: raw.spotifyPlays ?? null,
    spotifyId: raw.spotifyId ?? null,
    spotifyAt: raw.spotifyAt ?? null,
    pinnedOffline: Boolean(raw.pinnedOffline ?? raw.pinned),
    pinnedHeard: Boolean(raw.pinnedHeard),
    pending: Boolean(raw.pending),
    updatedAt: raw.updatedAt ?? 0,
  };
  if (!existing) return row;
  return {
    id: existing.id,
    trackId: existing.trackId ?? row.trackId,
    songId: existing.songId ?? row.songId,
    ref: existing.ref ?? row.ref,
    artist: existing.artist || row.artist,
    title: existing.title || row.title,
    artistTitleKey: existing.artistTitleKey !== '|' ? existing.artistTitleKey : row.artistTitleKey,
    facts: existing.facts ?? row.facts,
    factsAt: existing.facts !== null ? existing.factsAt : row.factsAt,
    video: existing.video ?? row.video,
    videoAt: existing.video !== null ? existing.videoAt : row.videoAt,
    thumbSaved: existing.thumbSaved || row.thumbSaved,
    spotifyPlays: existing.spotifyPlays ?? row.spotifyPlays,
    spotifyId: existing.spotifyId ?? row.spotifyId,
    spotifyAt: existing.spotifyAt ?? row.spotifyAt,
    pinnedOffline: existing.pinnedOffline || row.pinnedOffline,
    pinnedHeard: existing.pinnedHeard || row.pinnedHeard,
    pending: existing.pending || row.pending,
    updatedAt: Math.max(existing.updatedAt, row.updatedAt),
  };
}

export function hydrateEnrichmentStore(): Promise<void> {
  if (!hasIdb()) {
    hydrated = true;
    return Promise.resolve();
  }
  if (hydrated && !hydrationFailed && !hydrating) return Promise.resolve();
  if (!hydrating) {
    const epoch = clearEpoch;
    hydrating = enrichmentDb
      .run((db) => db.getAll('records'))
      .then(async (rows) => {
        if (epoch !== clearEpoch) return;
        hydrationFailed = false;
        let changed = !hydrated;
        const mergedWrites: Promise<unknown>[] = [];
        for (const raw of rows as LegacyStoredRow[]) {
          const existing = records.get(raw.id);
          const next = mergeHydratedRow(existing, raw);
          registerVideoAlias(next.video);
          indexRecord(next);
          changed = true;
          if (existing) {
            mergedWrites.push(
              enrichmentDb.run((db) => db.put('records', next)).catch((e) => {
                console.debug('enrichment: idb merge write failed', next.id, e);
              }),
            );
          }
        }
        if (mergedWrites.length > 0) await Promise.all(mergedWrites);
        if (epoch !== clearEpoch) return;
        hydrated = true;
        if (changed) emit();
      })
      .catch((e) => {
        console.debug('enrichment: idb hydration failed', e);
        hydrating = null;
        if (epoch !== clearEpoch) return;
        hydrationFailed = true;
        if (!hydrated) {
          hydrated = true;
          emit();
        }
      });
  }
  return hydrating;
}

function buildUpdatedRecord(
  target: EnrichmentTarget,
  patch: Partial<Omit<StoredTrackEnrichment, 'id'>>,
): { next: StoredTrackEnrichment; replacedId: string | null } {
  const nextCanon = canonicalId(target);
  const base = findRecord(target);
  const chosenId =
    base && idPriority(base.id) > idPriority(nextCanon)
      ? base.id
      : nextCanon;
  const replacedId = base && base.id !== chosenId ? base.id : null;
  const at = artistTitleOf(target.artist, target.title);
  const next: StoredTrackEnrichment = {
    id: chosenId,
    trackId: target.trackId ?? base?.trackId ?? null,
    songId: target.songId ?? base?.songId ?? null,
    ref: target.ref ?? base?.ref ?? null,
    artist: target.artist || base?.artist || '',
    title: target.title || base?.title || '',
    artistTitleKey: at !== '|' ? at : (base?.artistTitleKey ?? '|'),
    facts: patch.facts !== undefined ? patch.facts : (base?.facts ?? null),
    factsAt: patch.factsAt !== undefined ? patch.factsAt : (base?.factsAt ?? null),
    video: patch.video !== undefined ? patch.video : (base?.video ?? null),
    videoAt: patch.videoAt !== undefined ? patch.videoAt : (base?.videoAt ?? null),
    thumbSaved: patch.thumbSaved !== undefined ? patch.thumbSaved : (base?.thumbSaved ?? false),
    spotifyPlays: patch.spotifyPlays !== undefined ? patch.spotifyPlays : (base?.spotifyPlays ?? null),
    spotifyId: patch.spotifyId !== undefined ? patch.spotifyId : (base?.spotifyId ?? null),
    spotifyAt: patch.spotifyAt !== undefined ? patch.spotifyAt : (base?.spotifyAt ?? null),
    pinnedOffline: Boolean(patch.pinnedOffline || base?.pinnedOffline),
    pinnedHeard: Boolean(patch.pinnedHeard || base?.pinnedHeard),
    pending: patch.pending !== undefined ? patch.pending : (base?.pending ?? false),
    updatedAt: Date.now(),
  };
  return { next, replacedId };
}

function commitRecord(
  target: EnrichmentTarget,
  patch: Partial<Omit<StoredTrackEnrichment, 'id'>>,
): StoredTrackEnrichment {
  const existing = findRecord(target);
  const { next, replacedId } = buildUpdatedRecord(target, patch);
  if (replacedId && existing) {
    unindexRecord(existing);
    deleteRecordIdb(replacedId);
  }
  indexRecord(next);
  evictUnpinnedOverflow();
  persistRecord(next);
  emit();
  return next;
}

// --- public API --------------------------------------------------------------------------------------

export function isEnrichmentTimestampFresh(at: number | null | undefined, ttlMs: number): boolean {
  return typeof at === 'number' && Number.isFinite(at) && Date.now() - at < ttlMs;
}

export function useEnrichmentHydrated(): boolean {
  void hydrateEnrichmentStore();
  return useSyncExternalStore(subscribe, () => hydrated, () => true);
}

export function useCachedEnrichment(target: EnrichmentTarget): StoredTrackEnrichment | undefined {
  void hydrateEnrichmentStore();
  useSyncExternalStore(subscribe, () => version, () => 0);
  return findRecord(target);
}

export function rememberSongFacts(
  target: EnrichmentTarget,
  facts: SongFactsOut,
  opts?: { pinSource?: EnrichmentPinSource },
): void {
  if (isUploadRef(target.ref)) return;
  const existing = findRecord(target);
  const { offline: pinOffline, heard: pinHeard } = pinFlags(opts?.pinSource);
  const pinAdded = (pinOffline && !existing?.pinnedOffline) || (pinHeard && !existing?.pinnedHeard);
  const sameFacts = existing?.facts === facts || (existing?.facts != null && JSON.stringify(existing.facts) === JSON.stringify(facts));
  if (sameFacts && !pinAdded) return;
  commitRecord(target, { ...(sameFacts ? {} : { facts, factsAt: Date.now() }), pinnedOffline: pinOffline, pinnedHeard: pinHeard });
}

export function rememberMusicVideo(
  target: EnrichmentTarget,
  video: MusicVideoOut,
  opts?: { pinSource?: EnrichmentPinSource; cacheThumb?: boolean },
): void {
  if (isUploadRef(target.ref)) return;
  registerVideoAlias(video);
  const existing = findRecord(target);
  const { offline: pinOffline, heard: pinHeard } = pinFlags(opts?.pinSource);
  const pinAdded = (pinOffline && !existing?.pinnedOffline) || (pinHeard && !existing?.pinnedHeard);
  const thumbSaved = existing?.video?.thumbnail_url === video.thumbnail_url ? Boolean(existing?.thumbSaved) : false;
  const sameVideo = existing?.video === video || (existing?.video != null && JSON.stringify(existing.video) === JSON.stringify(video));
  if (!sameVideo || pinAdded) {
    commitRecord(target, { ...(sameVideo ? {} : { video, videoAt: Date.now(), thumbSaved }), pinnedOffline: pinOffline, pinnedHeard: pinHeard });
  }
  if (video.found && video.thumbnail_url && !thumbSaved && (opts?.cacheThumb || pinOffline || pinHeard || isPinned(existing))) {
    void cacheVideoThumbnail(video);
  }
}

export function rememberSpotifyPlays(
  target: EnrichmentTarget,
  plays: number | null | undefined,
  spotifyId?: string | null,
  opts?: { pinSource?: EnrichmentPinSource; markChecked?: boolean },
): void {
  if (isUploadRef(target.ref) || (plays == null && !spotifyId && !opts?.markChecked)) return;
  const existing = findRecord(target);
  const { offline: pinOffline, heard: pinHeard } = pinFlags(opts?.pinSource);
  const pinAdded = (pinOffline && !existing?.pinnedOffline) || (pinHeard && !existing?.pinnedHeard);
  const nextPlays = plays ?? existing?.spotifyPlays ?? null;
  const nextId = spotifyId ?? existing?.spotifyId ?? null;
  if (existing?.spotifyPlays === nextPlays && existing?.spotifyId === nextId && !pinAdded && (!opts?.markChecked || isEnrichmentTimestampFresh(existing?.spotifyAt, SPOTIFY_FRESH_MS))) {
    return;
  }
  commitRecord(target, { spotifyPlays: nextPlays, spotifyId: nextId, spotifyAt: Date.now(), pinnedOffline: pinOffline, pinnedHeard: pinHeard });
}

async function tryWriteThumb(key: string, fetcher: () => Promise<Response>): Promise<boolean> {
  if (!('writeFile' in deviceFiles)) return false;
  try {
    const res = await fetcher();
    if (!res.ok) return false;
    const blob = await res.blob();
    if (blob.size <= 0) return false;
    await deviceFiles.writeFile('covers', key, blob);
    return true;
  } catch (e) {
    console.debug('enrichment: video thumb fetch failed', key, e);
    return false;
  }
}

async function fetchOpfsThumbnail(key: string, directUrl: string | null): Promise<boolean> {
  if (!('readFile' in deviceFiles) || !('writeFile' in deviceFiles)) return false;
  const existing = await deviceFiles.readFile('covers', key).catch((e) => {
    console.debug('enrichment: cover read failed', key, e);
    return null;
  });
  if (existing) return true;
  if (!hubReachable()) return false;
  if (await tryWriteThumb(key, () => hubFetch(key, { background: true, credentials: 'include' }))) return true;
  return directUrl ? tryWriteThumb(key, () => fetch(directUrl)) : false;
}

async function fetchNativeIosThumbnail(key: string, directUrl: string | null): Promise<boolean> {
  const stat = await iosFileStat('covers', key).catch((e) => {
    console.debug('enrichment: ios cover stat failed', key, e);
    return null;
  });
  if (stat) return true;
  if (!hubReachable()) return false;
  for (const url of directUrl ? [key, directUrl] : [key]) {
    try {
      await iosFileDownload('covers', key, url);
      return true;
    } catch (e) {
      console.debug('enrichment: ios thumb download failed', url, e);
    }
  }
  return false;
}

async function cacheVideoThumbnailOnce(key: string, directUrl: string | null): Promise<boolean> {
  const epoch = clearEpoch;
  const saved = isNativeIos()
    ? await fetchNativeIosThumbnail(key, directUrl)
    : await fetchOpfsThumbnail(key, directUrl);
  if (!saved) return false;
  if (epoch !== clearEpoch || !isThumbReferenced(key)) {
    removeUnreferencedThumb(key);
    return false;
  }
  if ('noteCoverKept' in deviceFiles && typeof deviceFiles.noteCoverKept === 'function') {
    deviceFiles.noteCoverKept(key, directUrl ? [directUrl] : []);
  }
  let changed = false;
  for (const rec of records.values()) {
    if (rec.video?.thumbnail_url === key && !rec.thumbSaved) {
      const updated: StoredTrackEnrichment = { ...rec, thumbSaved: true };
      indexRecord(updated);
      persistRecord(updated);
      changed = true;
    }
  }
  if (changed) emit();
  return true;
}

export function cacheVideoThumbnail(
  video: Pick<MusicVideoOut, 'found' | 'thumbnail_url' | 'direct_thumbnail_url'>,
): Promise<boolean> {
  if (!video.found || !video.thumbnail_url || !supportsFiles()) return Promise.resolve(false);
  const key = video.thumbnail_url;
  const active = inFlightThumbs.get(key);
  if (active) return active;
  const task = cacheVideoThumbnailOnce(key, video.direct_thumbnail_url ?? null).finally(() => {
    inFlightThumbs.delete(key);
  });
  inFlightThumbs.set(key, task);
  return task;
}

async function cacheThumbnailsBounded(videos: ReadonlyArray<MusicVideoOut>): Promise<void> {
  if (!videos.length || !supportsFiles()) return;
  let cursor = 0;
  const workers = Array.from({ length: Math.min(THUMB_CONCURRENCY, videos.length) }, async () => {
    while (cursor < videos.length) {
      const item = videos[cursor++];
      await cacheVideoThumbnail(item);
    }
  });
  await Promise.all(workers);
}

function needsServerSync(
  target: EnrichmentSyncInput,
  existing: StoredTrackEnrichment | undefined,
): boolean {
  if (!existing) return true;
  if (existing.pending) return true;
  const factsFresh = existing.facts !== null && isEnrichmentTimestampFresh(existing.factsAt, FACTS_FRESH_MS);
  const videoFresh = existing.video !== null && isEnrichmentTimestampFresh(existing.videoAt, VIDEO_FRESH_MS);
  const spotifyFresh =
    target.spotifyPlays != null ||
    isEnrichmentTimestampFresh(existing.spotifyAt, SPOTIFY_FRESH_MS);
  return !factsFresh || !videoFresh || !spotifyFresh;
}

function applyBatchItem(
  target: EnrichmentSyncInput,
  out: EnrichmentBatchItemOut,
  pins: { offline: boolean; heard: boolean },
  thumbsToCache: MusicVideoOut[],
): void {
  const existing = findRecord(target);
  const now = Date.now();
  const nextVideo = out.video !== undefined && out.video !== null ? out.video : existing?.video;
  if (nextVideo) registerVideoAlias(nextVideo);
  const sameThumb = nextVideo?.thumbnail_url && existing?.video?.thumbnail_url === nextVideo.thumbnail_url;
  const thumbSaved = nextVideo?.found && nextVideo.thumbnail_url
    ? (sameThumb ? Boolean(existing?.thumbSaved) : false)
    : false;
  const hasSpotifyUpdate = out.spotify_plays != null || out.spotify_id != null;
  const next = commitRecord(
    { ...target, trackId: out.track_id ?? target.trackId },
    {
      facts: out.facts !== undefined && out.facts !== null ? out.facts : undefined,
      factsAt: out.facts !== undefined && out.facts !== null ? now : undefined,
      video: out.video !== undefined && out.video !== null ? out.video : undefined,
      videoAt: out.video !== undefined && out.video !== null ? now : undefined,
      thumbSaved,
      spotifyPlays: out.spotify_plays != null ? out.spotify_plays : undefined,
      spotifyId: out.spotify_id != null ? out.spotify_id : undefined,
      spotifyAt: hasSpotifyUpdate || Boolean(out.spotify_checked) || !out.pending ? now : undefined,
      pinnedOffline: pins.offline,
      pinnedHeard: pins.heard,
      pending: Boolean(out.pending),
    },
  );
  if (next.video?.found && next.video.thumbnail_url && !next.thumbSaved) {
    thumbsToCache.push(next.video);
  }
}

interface BatchRequestEntry {
  id: string;
  target: EnrichmentSyncInput;
  pins: { offline: boolean; heard: boolean };
  payload: EnrichmentBatchItemIn;
}

async function sendBatchChunks(
  entries: ReadonlyArray<BatchRequestEntry>,
  warm: boolean,
  epoch: number,
  thumbsToCache: MusicVideoOut[],
): Promise<void> {
  if (hubReachable() && entries.length > 0 && typeof api?.enrichmentBatch === 'function') {
    for (let i = 0; i < entries.length; i += BATCH_CHUNK) {
      if (!hubReachable() || epoch !== clearEpoch) break;
      const chunk = entries.slice(i, i + BATCH_CHUNK);
      for (const entry of chunk) inFlightSyncKeys.add(entry.id);
      try {
        const res = await api.enrichmentBatch({ items: chunk.map((c) => c.payload), warm });
        if (epoch !== clearEpoch) break;
        for (const entry of chunk) {
          const out = res?.items?.[entry.id];
          if (out) applyBatchItem(entry.target, out, entry.pins, thumbsToCache);
        }
      } catch (e) {
        console.debug('enrichment: batch sync failed', e);
      } finally {
        for (const entry of chunk) inFlightSyncKeys.delete(entry.id);
      }
    }
  }
  if (epoch === clearEpoch && thumbsToCache.length > 0 && hubReachable()) {
    await cacheThumbnailsBounded(thumbsToCache);
  }
}

export async function syncTracksEnrichment(
  targets: ReadonlyArray<EnrichmentSyncInput>,
  opts?: { pinSource?: EnrichmentPinSource; onlyPendingOrMissing?: boolean; warm?: boolean },
): Promise<void> {
  await hydrateEnrichmentStore();
  const epoch = clearEpoch;
  const deduped = new Map<string, EnrichmentSyncInput>();
  const thumbsToCache: MusicVideoOut[] = [];

  for (const t of targets) {
    if (isUploadRef(t.ref)) continue;
    const pinOffline = opts?.pinSource === 'offline' || Boolean(t.pinOffline);
    const pinHeard = opts?.pinSource === 'heard' || Boolean(t.pinHeard);
    const id = canonicalId(t);
    const prev = deduped.get(id);
    if (prev) {
      prev.pinOffline = Boolean(prev.pinOffline || pinOffline);
      prev.pinHeard = Boolean(prev.pinHeard || pinHeard);
    } else {
      deduped.set(id, { ...t, pinOffline, pinHeard });
    }
    if (t.spotifyPlays != null) {
      rememberSpotifyPlays(t, t.spotifyPlays, undefined, {
        pinSource: pinOffline ? 'offline' : pinHeard ? 'heard' : undefined,
      });
    }
    if (pinOffline || pinHeard) {
      const existing = findRecord(t);
      if (existing && ((pinOffline && !existing.pinnedOffline) || (pinHeard && !existing.pinnedHeard))) {
        commitRecord(t, { pinnedOffline: pinOffline, pinnedHeard: pinHeard });
      }
    }
    const rec = findRecord(t);
    if ((pinOffline || pinHeard) && rec?.video?.found && rec.video.thumbnail_url && !rec.thumbSaved) {
      thumbsToCache.push(rec.video);
    }
  }

  const pendingItems: BatchRequestEntry[] = [];
  for (const [id, t] of deduped) {
    if (inFlightSyncKeys.has(id) || !needsServerSync(t, findRecord(t))) continue;
    pendingItems.push({
      id,
      target: t,
      pins: { offline: Boolean(t.pinOffline), heard: Boolean(t.pinHeard) },
      payload: {
        key: id,
        track_id: t.trackId ?? null,
        nd_song_id: t.songId ?? null,
        ref: t.ref ?? null,
        artist: t.artist,
        title: t.title,
      },
    });
  }

  await sendBatchChunks(pendingItems, opts?.warm ?? true, epoch, thumbsToCache);
}

export function queuePinnedEnrichmentSync(target: EnrichmentSyncInput, pinSource: EnrichmentPinSource): void {
  if (isUploadRef(target.ref)) return;
  const id = canonicalId(target);
  const existing = queuedSyncs.get(id);
  queuedSyncs.set(id, {
    target,
    offline: Boolean(existing?.offline || pinSource === 'offline'),
    heard: Boolean(existing?.heard || pinSource === 'heard'),
  });
  if (queueTimer !== undefined) clearTimeout(queueTimer);
  queueTimer = setTimeout(() => {
    queueTimer = undefined;
    const batch = Array.from(queuedSyncs.values()).map((entry) => ({
      ...entry.target,
      pinOffline: entry.offline,
      pinHeard: entry.heard,
    }));
    queuedSyncs.clear();
    if (batch.length > 0) void syncTracksEnrichment(batch);
  }, QUEUE_DEBOUNCE_MS);
}

export async function retryPendingEnrichment(trackIds?: ReadonlySet<number>): Promise<void> {
  await hydrateEnrichmentStore();
  const epoch = clearEpoch;
  if (!hubReachable() || typeof api?.enrichmentBatch !== 'function') return;
  if (trackIds && trackIds.size === 0) return;
  const entries: BatchRequestEntry[] = [];
  for (const rec of records.values()) {
    if (!isPinned(rec) || !rec.pending) continue;
    if (trackIds && (rec.trackId == null || !trackIds.has(rec.trackId))) continue;
    if (inFlightSyncKeys.has(rec.id)) continue;
    entries.push({
      id: rec.id,
      target: { trackId: rec.trackId, songId: rec.songId, ref: rec.ref, artist: rec.artist, title: rec.title },
      pins: { offline: rec.pinnedOffline, heard: rec.pinnedHeard },
      payload: {
        key: rec.id,
        track_id: rec.trackId,
        nd_song_id: rec.songId,
        ref: rec.ref,
        artist: rec.artist,
        title: rec.title,
      },
    });
  }
  await sendBatchChunks(entries, false, epoch, []);
}

export async function clearUnpinnedOrAllEnrichment(mode: EnrichmentPinSource | 'all'): Promise<void> {
  const myEpoch = ++clearEpoch;
  if (queueTimer !== undefined) {
    clearTimeout(queueTimer);
    queueTimer = undefined;
  }
  if (mode === 'all') {
    queuedSyncs.clear();
    records.clear();
    byTrackId.clear();
    bySongId.clear();
    byRef.clear();
    byArtistTitle.clear();
    hydrating = null;
    hydrated = !hasIdb();
    hydrationFailed = false;
    if (hasIdb()) {
      await enrichmentDb.run((db) => db.clear('records')).catch((e) => {
        console.debug('enrichment: idb clear failed', e);
      });
    }
    if (!isNativeApp() && supportsFiles()) {
      if ('clearKeptImages' in deviceFiles && typeof deviceFiles.clearKeptImages === 'function') {
        deviceFiles.clearKeptImages();
      }
      if ('removeFolder' in deviceFiles && typeof deviceFiles.removeFolder === 'function') {
        await deviceFiles.removeFolder('covers').catch((e) => {
          console.debug('enrichment: covers folder clear failed', e);
        });
      }
    }
    if (myEpoch === clearEpoch) hydrated = true;
    emit();
    return;
  }

  for (const [id, entry] of queuedSyncs) {
    if (mode === 'offline') entry.offline = false;
    else entry.heard = false;
    if (!entry.offline && !entry.heard) queuedSyncs.delete(id);
  }

  if (hasIdb() && !hydrated) {
    hydrating = null;
    await hydrateEnrichmentStore();
    if (myEpoch !== clearEpoch) return;
  }

  let changed = false;
  const orphanedThumbs: string[] = [];
  for (const rec of Array.from(records.values())) {
    const nextOffline = mode === 'offline' ? false : rec.pinnedOffline;
    const nextHeard = mode === 'heard' ? false : rec.pinnedHeard;
    if (!nextOffline && !nextHeard) {
      unindexRecord(rec);
      deleteRecordIdb(rec.id);
      if (mode === 'heard' && rec.video?.found && rec.video.thumbnail_url) {
        orphanedThumbs.push(rec.video.thumbnail_url);
      }
      changed = true;
    } else {
      const nextThumbSaved = mode === 'offline' ? false : rec.thumbSaved;
      if (nextOffline !== rec.pinnedOffline || nextHeard !== rec.pinnedHeard || nextThumbSaved !== rec.thumbSaved) {
        const updated: StoredTrackEnrichment = {
          ...rec,
          pinnedOffline: nextOffline,
          pinnedHeard: nextHeard,
          thumbSaved: nextThumbSaved,
        };
        indexRecord(updated);
        persistRecord(updated);
        changed = true;
      }
    }
  }
  for (const url of orphanedThumbs) removeUnreferencedThumb(url);
  if (changed) emit();
}
