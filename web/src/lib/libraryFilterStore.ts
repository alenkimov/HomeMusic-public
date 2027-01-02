import { useSyncExternalStore } from 'react';
import type { IconName } from '../components/Icon';

export type LibraryFilter = 'all' | 'playlists' | 'albums' | 'artists' | 'downloaded' | 'tags';

export const LIBRARY_CYCLE_ORDER = ['all', 'playlists', 'albums', 'artists'] as const;

export interface LibraryTabMeta {
  label: string;
  icon: IconName;
}

const TAB_META: Record<LibraryFilter, LibraryTabMeta> = {
  all: { label: 'Библиотека', icon: 'library' },
  playlists: { label: 'Плейлисты', icon: 'playlist' },
  albums: { label: 'Альбомы', icon: 'disc' },
  artists: { label: 'Артисты', icon: 'mic' },
  downloaded: { label: 'Офлайн', icon: 'download' },
  tags: { label: 'Теги', icon: 'tag' },
};

let currentFilter: LibraryFilter = 'all';
const listeners = new Set<() => void>();

function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

export function getLibraryFilter(): LibraryFilter {
  return currentFilter;
}

export function useLibraryFilter(): LibraryFilter {
  return useSyncExternalStore(subscribe, getLibraryFilter, () => 'all');
}

export function setLibraryFilter(next: LibraryFilter): void {
  if (currentFilter === next) return;
  currentFilter = next;
  for (const fn of listeners) fn();
}

export function cycleLibraryFilterOnTabTap(): LibraryFilter {
  const idx = LIBRARY_CYCLE_ORDER.findIndex((item) => item === currentFilter);
  const next = LIBRARY_CYCLE_ORDER[(idx + 1) % LIBRARY_CYCLE_ORDER.length];
  setLibraryFilter(next);
  return next;
}

export function libraryFilterTabMeta(filter: LibraryFilter): LibraryTabMeta {
  return TAB_META[filter];
}
