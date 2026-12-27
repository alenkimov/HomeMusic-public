import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const listeners = new Set<() => void>();
const cleanups: Array<() => void> = [];

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useSyncExternalStore: <T>(
      subscribe: (cb: () => void) => () => void,
      getSnapshot: () => T,
    ) => {
      cleanups.push(
        subscribe(() => {
          for (const fn of listeners) fn();
        }),
      );
      return getSnapshot();
    },
  };
});

import {
  getPlaylistLayoutMode,
  setPlaylistLayoutMode,
  usePlaylistLayoutMode,
} from '../lib/playlistLayoutMode';

function makeStorage() {
  const data = new Map<string, string>();
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => { data.set(k, v); },
    removeItem: (k: string) => { data.delete(k); },
    clear: () => { data.clear(); },
  };
}

describe('playlistLayoutMode store', () => {
  let storage: ReturnType<typeof makeStorage>;

  beforeEach(() => {
    listeners.clear();
    storage = makeStorage();
    vi.stubGlobal('localStorage', storage);
  });

  afterEach(() => {
    while (cleanups.length) cleanups.pop()?.();
    vi.unstubAllGlobals();
  });

  it('defaults to pills when nothing is stored', () => {
    expect(getPlaylistLayoutMode()).toBe('pills');
    const [mode] = usePlaylistLayoutMode();
    expect(mode).toBe('pills');
  });

  it('persists toggling between pills and header in localStorage and notifies subscribers', () => {
    const notifySpy = vi.fn();
    listeners.add(notifySpy);

    const [, setMode] = usePlaylistLayoutMode();
    setMode('header');
    expect(getPlaylistLayoutMode()).toBe('header');
    expect(storage.getItem('hm-playlist-layout-mode')).toBe('header');
    expect(notifySpy).toHaveBeenCalledTimes(1);
    expect(usePlaylistLayoutMode()[0]).toBe('header');

    setPlaylistLayoutMode('pills');
    expect(getPlaylistLayoutMode()).toBe('pills');
    expect(storage.getItem('hm-playlist-layout-mode')).toBe('pills');
    expect(notifySpy).toHaveBeenCalledTimes(3);
    expect(usePlaylistLayoutMode()[0]).toBe('pills');
  });

  it('falls back to pills for invalid stored values', () => {
    storage.setItem('hm-playlist-layout-mode', 'unknown');
    expect(getPlaylistLayoutMode()).toBe('pills');
  });
});
