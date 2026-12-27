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
  readPlayerCardStyle,
  setPlayerCardStyle,
  usePlayerCardStyle,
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

  it('defaults to solid when unset, invalid, or storage throws', () => {
    expect(readPlayerCardStyle()).toBe('solid');

    localStorage.setItem('hm-player-card-style', 'unknown-style');
    expect(readPlayerCardStyle()).toBe('solid');

    localStorage.setItem('hm-player-card-style', '');
    expect(readPlayerCardStyle()).toBe('solid');

    vi.stubGlobal('localStorage', {
      getItem: () => {
        throw new Error('blocked');
      },
      setItem: () => {
        throw new Error('blocked');
      },
    });
    expect(readPlayerCardStyle()).toBe('solid');
    expect(() => setPlayerCardStyle('liquid')).not.toThrow();
  });

  it('persists all 4 styles and notifies subscribers on change', () => {
    expect(PLAYER_CARD_STYLES).toEqual(['solid', 'liquid', 'smoked', 'unified']);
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
});
