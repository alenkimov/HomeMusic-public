import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TrackOut } from '../api/types';

// Minimal stateful React hook harness so we can test useSearchField / useListSearch transitions in Node without jsdom.
const slots: unknown[] = [];
let cursor = 0;

function nextSlot<T>(init: () => T): { idx: number; val: T } {
  const idx = cursor++;
  if (!(idx in slots)) slots[idx] = init();
  return { idx, val: slots[idx] as T };
}

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useState: <T>(initial: T | (() => T)) => {
      const { idx, val } = nextSlot(() =>
        typeof initial === 'function' ? (initial as () => T)() : initial,
      );
      const setter = (next: T | ((prev: T) => T)) => {
        const prev = slots[idx] as T;
        slots[idx] = typeof next === 'function' ? (next as (p: T) => T)(prev) : next;
      };
      return [val, setter] as const;
    },
    useRef: <T>(initial: T) => nextSlot(() => ({ current: initial })).val,
    useMemo: <T>(factory: () => T) => factory(),
    useEffect: () => undefined,
    useLayoutEffect: () => undefined,
    useCallback: <T extends (...args: never[]) => unknown>(fn: T) => fn,
    useContext: <T>(ctx: { _currentValue?: T }) => ctx._currentValue as T,
    useSyncExternalStore: <T>(_sub: (cb: () => void) => () => void, snap: () => T) => snap(),
  };
});

function makeStorage() {
  const data = new Map<string, string>();
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => { data.set(k, v); },
    removeItem: (k: string) => { data.delete(k); },
    clear: () => { data.clear(); },
  };
}

function resetHarness() {
  slots.length = 0;
  cursor = 0;
}

function renderHook<T>(fn: () => T): T {
  let result!: T;
  for (let pass = 0; pass < 4; pass++) {
    cursor = 0;
    result = fn();
  }
  return result;
}

const mkTrack = (ref: string, title: string, artist = 'Artist'): TrackOut => ({
  ref,
  title,
  artist,
  duration_s: 180,
} as TrackOut);

describe('useSearchField / useListSearch with keepQueryOnClose', () => {
  let sessionStore: ReturnType<typeof makeStorage>;

  beforeEach(async () => {
    resetHarness();
    sessionStore = makeStorage();
    vi.stubGlobal('sessionStorage', sessionStore);
    vi.stubGlobal('document', {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      hidden: false,
      visibilityState: 'visible',
      activeElement: null,
      documentElement: { dataset: {}, style: { setProperty: vi.fn(), getPropertyValue: () => '' } },
    });
    vi.stubGlobal('window', {
      location: { hash: '#/playlist/pl1' },
      history: { state: null },
      matchMedia: () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      scrollTo: vi.fn(),
      setTimeout,
      clearTimeout,
      setInterval: vi.fn(() => 1),
      clearInterval: vi.fn(),
    });
    const { setApiAccount } = await import('../api/http');
    setApiAccount(1);
    const { setSavedListSearch } = await import('../lib/listSearchStore');
    setSavedListSearch('/playlist/pl1', '');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('dismiss() closes input dock while preserving q in state and sessionStorage; clear() wipes q', async () => {
    const { useSearchField } = await import('../components/ListSearch');
    const { getSavedListSearch, setSavedListSearch } = await import('../lib/listSearchStore');

    setSavedListSearch('/playlist/pl1', 'Король и Шут');
    let state = renderHook(() =>
      useSearchField('Поиск', '/playlist/pl1', false, { keepQueryOnClose: true }),
    );
    expect(state.q).toBe('Король и Шут');
    expect(state.open).toBe(false);

    // Tapping the search pill opens the input dock
    state.show();
    state = renderHook(() =>
      useSearchField('Поиск', '/playlist/pl1', false, { keepQueryOnClose: true }),
    );
    expect(state.open).toBe(true);
    expect(state.alone).toBe(true);

    // Submitting or closing dock calls dismiss(): open -> false, q remains active
    state.dismiss();
    state = renderHook(() =>
      useSearchField('Поиск', '/playlist/pl1', false, { keepQueryOnClose: true }),
    );
    expect(state.open).toBe(false);
    expect(state.alone).toBe(false);
    expect(state.q).toBe('Король и Шут');
    expect(getSavedListSearch('/playlist/pl1')).toBe('Король и Шут');

    // Clicking the trailing x on the search pill calls clear(): q -> '', sessionStorage cleared
    state.clear();
    state = renderHook(() =>
      useSearchField('Поиск', '/playlist/pl1', false, { keepQueryOnClose: true }),
    );
    expect(state.q).toBe('');
    expect(getSavedListSearch('/playlist/pl1')).toBe('');
  });

  it('restores saved query on remount with open === false when keepQueryOnClose is true, unlike default screens', async () => {
    const { useListSearch } = await import('../components/ListSearch');
    const { setSavedListSearch } = await import('../lib/listSearchStore');

    setSavedListSearch('/playlist/pl1', 'Лесник');
    const tracks = [
      mkTrack('t1', 'Лесник', 'Король и Шут'),
      mkTrack('t2', 'Кукла колдуна', 'Король и Шут'),
    ];

    const decoupled = renderHook(() =>
      useListSearch(tracks, undefined, '/playlist/pl1', { keepQueryOnClose: true }),
    );
    expect(decoupled.q).toBe('Лесник');
    expect(decoupled.open).toBe(false);
    expect(decoupled.alone).toBe(false);
    expect(decoupled.found?.map((f) => f.index)).toEqual([0]);

    // Remounting after back navigation starts with fresh hook state and still keeps open === false
    resetHarness();
    const remounted = renderHook(() =>
      useListSearch(tracks, undefined, '/playlist/pl1', { keepQueryOnClose: true }),
    );
    expect(remounted.q).toBe('Лесник');
    expect(remounted.open).toBe(false);

    // Default screens (without keepQueryOnClose) keep the prior auto-open behavior
    resetHarness();
    const legacy = renderHook(() => useListSearch(tracks, undefined, '/playlist/pl1'));
    expect(legacy.open).toBe(true);
    expect(legacy.alone).toBe(true);
  });
});
