import { useSyncExternalStore } from 'react';
import { api, apiSessionSignal } from '../api/client';
import type { ShuffleMode } from '../api/types';
import { hubEvents } from './events';
import { readLast, writeLast } from './lastStore';
import { keep as keepChange, onChange as onOutboxChange, onDropped, onSettled, waiting, waits } from './outbox';
import { hubReachable } from './reach';

/** Per-list playback policy and synced shuffle modes (`off` / `on` / `smart`).
 *
 * Repeat remains global (Spotify model). Shuffle is remembered per playable list (`playlist:<id>`, `liked`,
 * `album:<id>`, `artist:<id>`, `selection:<id>`, `for-you:top-*`, `for-you:forgotten`) and synced across a
 * user's devices via the Hub, backed by sticky IndexedDB storage and `outbox` for offline changes.
 * Curated ordered feeds («Микс дня», «Открытия недели», «Моя волна») lock shuffle off. */

export interface ListPolicy {
  /** Whether shuffle can be toggled for this list/context. */
  allowShuffle: boolean;
  /** Whether smart shuffle (Hub recommendations interleaved) is in the shuffle cycle. */
  allowSmart: boolean;
  /** Whether the shuffle choice is remembered per list across visits and devices. */
  persistShuffle: boolean;
}

const FIXED_ORDER_LISTS = new Set(['for-you:mix', 'for-you:weekly']);

export const FILTERED_SUFFIX = ':filtered';
export const filteredListId = (id?: string | null): string | null => (id ? `${id}${FILTERED_SUFFIX}` : null);
export const isFilteredListId = (id?: string | null): boolean => !!id?.endsWith(FILTERED_SUFFIX);
export const baseListId = (id?: string | null): string | null =>
  id?.endsWith(FILTERED_SUFFIX) ? id.slice(0, -FILTERED_SUFFIX.length) : (id ?? null);

export function listPolicy(listId?: string | null, context?: string): ListPolicy {
  const base = baseListId(listId);
  const fixed =
    (!!base && FIXED_ORDER_LISTS.has(base)) ||
    (!!context && (context.startsWith('wave:') || context.startsWith('mix:') || context === 'mix' || context === 'discoveries'));
  if (fixed) return { allowShuffle: false, allowSmart: false, persistShuffle: false };
  if (isFilteredListId(listId)) {
    return { allowShuffle: true, allowSmart: false, persistShuffle: false };
  }
  const allowSmart = listId === 'liked' || !!listId?.startsWith('playlist:');
  const persistShuffle =
    !!listId &&
    (listId === 'liked' ||
      listId.startsWith('liked:artist:') ||
      listId.startsWith('playlist:') ||
      listId.startsWith('album:') ||
      listId.startsWith('nd-album:') ||
      listId.startsWith('artist:') ||
      listId.startsWith('nd-artist:') ||
      listId.startsWith('selection:') ||
      listId.startsWith('for-you:'));
  return { allowShuffle: true, allowSmart, persistShuffle };
}

export function nextShuffleMode(current: ShuffleMode, allowSmart: boolean): ShuffleMode {
  if (current === 'off') return 'on';
  if (current === 'on' && allowSmart) return 'smart';
  return 'off';
}

export function clampShuffleMode(mode: ShuffleMode, policy: ListPolicy): ShuffleMode {
  if (!policy.allowShuffle) return 'off';
  if (mode === 'smart' && !policy.allowSmart) return 'on';
  return mode;
}

/** Canonical list key for catalog/library entities so different URLs for the same item share one mode. */
export const playlistListId = (id: string) => `playlist:${id}`;
export const albumListId = (ref: string, releaseId?: number | null) => `album:${releaseId ?? ref}`;
export const ndAlbumListId = (id: string) => `nd-album:${id}`;
export const artistListId = (ref: string, hubArtistId?: number | null) => `artist:${hubArtistId ?? ref}`;
export const ndArtistListId = (id: string) => `nd-artist:${id}`;
export const selectionListId = (id: string) => (id === 'library' ? null : `selection:${id}`);
export const forYouListId = (kind: string) => `for-you:${kind}`;
export const likedListId = (artistId?: number) => (artistId !== undefined ? `liked:artist:${artistId}` : 'liked');

/** Extract the catalog/hub ref from an `artist:<ref>` listId (null for non-catalog or library-only lists). */
export function artistRefFromListId(listId?: string | null): string | null {
  if (isFilteredListId(listId)) return null;
  return listId?.startsWith('artist:') ? listId.slice('artist:'.length) : null;
}

// --- synced per-account store -------------------------------------------------------------------------------------

let account: number | null = null;
let epoch = 0;
let base: Record<string, ShuffleMode> = {};
let effective: Record<string, ShuffleMode> = {};
let transient: Record<string, ShuffleMode> = {};
let snapshot = { effective, transient };
let loaded = false;
let loading: Promise<void> | null = null;
const inFlight = new Map<string, { mode: ShuffleMode; seq: number }>();
let seqCounter = 0;
const subs = new Set<() => void>();

const subscribe = (cb: () => void) => {
  subs.add(cb);
  return () => void subs.delete(cb);
};

function emit() {
  snapshot = { effective, transient };
  subs.forEach((f) => f());
}

