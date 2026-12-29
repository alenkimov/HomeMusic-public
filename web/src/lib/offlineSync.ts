import { api } from '../api/client';
import type { TrackOut } from '../api/types';
import { hubEvents } from './events';
import { needsTrackFile } from './findFile';
import { estimateDeviceStorage } from './nativeIosFs';
import type { KeptList } from './offlineDb';
import { onFavoriteChanged } from './queryClient';
import { hubReachable, onHubBack } from './reach';

const SYNC_DELAY_MS = 3000;
const SYNC_GAP_MS = 30_000; // the library changes often while it downloads: the lists are read again at most this often
const SYNC_EVERY_MS = 60_000; // the app looked at again: not more often than this

export interface OfflineSyncDeps {
  lists: Map<string, KeptList>;
  offlineSupported: () => boolean;
  initOffline: () => Promise<void>;
  dropList: (key: string) => Promise<void>;
  keepList: (key: string, title: string, to: string, items: readonly TrackOut[]) => Promise<void>;
  syncList: (key: string, title: string, items: readonly TrackOut[]) => Promise<void>;
  sizeOf: (items: readonly TrackOut[]) => number;
  keepTexts: () => Promise<void>;
  keepCovers: () => Promise<void>;
  keepEnrichment?: () => Promise<void>;
}

/** A kept list as the Hub has it now (what has a file to play), or null when it is not there any more. */
async function listNow(key: string): Promise<{ title?: string; items: TrackOut[] } | null> {
  const playable = (items: readonly TrackOut[]) => items.filter((t) => !needsTrackFile(t));
  if (key === 'liked') return { items: playable((await api.ndLiked()).songs) };
  if (key.startsWith('playlist:')) {
    const p = await api.playlist(key.slice('playlist:'.length));
    return { title: p.name, items: playable(p.tracks) };
  }
  if (key.startsWith('foryou:')) return { items: playable((await api.forYouList(key.slice('foryou:'.length), {})).tracks) };
  return null;
}

export function createOfflineSync(deps: OfflineSyncDeps) {
  let syncTimer: number | undefined;
  let syncedAt = 0;
  let syncing: Promise<void> | null = null;

  /** «Скачивать „Любимое“»: the liked tracks kept on the device, new likes fetched as they come. `fits`: asked when the
   * browser gives less room than they take (how much they take, how much is left); false — not kept. */
  async function keepLiked(on: boolean, fits?: (need: number, free: number) => Promise<boolean>): Promise<void> {
    if (!on) return deps.dropList('liked');
    const now = await listNow('liked');
    if (!now) return;
    const room = await estimateDeviceStorage();
    const need = deps.sizeOf(now.items);
    const free = room?.quota != null ? room.quota - (room.usage ?? 0) : null;
    if (fits && free != null && need > free && !(await fits(need, Math.max(0, free)))) return;
    await deps.keepList('liked', 'Любимое', '/liked', now.items);
  }

  /** Every kept list brought up to date with the Hub. */
  function syncKept(): Promise<void> {
    if (!deps.offlineSupported()) return Promise.resolve();
    syncing ??= (async () => {
      await deps.initOffline();
      syncedAt = Date.now();
      for (const list of Array.from(deps.lists.values())) {
        if (!hubReachable()) break;
        try {
          const now = await listNow(list.key);
          if (now) await deps.syncList(list.key, now.title ?? list.title, now.items);
        } catch (e) {
          console.info('offline: a kept list was not brought up to date', list.key, e);
        }
      }
      await deps.keepTexts();
      await deps.keepCovers();
      await deps.keepEnrichment?.();
    })().finally(() => { syncing = null; });
    return syncing;
  }

  function syncSoon() {
    if (!deps.lists.size) return;
    window.clearTimeout(syncTimer);
    syncTimer = window.setTimeout(() => void syncKept(), Math.max(SYNC_DELAY_MS, syncedAt + SYNC_GAP_MS - Date.now()));
  }

  if (typeof window !== 'undefined') {
    // a ♥ given or taken back, a playlist changed, the library changed, a new issue of «Для вас»
    const LIST_CHANGES = new Set(['changed', 'imported', 'playlist', 'starred', 'unstarred', 'discoveries']);
    hubEvents.on('library', (e) => { if (LIST_CHANGES.has(e.kind)) syncSoon(); });
    hubEvents.on('reconnect', syncSoon);
    onFavoriteChanged(syncSoon);
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible' && Date.now() - syncedAt > SYNC_EVERY_MS) syncSoon();
    });
    onHubBack(syncSoon);
  }

  return { keepLiked, syncKept };
}
