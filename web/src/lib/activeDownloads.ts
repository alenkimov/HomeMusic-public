// The active downloads badge (tab bar, sidebar, «Ещё»): the downloads under way, kept with the Hub's events.
import { api } from '../api/client';
import type { DownloadItemOut } from '../api/types';
import { hubEvents } from './events';
import { useSyncExternalStore } from 'react';
import { DOWNLOAD_ACTIVE } from './format';

const activeDownloads = new Set<number>();

// Number of active downloads (tab bar badge), kept in sync with the same data.
let activeCount = 0;
const activeListeners = new Set<() => void>();

function recount() {
  if (activeDownloads.size !== activeCount) {
    activeCount = activeDownloads.size;
    activeListeners.forEach((l) => l());
  }
}

export function useActiveDownloads(): number {
  return useSyncExternalStore(
    (l) => {
      activeListeners.add(l);
      return () => activeListeners.delete(l);
    },
    () => activeCount,
    () => 0,
  );
}

function remember(item: DownloadItemOut) {
  if (!item.quiet && DOWNLOAD_ACTIVE.includes(item.status)) activeDownloads.add(item.id);
  else activeDownloads.delete(item.id);
}

function seed(signal: AbortSignal) {
  void api
    .downloads(undefined, 300, signal)
    .then((items) => {
      if (signal.aborted) return;
      activeDownloads.clear();
      for (const it of items) remember(it);
      recount();
    })
    .catch((e) => console.debug('active downloads fetch failed', e));
}

function onDownload(item: DownloadItemOut) {
  remember(item);
  recount();
}

let stopFns: Array<() => void> = [];

export function startActiveDownloads() {
  stopActiveDownloads();
  const controller = new AbortController();
  const refresh = () => seed(controller.signal);
  let pendingSeed: number | undefined;
  refresh();
  stopFns = [
    () => {
      controller.abort();
      window.clearTimeout(pendingSeed);
    },
    hubEvents.on('download', onDownload),
    hubEvents.on('reconnect', refresh),
    // A new batch was queued: count its items before they start.
    hubEvents.on('batch', () => {
      pendingSeed ??= window.setTimeout(() => {
        pendingSeed = undefined;
        refresh();
      }, 800);
    }),
  ];
}

export function stopActiveDownloads() {
  stopFns.forEach((f) => f());
  stopFns = [];
  activeDownloads.clear();
  recount();
}
