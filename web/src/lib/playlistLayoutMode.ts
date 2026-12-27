import { useSyncExternalStore } from 'react';

// shortcut: live A/B switch between Variant 1 (pills) and Variant 2 (header) for operator testing; remove losing variant once chosen
export type PlaylistLayoutMode = 'pills' | 'header';

const STORAGE_KEY = 'hm-playlist-layout-mode';
let fallbackMode: PlaylistLayoutMode = 'pills';
const listeners = new Set<() => void>();

function readStoredMode(): PlaylistLayoutMode {
  try {
    if (typeof localStorage === 'undefined') return fallbackMode;
    return localStorage.getItem(STORAGE_KEY) === 'header' ? 'header' : 'pills';
  } catch {
    return fallbackMode;
  }
}

function emit(): void {
  for (const fn of listeners) fn();
}

function onStorage(e: StorageEvent): void {
  if (e.key === STORAGE_KEY) emit();
}

function subscribe(cb: () => void): () => void {
  if (listeners.size === 0 && typeof window !== 'undefined') {
    window.addEventListener('storage', onStorage);
  }
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
    if (listeners.size === 0 && typeof window !== 'undefined') {
      window.removeEventListener('storage', onStorage);
    }
  };
}

export function getPlaylistLayoutMode(): PlaylistLayoutMode {
  return readStoredMode();
}

export function setPlaylistLayoutMode(mode: PlaylistLayoutMode): void {
  fallbackMode = mode;
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(STORAGE_KEY, mode);
    }
  } catch {
    /* storage optional */
  }
  emit();
}

const DEFAULT_MODE: PlaylistLayoutMode = 'pills';

export function usePlaylistLayoutMode(): [PlaylistLayoutMode, (mode: PlaylistLayoutMode) => void] {
  const mode = useSyncExternalStore(subscribe, getPlaylistLayoutMode, () => DEFAULT_MODE);
  return [mode, setPlaylistLayoutMode];
}