function rebuild() {
  const next: Record<string, ShuffleMode> = { ...base };
  for (const c of waiting()) {
    if (c.kind !== 'shuffle-mode') continue;
    if (c.mode === 'off') delete next[c.key];
    else next[c.key] = c.mode;
  }
  for (const [key, entry] of inFlight) {
    if (entry.mode === 'off') delete next[key];
    else next[key] = entry.mode;
  }
  effective = next;
  emit();
}

function persistSticky(forAccount: number | null, data: Record<string, ShuffleMode>) {
  if (forAccount != null) void writeLast(`sticky:${forAccount}:shuffle-modes`, data);
}

export function setPlaybackModesAccount(next: number | null) {
  if (next === account) return;
  account = next;
  if (next == null) return;
  const generation = epoch;
  void readLast(`sticky:${next}:shuffle-modes`).then((kept) => {
    if (generation !== epoch || loaded || !kept || typeof kept !== 'object') return;
    base = kept as Record<string, ShuffleMode>;
    rebuild();
  });
  void refreshPlaybackModes();
}

export function resetPlaybackModes() {
  epoch++;
  account = null;
  base = {};
  effective = {};
  transient = {};
  loaded = false;
  loading = null;
  inFlight.clear();
  emit();
}

function refreshPlaybackModes(): Promise<void> {
  const generation = epoch;
  const forAccount = account;
  const session = apiSessionSignal();
  loading ??= api
    .shuffleModes(session)
    .then((data) => {
      if (generation !== epoch || session.aborted) return;
      loaded = true;
      base = data;
      persistSticky(forAccount, data);
      rebuild();
    }, () => undefined)
    .finally(() => {
      if (generation === epoch) loading = null;
    });
  return loading;
}

export function getListShuffle(listId?: string | null, context?: string): ShuffleMode {
  const policy = listPolicy(listId, context);
  if (!policy.allowShuffle || !listId) return 'off';
  if (listId in transient) return clampShuffleMode(transient[listId], policy);
  const lookup = baseListId(listId) ?? listId;
  return clampShuffleMode(effective[lookup] ?? 'off', policy);
}

export function useListShuffle(listId?: string | null, context?: string): ShuffleMode {
  const snap = useSyncExternalStore(subscribe, () => snapshot, () => snapshot);
  const policy = listPolicy(listId, context);
  if (!policy.allowShuffle || !listId) return 'off';
  if (listId in snap.transient) return clampShuffleMode(snap.transient[listId], policy);
  const lookup = baseListId(listId) ?? listId;
  return clampShuffleMode(snap.effective[lookup] ?? 'off', policy);
}

/** Session-only shuffle toggle for transient filtered views (`:filtered`): keeps the base list's synced mode intact. */
export function setTransientShuffle(listId: string, mode: ShuffleMode) {
  const policy = listPolicy(listId);
  if (!policy.allowShuffle) return;
  transient = { ...transient, [listId]: clampShuffleMode(mode, policy) };
  emit();
}

/** Save a list's shuffle mode: updates immediately, persists in sticky storage, and syncs to the Hub / outbox. */
export function saveListShuffle(listId: string, mode: ShuffleMode) {
  const policy = listPolicy(listId);
  if (!policy.persistShuffle) return;
  const clean = clampShuffleMode(mode, policy);
  const forAccount = account;
  const generation = epoch;

  if (!hubReachable()) {
    keepChange({ kind: 'shuffle-mode', key: listId, mode: clean });
    rebuild();
    return;
  }

  const seq = ++seqCounter;
  inFlight.set(listId, { mode: clean, seq });
  rebuild();

  void api.setShuffleMode(listId, clean).then(
    (res) => {
      if (generation !== epoch) return;
      if (inFlight.get(listId)?.seq === seq) inFlight.delete(listId);
      const updated = { ...base };
      if (res.mode === 'off') delete updated[res.list_key];
      else updated[res.list_key] = res.mode;
      base = updated;
      persistSticky(forAccount, updated);
      rebuild();
    },
    (e) => {
      if (generation !== epoch) return;
      if (inFlight.get(listId)?.seq === seq) inFlight.delete(listId);
      if (waits(e)) keepChange({ kind: 'shuffle-mode', key: listId, mode: clean });
      rebuild();
    },
  );
}

hubEvents.on('shuffle_mode', ({ list_key, mode }) => {
  if (!list_key) return;
  const updated = { ...base };
  if (mode === 'off') delete updated[list_key];
  else updated[list_key] = mode;
  base = updated;
  persistSticky(account, updated);
  rebuild();
});
hubEvents.on('reconnect', () => {
  if (account != null) void refreshPlaybackModes();
});
onOutboxChange(() => rebuild());
onSettled((c, result) => {
  if (c.kind !== 'shuffle-mode') return;
  const res = result as { list_key?: string; mode?: ShuffleMode } | null;
  const key = res?.list_key ?? c.key;
  const mode = res?.mode ?? c.mode;
  const updated = { ...base };
  if (mode === 'off') delete updated[key];
  else updated[key] = mode;
  base = updated;
  persistSticky(account, updated);
  rebuild();
});
onDropped((c) => {
  if (c.kind !== 'shuffle-mode') return;
  rebuild();
  if (account != null) void refreshPlaybackModes();
});
