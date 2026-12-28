import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { shouldFocusSearchOnTabTap as ShouldFocusSearchFn } from '../components/TabBar';
import type {
  getPillWaveEnabled as GetPillWaveFn,
  setPillWaveEnabled as SetPillWaveFn,
} from '../lib/pillWave';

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

let storage: Storage;
let getPillWaveEnabled: typeof GetPillWaveFn;
let setPillWaveEnabled: typeof SetPillWaveFn;
let shouldFocusSearchOnTabTap: typeof ShouldFocusSearchFn;

beforeAll(async () => {
  storage = makeStorage();
  vi.stubGlobal('__HM_BUILD__', 'dev');
  vi.stubGlobal('localStorage', storage);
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

  const pillWaveMod = await import('../lib/pillWave');
  const tabBarMod = await import('../components/TabBar');
  getPillWaveEnabled = pillWaveMod.getPillWaveEnabled;
  setPillWaveEnabled = pillWaveMod.setPillWaveEnabled;
  shouldFocusSearchOnTabTap = tabBarMod.shouldFocusSearchOnTabTap;
});

beforeEach(() => {
  storage.clear();
});

afterAll(() => {
  vi.unstubAllGlobals();
});

describe('pillWave preference store', () => {
  it('defaults to false and persists toggle changes', () => {
    expect(getPillWaveEnabled()).toBe(false);

    setPillWaveEnabled(true);
    expect(getPillWaveEnabled()).toBe(true);
    expect(storage.getItem('hm-pill-wave')).toBe('1');

    setPillWaveEnabled(false);
    expect(getPillWaveEnabled()).toBe(false);
    expect(storage.getItem('hm-pill-wave')).toBe('0');
  });
});

describe('shouldFocusSearchOnTabTap', () => {
  it('returns false on 1st tap from another tab and true on 2nd tap when already on search', () => {
    expect(shouldFocusSearchOnTabTap('search', false, '/search')).toBe(false);
    expect(shouldFocusSearchOnTabTap('search', false, '/search?q=muse')).toBe(false);

    expect(shouldFocusSearchOnTabTap('search', true, '/search')).toBe(true);
    expect(shouldFocusSearchOnTabTap('search', true, '/search?q=muse')).toBe(true);
  });

  it('returns false for non-search tabs or non-search targets', () => {
    expect(shouldFocusSearchOnTabTap('home', true, '/home')).toBe(false);
    expect(shouldFocusSearchOnTabTap('library', false, '/library')).toBe(false);
    expect(shouldFocusSearchOnTabTap('more', true, '/more')).toBe(false);
    expect(shouldFocusSearchOnTabTap('search', true, '/album/123')).toBe(false);
  });
});
