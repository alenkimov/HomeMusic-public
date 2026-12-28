import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

describe('isMediaEntityPath', () => {
  beforeEach(() => {
    vi.resetModules();
    const store = new Map<string, string>();
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v); },
      removeItem: (k: string) => { store.delete(k); },
    });
    vi.stubGlobal('document', {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      hidden: true,
      visibilityState: 'hidden',
      documentElement: { style: { setProperty: vi.fn() } },
    });
    vi.stubGlobal('window', {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout,
      clearTimeout,
      setInterval: vi.fn(() => 1),
      clearInterval: vi.fn(),
      matchMedia: vi.fn(() => ({
        matches: false,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
      location: { hash: '#/home', origin: 'https://music.example.test' },
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('accepts genuine music and media entity routes', async () => {
    const { isMediaEntityPath } = await import('../components/LibraryContextMenu');
    const valid = [
      '/playlist/42',
      '/spotify/playlist/abc',
      '/album/123',
      '/album/ym:99',
      '/lib/album/7',
      '/artist/55',
      '/lib/artist/9',
      '/liked',
      '/mix',
      '/mix/2',
      '/discoveries',
      '/auto/top-month',
      '/auto/top-year',
      '/auto/top-all',
      '/auto/forgotten',
      '/selection/12',
    ];
    for (const path of valid) {
      expect(isMediaEntityPath(path), path).toBe(true);
    }
  });

  it('rejects navigation, utility, user, and admin routes', async () => {
    const { isMediaEntityPath } = await import('../components/LibraryContextMenu');
    const invalid = [
      '/',
      '/home',
      '/search',
      '/tags',
      '/selection/library',
      '/downloads',
      '/subscriptions',
      '/users',
      '/community/map',
      '/user/me',
      '/user/42',
      '/more',
      '/library',
      '/library/search',
      '/playlists',
      '/liked/albums',
      '/offline',
      '/upload',
      '/history',
      '/tidy',
      '/quality',
      '/admin/backup',
    ];
    for (const path of invalid) {
      expect(isMediaEntityPath(path), path).toBe(false);
    }
  });
});
