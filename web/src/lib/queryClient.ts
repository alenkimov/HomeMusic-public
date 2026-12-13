import { QueryClient, hashKey, type QueryKey } from '@tanstack/react-query';
import { clearLast, dropLast, readLast, writeLast } from './lastStore';
import { qk } from './queryKeys';

/** Shared TanStack Query cache for Web server state (`docs/adr/0004-web-query-cache.md`). */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: false,
      refetchOnWindowFocus: false,
      staleTime: 0,
      gcTime: 5 * 60_000,
    },
  },
});

// Keep volatile queries event-driven. Route revisits reuse stable music data.
for (const key of [qk.library.playlists(), qk.library.selections(), qk.library.likedRoot,
  qk.library.ndArtists(), qk.library.ndAlbums(), ['library', 'playlist'], ['library', 'nd-artist'], ['library', 'nd-album']]) {
  queryClient.setQueryDefaults(key, { staleTime: 300_000 });
}
queryClient.setQueryDefaults(qk.library.recent(), { staleTime: 120_000 });
queryClient.setQueryDefaults(qk.search.history(), { staleTime: 60_000 });
queryClient.setQueryDefaults(['source'], { staleTime: 1_800_000 });

// --- cold-start IndexedDB snapshots (`lastStore.ts`) -----------------------------------------------------------------

/** Core library snapshots that survive app deploys and LRU pruning (`lastStore.ts`'s `sticky:` prefix). */
const STICKY_SNAPSHOTS = new Set(['playlists', 'liked', 'selections', 'for-you', 'home-recent', 'releases', 'telegram', 'telegram-chats']);

const CORE_SNAPSHOTS: ReadonlyArray<[keep: string, queryKey: QueryKey]> = [
  ['playlists', qk.library.playlists()],
  ['liked', qk.library.liked()],
  ['selections', qk.library.selections()],
  ['for-you', qk.forYou.list()],
  ['home-recent', qk.library.recent()],
  ['releases', qk.library.releases()],
  ['telegram', qk.system.telegram()],
  ['telegram-chats', qk.system.telegramChats()],
];

let queryAccount: number | null = null;
const snapshots = new Map<string, unknown>();
const hydrating = new Set<string>();

export function setQueryAccount(account: number | null) {
  queryAccount = account;
}

export const snapshotStorageKey = (key: string) =>
  `${STICKY_SNAPSHOTS.has(key) ? 'sticky:' : ''}${queryAccount ?? 'anon'}:${key}`;

export function getSnapshot<T>(keep?: string): T | undefined {
  return keep ? (snapshots.get(keep) as T | undefined) : undefined;
}

export function rememberSnapshot<T>(keep: string, value: T) {
  snapshots.set(keep, value);
  void writeLast(snapshotStorageKey(keep), value);
}

/** Hydrates an IndexedDB snapshot into the query cache on cold start if the Hub has not answered yet. */
export function hydrateSnapshot<T>(keep: string, queryKey: QueryKey, onHydrated?: () => void) {
  if (snapshots.has(keep)) return;
  const fullKey = snapshotStorageKey(keep);
  if (hydrating.has(fullKey)) return;
  hydrating.add(fullKey);
  const account = queryAccount;
  void readLast(fullKey)
    .then((kept) => {
      if (account !== queryAccount || kept === undefined || snapshots.has(keep)) return;
      const state = queryClient.getQueryState(queryKey);
      // Do not overwrite a fresh response that arrived from the Hub before IndexedDB finished reading.
      if (state && state.data !== undefined && state.dataUpdatedAt > 0) return;
      snapshots.set(keep, kept);
      queryClient.setQueryData<T>(queryKey, kept as T, { updatedAt: 0 });
      onHydrated?.();
    })
    .finally(() => {
      hydrating.delete(fullKey);
    });
}

/** Pre-hydrates core tabs (Library playlists/liked/selections, Home, For You) right on startup so switching tabs
 * never flashes skeleton rows while IndexedDB opens. */
export function hydrateCoreSnapshots() {
  if (queryAccount == null) return;
  for (const [keep, queryKey] of CORE_SNAPSHOTS) {
    hydrateSnapshot(keep, queryKey);
  }
}

