import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';
import type { resolveTopBarUpdate as ResolveTopBarUpdateFn, TopBarUpdateInput } from '../components/DesktopTopBar';
import type { resolveMoreTabAppearance as ResolveMoreTabAppearanceFn, resolveLibraryTabAppearance as ResolveLibraryTabAppearanceFn } from '../components/TabBar';

function makeStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() {
      return map.size;
    },
    clear() {
      map.clear();
    },
    getItem(k: string) {
      return map.get(k) ?? null;
    },
    key(i: number) {
      return [...map.keys()][i] ?? null;
    },
    removeItem(k: string) {
      map.delete(k);
    },
    setItem(k: string, v: string) {
      map.set(k, String(v));
    },
  };
}

let resolveTopBarUpdate: typeof ResolveTopBarUpdateFn;
let resolveMoreTabAppearance: typeof ResolveMoreTabAppearanceFn;
let resolveLibraryTabAppearance: typeof ResolveLibraryTabAppearanceFn;

beforeAll(async () => {
  vi.stubGlobal('__HM_BUILD__', 'dev');
  vi.stubGlobal('localStorage', makeStorage());
  vi.stubGlobal('sessionStorage', makeStorage());
  vi.stubGlobal('navigator', { userAgent: 'vitest', onLine: true });
  vi.stubGlobal('document', {
    documentElement: { dataset: {} },
    visibilityState: 'visible',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    querySelector: vi.fn(() => null),
    querySelectorAll: vi.fn(() => []),
  });
  vi.stubGlobal('window', {
    location: { hash: '#/home', origin: 'http://localhost', pathname: '/' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    setInterval: vi.fn(),
    clearInterval: vi.fn(),
    setTimeout,
    clearTimeout,
  });

  const topBarMod = await import('../components/DesktopTopBar');
  const tabBarMod = await import('../components/TabBar');
  resolveTopBarUpdate = topBarMod.resolveTopBarUpdate;
  resolveMoreTabAppearance = tabBarMod.resolveMoreTabAppearance;
  resolveLibraryTabAppearance = tabBarMod.resolveLibraryTabAppearance;
});

afterAll(() => {
  vi.unstubAllGlobals();
});

function baseTopBarInput(overrides: Partial<TopBarUpdateInput> = {}): TopBarUpdateInput {
  return {
    nativeWin: false,
    winPhase: 'idle',
    winDownloadedBytes: 0,
    winTotalBytes: 0,
    winSkippedCode: null,
    winLatestAvailable: false,
    winLatestCode: 0,
    winLatestVersion: null,
    winCurrentCode: 100,
    webAvailable: null,
    webApplying: false,
    ...overrides,
  };
}

describe('resolveTopBarUpdate', () => {
  it('prioritizes native Windows applying, downloading, and waiting_track phases over web updates', () => {
    expect(
      resolveTopBarUpdate(
        baseTopBarInput({
          nativeWin: true,
          winPhase: 'applying',
          webAvailable: 'build-99',
        }),
      ),
    ).toEqual({ kind: 'win_applying' });

    expect(
      resolveTopBarUpdate(
        baseTopBarInput({
          nativeWin: true,
          winPhase: 'downloading',
          winDownloadedBytes: 512,
          winTotalBytes: 1024,
          webAvailable: 'build-99',
        }),
      ),
    ).toEqual({ kind: 'win_downloading', pct: 50 });

    expect(
      resolveTopBarUpdate(
        baseTopBarInput({
          nativeWin: true,
          winPhase: 'downloading',
          winDownloadedBytes: 100,
          winTotalBytes: 0,
        }),
      ),
    ).toEqual({ kind: 'win_downloading', pct: null });

    expect(
      resolveTopBarUpdate(
        baseTopBarInput({
          nativeWin: true,
          winPhase: 'waiting_track',
          webAvailable: 'build-99',
        }),
      ),
    ).toEqual({ kind: 'win_waiting' });
  });

  it('shows native Windows update pill when newer unskipped build is available and supersedes web update', () => {
    expect(
      resolveTopBarUpdate(
        baseTopBarInput({
          nativeWin: true,
          winPhase: 'idle',
          winLatestAvailable: true,
          winLatestCode: 105,
          winLatestVersion: '1.0.5',
          winCurrentCode: 100,
          webAvailable: 'build-99',
        }),
      ),
    ).toEqual({ kind: 'win_available', versionName: '1.0.5' });

    // Error phase still offers reopening the Windows update sheet.
    expect(
      resolveTopBarUpdate(
        baseTopBarInput({
          nativeWin: true,
          winPhase: 'error',
          winLatestAvailable: true,
          winLatestCode: 105,
          winLatestVersion: '1.0.5',
          winCurrentCode: 100,
        }),
      ),
    ).toEqual({ kind: 'win_available', versionName: '1.0.5' });
  });

  it('falls back to web update pill when Windows update is skipped, current, or not native Windows', () => {
    expect(
      resolveTopBarUpdate(
        baseTopBarInput({
          nativeWin: true,
          winLatestAvailable: true,
          winLatestCode: 105,
          winSkippedCode: 105,
          winCurrentCode: 100,
          webAvailable: 'build-99',
          webApplying: false,
        }),
      ),
    ).toEqual({ kind: 'web_available', applying: false });

    expect(
      resolveTopBarUpdate(
        baseTopBarInput({
          nativeWin: false,
          winPhase: 'downloading',
          winLatestAvailable: true,
          winLatestCode: 200,
          webAvailable: 'build-100',
          webApplying: true,
        }),
      ),
    ).toEqual({ kind: 'web_available', applying: true });

    expect(resolveTopBarUpdate(baseTopBarInput({ nativeWin: true, winLatestAvailable: true, winLatestCode: 100 }))).toBeNull();
  });
});

describe('resolveMoreTabAppearance (stable settings icon + dot)', () => {
  it('keeps settings icon and returns info dotTone when offline even if an update is available', () => {
    expect(resolveMoreTabAppearance(true, true)).toEqual({ icon: 'settings', dotTone: 'info' });
    expect(resolveMoreTabAppearance(true, false)).toEqual({ icon: 'settings', dotTone: 'info' });
  });

  it('keeps settings icon and returns accent dotTone when online with any update', () => {
    expect(resolveMoreTabAppearance(false, true)).toEqual({ icon: 'settings', dotTone: 'accent' });
  });

  it('shows default settings icon with no dotTone when online with no updates', () => {
    expect(resolveMoreTabAppearance(false, false)).toEqual({ icon: 'settings' });
  });
});

describe('resolveLibraryTabAppearance (B2 morphing on /library)', () => {
  it('shows standard Библиотека without cycle dots when off /library or on all filter', () => {
    expect(resolveLibraryTabAppearance(false, 'playlists')).toEqual({
      label: 'Библиотека',
      icon: 'library',
      showCycleDots: false,
    });
    expect(resolveLibraryTabAppearance(true, 'all')).toEqual({
      label: 'Библиотека',
      icon: 'library',
      showCycleDots: false,
    });
  });

  it('morphs label, icon, and shows cycle dots on /library for active sub-filters', () => {
    expect(resolveLibraryTabAppearance(true, 'playlists')).toEqual({
      label: 'Плейлисты',
      icon: 'playlist',
      showCycleDots: true,
    });
    expect(resolveLibraryTabAppearance(true, 'albums')).toEqual({
      label: 'Альбомы',
      icon: 'disc',
      showCycleDots: true,
    });
    expect(resolveLibraryTabAppearance(true, 'artists')).toEqual({
      label: 'Артисты',
      icon: 'mic',
      showCycleDots: true,
    });
    expect(resolveLibraryTabAppearance(true, 'downloaded')).toEqual({
      label: 'Офлайн',
      icon: 'download',
      showCycleDots: true,
    });
    expect(resolveLibraryTabAppearance(true, 'tags')).toEqual({
      label: 'Теги',
      icon: 'tag',
      showCycleDots: true,
    });
  });
});
