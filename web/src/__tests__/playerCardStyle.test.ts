import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const storage = vi.hoisted(() => {
  const data = new Map<string, string>();
  const stub = {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => { data.set(k, v); },
    removeItem: (k: string) => { data.delete(k); },
    clear: () => { data.clear(); },
  };
  vi.stubGlobal('localStorage', stub);
  vi.stubGlobal('document', {
    hidden: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    documentElement: { dataset: {}, style: { setProperty: vi.fn() } },
  });
  return { data, stub };
});

vi.mock('../components/EntityMenus', () => ({
  AlbumMenu: () => null,
  CreditedArtistMenu: () => null,
  NdAlbumMenu: () => null,
}));
vi.mock('../components/Versions', () => ({ OtherVersions: () => null }));
vi.mock('../components/LikeButton', () => ({ LikeButton: () => null }));
vi.mock('../lib/findFile', () => ({
  filePickerTarget: () => null,
  openFindFile: vi.fn(),
}));

let hookUnsub: (() => void) | undefined;
let hookNotifications = 0;
let lastServerSnapshot: (() => unknown) | undefined;

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useSyncExternalStore: <T,>(
      sub: (cb: () => void) => () => void,
      getSnapshot: () => T,
      getServerSnapshot?: () => T,
    ) => {
      lastServerSnapshot = getServerSnapshot;
      hookUnsub?.();
      hookUnsub = sub(() => {
        hookNotifications++;
      });
      return getSnapshot();
    },
  };
});

import {
  PLAYER_CARD_STYLES,
  isPlayerCardUnified,
  readPlayerCardStyle,
  setPlayerCardStyle,
  setPlayerCardUnified,
  shouldAnimateSpotifyReveal,
  usePlayerCardStyle,
  usePlayerCardUnified,
} from '../components/PlayerDetails';

describe('player card style store', () => {
  beforeEach(() => {
    hookNotifications = 0;
    lastServerSnapshot = undefined;
    storage.data.clear();
    vi.stubGlobal('localStorage', storage.stub);
  });

  afterEach(() => {
    hookUnsub?.();
    hookUnsub = undefined;
    vi.stubGlobal('localStorage', storage.stub);
  });

  it('defaults to solid and unified=false when unset, invalid, or storage throws', () => {
    expect(readPlayerCardStyle()).toBe('solid');
    expect(isPlayerCardUnified()).toBe(false);

    localStorage.setItem('hm-player-card-style', 'unknown-style');
    expect(readPlayerCardStyle()).toBe('solid');

    localStorage.setItem('hm-player-card-style', '');
    expect(readPlayerCardStyle()).toBe('solid');

    localStorage.setItem('hm-player-card-unified', '0');
    expect(isPlayerCardUnified()).toBe(false);

    vi.stubGlobal('localStorage', {
      getItem: () => {
        throw new Error('blocked');
      },
      setItem: () => {
        throw new Error('blocked');
      },
    });
    expect(readPlayerCardStyle()).toBe('solid');
    expect(isPlayerCardUnified()).toBe(false);
    expect(() => setPlayerCardStyle('liquid')).not.toThrow();
    expect(() => setPlayerCardUnified(true)).not.toThrow();
  });

  it('persists all 3 materials and notifies subscribers on change', () => {
    expect(PLAYER_CARD_STYLES).toEqual(['solid', 'liquid', 'smoked']);
    expect(usePlayerCardStyle()).toBe('solid');
    expect(lastServerSnapshot?.()).toBe('solid');

    for (const style of PLAYER_CARD_STYLES) {
      const before = hookNotifications;
      setPlayerCardStyle(style);
      expect(localStorage.getItem('hm-player-card-style')).toBe(style);
      expect(readPlayerCardStyle()).toBe(style);
      expect(usePlayerCardStyle()).toBe(style);
      expect(hookNotifications).toBe(before + 1);
    }

    hookUnsub?.();
    hookUnsub = undefined;
    const afterUnsub = hookNotifications;
    setPlayerCardStyle('liquid');
    expect(hookNotifications).toBe(afterUnsub);
  });

  it('persists unified toggle independently and notifies subscribers', () => {
    expect(usePlayerCardUnified()).toBe(false);
    expect(lastServerSnapshot?.()).toBe(false);

    const beforeEnable = hookNotifications;
    setPlayerCardUnified(true);
    expect(localStorage.getItem('hm-player-card-unified')).toBe('1');
    expect(isPlayerCardUnified()).toBe(true);
    expect(usePlayerCardUnified()).toBe(true);
    expect(hookNotifications).toBe(beforeEnable + 1);

    const beforeDisable = hookNotifications;
    setPlayerCardUnified(false);
    expect(localStorage.getItem('hm-player-card-unified')).toBe('0');
    expect(isPlayerCardUnified()).toBe(false);
    expect(usePlayerCardUnified()).toBe(false);
    expect(hookNotifications).toBe(beforeDisable + 1);
  });

  it('migrates legacy unified, panel, and smoke values seamlessly', () => {
    localStorage.setItem('hm-player-card-style', 'unified');
    expect(readPlayerCardStyle()).toBe('liquid');
    expect(isPlayerCardUnified()).toBe(true);
    expect(localStorage.getItem('hm-player-card-style')).toBe('liquid');
    expect(localStorage.getItem('hm-player-card-unified')).toBe('1');

    storage.data.clear();
    localStorage.setItem('hm-player-card-style', 'panel');
    expect(isPlayerCardUnified()).toBe(true);
    expect(readPlayerCardStyle()).toBe('liquid');
    expect(localStorage.getItem('hm-player-card-style')).toBe('liquid');
    expect(localStorage.getItem('hm-player-card-unified')).toBe('1');

    storage.data.clear();
    localStorage.setItem('hm-player-card-style', 'unified');
    localStorage.setItem('hm-player-card-unified', '0');
    expect(readPlayerCardStyle()).toBe('liquid');
    expect(isPlayerCardUnified()).toBe(false);
    expect(localStorage.getItem('hm-player-card-unified')).toBe('0');

    storage.data.clear();
    localStorage.setItem('hm-player-card-style', 'smoke');
    expect(readPlayerCardStyle()).toBe('smoked');
    expect(isPlayerCardUnified()).toBe(false);
    expect(localStorage.getItem('hm-player-card-style')).toBe('smoked');
  });

  it('supports orthogonal material and unified combinations', () => {
    setPlayerCardStyle('smoked');
    setPlayerCardUnified(true);
    expect(readPlayerCardStyle()).toBe('smoked');
    expect(isPlayerCardUnified()).toBe(true);

    setPlayerCardStyle('solid');
    expect(readPlayerCardStyle()).toBe('solid');
    expect(isPlayerCardUnified()).toBe(true);

    setPlayerCardStyle('liquid');
    setPlayerCardUnified(false);
    expect(readPlayerCardStyle()).toBe('liquid');
    expect(isPlayerCardUnified()).toBe(false);
  });

  it('animates Spotify plays reveal only when count arrives asynchronously after mount', () => {
    expect(shouldAnimateSpotifyReveal(false, 120_000)).toBe(false);
    expect(shouldAnimateSpotifyReveal(false, 0)).toBe(false);
    expect(shouldAnimateSpotifyReveal(true, null)).toBe(false);
    expect(shouldAnimateSpotifyReveal(true, undefined)).toBe(false);
    expect(shouldAnimateSpotifyReveal(true, 0)).toBe(true);
    expect(shouldAnimateSpotifyReveal(true, 45_000)).toBe(true);
  });
});