/** Drop cached snapshots (account switch, or after a change that makes specific keys stale). */
export function forgetSnapshots(only?: string[]) {
  if (!only) {
    snapshots.clear();
    void clearLast();
    return;
  }
  const clear = new Set<string>(only);
  for (const k of snapshots.keys()) {
    if (only.some((p) => k === p || k.startsWith(`${p}:`))) clear.add(k);
  }
  for (const key of clear) {
    snapshots.delete(key);
    void dropLast(snapshotStorageKey(key));
  }
}

// --- coalesced invalidation & quiet-refetch cooldown -----------------------------------------------------------------

const QUIET_GAP_MS = 3000;
const lastQuietAt = new Map<string, number>();
const quietTimers = new Map<string, ReturnType<typeof setTimeout>>();

interface CoalescedBucket {
  queryKey: QueryKey;
  timer?: ReturnType<typeof setTimeout>;
  owed: boolean;
}
const coalesced = new Map<string, CoalescedBucket>();

function flushVisibleBuckets() {
  if (typeof document !== 'undefined' && document.visibilityState !== 'visible') return;
  for (const [name, bucket] of coalesced) {
    if (bucket.owed && bucket.timer === undefined) {
      coalesced.delete(name);
      void queryClient.invalidateQueries({ queryKey: bucket.queryKey });
    }
  }
}

if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', flushVisibleBuckets);
}

/** Coalesce bursty invalidations (e.g. SSE events during bulk imports) into at most one refetch per `ms`.
 * Defers while the tab is hidden and flushes when the tab becomes visible again. */
export function coalesceInvalidate(name: string, queryKey: QueryKey, ms = QUIET_GAP_MS) {
  let bucket = coalesced.get(name);
  if (!bucket) {
    bucket = { queryKey, owed: false };
    coalesced.set(name, bucket);
  }
  bucket.queryKey = queryKey;
  if (bucket.timer !== undefined) return;
  if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
    bucket.owed = true;
    return;
  }
  const current = bucket;
  current.timer = setTimeout(() => {
    current.timer = undefined;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
      current.owed = true;
      return;
    }
    coalesced.delete(name);
    void queryClient.invalidateQueries({ queryKey: current.queryKey });
  }, ms);
}

/** Quietly invalidates one exact query with a minimum cooldown (`QUIET_GAP_MS`) between background refetches. */
export function invalidateQuietly(queryKey: QueryKey, gapMs = QUIET_GAP_MS) {
  const hash = hashKey(queryKey);
  const existing = quietTimers.get(hash);
  if (existing !== undefined) return;
  const now = Date.now();
  const last = lastQuietAt.get(hash) ?? 0;
  const wait = last + gapMs - now;
  const run = () => {
    quietTimers.delete(hash);
    lastQuietAt.set(hash, Date.now());
    void queryClient.invalidateQueries({ queryKey, exact: true });
  };
  if (wait > 0) {
    quietTimers.set(hash, setTimeout(run, wait));
  } else {
    run();
  }
}

export function cancelQuietTimer(queryKey: QueryKey) {
  const hash = hashKey(queryKey);
  const timer = quietTimers.get(hash);
  if (timer !== undefined) {
    clearTimeout(timer);
    quietTimers.delete(hash);
  }
}

/** Cancel all in-flight queries and wipe memory + IndexedDB snapshots on account switch/logout. */
export function resetQueryCache() {
  for (const timer of quietTimers.values()) clearTimeout(timer);
  quietTimers.clear();
  lastQuietAt.clear();
  for (const bucket of coalesced.values()) {
    if (bucket.timer !== undefined) clearTimeout(bucket.timer);
  }
  coalesced.clear();
  if (favoriteLikedTimer !== undefined) {
    clearTimeout(favoriteLikedTimer);
    favoriteLikedTimer = undefined;
  }
  void queryClient.cancelQueries();
  queryClient.clear();
  forgetSnapshots();
}

// --- typed domain invalidators (replacing data `window` events) ------------------------------------------------------

export type FavoriteChange = { ref?: string; star?: boolean; artistsChanged?: boolean };

const trackEditedSubs = new Set<() => void>();
const favoriteSubs = new Set<(detail: FavoriteChange) => void>();
let favoriteLikedTimer: ReturnType<typeof setTimeout> | undefined;

export function onTrackEdited(fn: () => void): () => void {
  trackEditedSubs.add(fn);
  return () => { trackEditedSubs.delete(fn); };
}

export function onFavoriteChanged(fn: (detail: FavoriteChange) => void): () => void {
  favoriteSubs.add(fn);
  return () => { favoriteSubs.delete(fn); };
}

/** Track/album metadata, artwork, versions or files changed: refresh affected query domains and non-query stores. */
export function invalidateTrackEdited() {
  for (const key of [
    qk.library.all,
    qk.catalog.all,
    qk.tidy.all,
    qk.search.all,
    qk.forYou.all,
    qk.downloads.all,
    ['source'] as const,
    ['http'] as const,
  ]) {
    void queryClient.invalidateQueries({ queryKey: key });
  }
  for (const fn of trackEditedSubs) fn();
}

/** A ♥ was set or removed on a track, album or artist: refresh liked lists, artist pages, imports, and local stores. */
export function invalidateFavorite(detail: FavoriteChange = {}) {
  void queryClient.invalidateQueries({ queryKey: qk.library.likedRoot });
  void queryClient.invalidateQueries({ queryKey: qk.catalog.artistRoot });
  void queryClient.invalidateQueries({
    predicate: (q) => q.queryKey[0] === 'source' && typeof q.queryKey[1] === 'string' && q.queryKey[1].startsWith('artist:'),
  });
  void queryClient.invalidateQueries({ queryKey: qk.imports.all });
  // Navidrome mirror updates asynchronously after a Hub ♥; schedule one coalesced follow-up refresh.
  if (favoriteLikedTimer !== undefined) clearTimeout(favoriteLikedTimer);
  favoriteLikedTimer = setTimeout(() => {
    favoriteLikedTimer = undefined;
    void queryClient.invalidateQueries({ queryKey: qk.library.likedRoot });
  }, 1500);
  for (const fn of favoriteSubs) fn(detail);
}

export function invalidateForYou() {
  void queryClient.invalidateQueries({ queryKey: qk.forYou.all });
}

export function invalidateSelections() {
  void queryClient.invalidateQueries({ queryKey: qk.library.selections() });
}

export function invalidateTelegramLink() {
  void queryClient.invalidateQueries({ queryKey: qk.system.telegram() });
}

export function invalidateAlbumPages() {
  void queryClient.invalidateQueries({ queryKey: qk.catalog.albumRoot });
  void queryClient.invalidateQueries({ queryKey: qk.catalog.artistRoot });
  void queryClient.invalidateQueries({ queryKey: ['source'] });
  invalidateHttpPrefix('/api/catalog/album/');
  invalidateHttpPrefix('/api/catalog/artist/');
}

/** Invalidate HTTP-keyed cache entries by URL prefix plus their corresponding domain query prefixes. */
export function invalidateHttpPrefix(prefix = '') {
  queryClient.removeQueries({
    predicate: (q) => q.queryKey[0] === 'http' && typeof q.queryKey[1] === 'string' && q.queryKey[1].startsWith(prefix),
  });
  if (!prefix || prefix === '/api/') {
    void queryClient.invalidateQueries({ queryKey: qk.catalog.all });
    void queryClient.invalidateQueries({ queryKey: qk.library.all });
    void queryClient.invalidateQueries({ queryKey: qk.search.all });
    void queryClient.invalidateQueries({ queryKey: ['source'] });
    return;
  }
  if (prefix.startsWith('/api/catalog/album')) {
    void queryClient.invalidateQueries({ queryKey: qk.catalog.albumRoot });
    void queryClient.invalidateQueries({ queryKey: ['source'] });
  } else if (prefix.startsWith('/api/catalog/artist')) {
    void queryClient.invalidateQueries({ queryKey: qk.catalog.artistRoot });
    void queryClient.invalidateQueries({ queryKey: ['source'] });
  } else if (prefix.startsWith('/api/catalog')) {
    void queryClient.invalidateQueries({ queryKey: qk.catalog.all });
    void queryClient.invalidateQueries({ queryKey: ['source'] });
  }
  if (prefix.startsWith('/api/search')) void queryClient.invalidateQueries({ queryKey: qk.search.all });
  if (prefix.startsWith('/api/library') || prefix.startsWith('/api/nd')) void queryClient.invalidateQueries({ queryKey: qk.library.all });
  if (prefix.startsWith('/api/playlists')) void queryClient.invalidateQueries({ queryKey: qk.library.playlists() });
}
