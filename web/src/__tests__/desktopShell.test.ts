import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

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

function installBrowserStub(opts: { innerWidth?: number; initialHash?: string } = {}) {
  const storage = makeStorage();
  const stack: Array<{ state: unknown; hash: string }> = [{ state: { idx: 0 }, hash: opts.initialHash ?? '#/home' }];
  let cursor = 0;
  let width = opts.innerWidth ?? 1280;
  const listeners = new Map<string, Set<() => void>>();
  const dataset: Record<string, string> = {};

  const win = {
    get innerWidth() {
      return width;
    },
    set innerWidth(next: number) {
      width = next;
    },
    scrollY: 0,
    scrollTo: vi.fn(),
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    location: {
      get hash() {
        return stack[cursor].hash;
      },
      set hash(v: string) {
        stack[cursor].hash = v;
      },
    },
    history: {
      get state() {
        return stack[cursor].state;
      },
      pushState: vi.fn((state: unknown, _title: string, url: string) => {
        stack.splice(cursor + 1);
        stack.push({ state, hash: url });
        cursor = stack.length - 1;
      }),
      replaceState: vi.fn((state: unknown, _title: string, url: string) => {
        stack[cursor] = { state, hash: url };
      }),
      back: vi.fn(() => {
        if (cursor > 0) {
          cursor -= 1;
          listeners.get('popstate')?.forEach((fn) => fn());
          listeners.get('hashchange')?.forEach((fn) => fn());
        }
      }),
      forward: vi.fn(() => {
        if (cursor < stack.length - 1) {
          cursor += 1;
          listeners.get('popstate')?.forEach((fn) => fn());
          listeners.get('hashchange')?.forEach((fn) => fn());
        }
      }),
    },
    addEventListener: vi.fn((type: string, fn: () => void) => {
      let set = listeners.get(type);
      if (!set) {
        set = new Set();
        listeners.set(type, set);
      }
      set.add(fn);
    }),
    removeEventListener: vi.fn((type: string, fn: () => void) => {
      listeners.get(type)?.delete(fn);
    }),
    dispatchEvent: vi.fn((ev: Event) => {
      listeners.get(ev.type)?.forEach((fn) => fn());
      return true;
    }),
    requestAnimationFrame: vi.fn((cb: FrameRequestCallback) => {
      cb(0);
      return 1;
    }),
  };

  vi.stubGlobal('localStorage', storage);
  vi.stubGlobal('document', {
    documentElement: { dataset },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  vi.stubGlobal('window', win);
  vi.stubGlobal('requestAnimationFrame', win.requestAnimationFrame);

  return { storage, win, dataset };
}

describe('sidebarState', () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('defaults to expanded at 1280px and auto-collapses below 880px when unset', async () => {
    const { win, dataset, storage } = installBrowserStub({ innerWidth: 1280 });
    const { getSidebarCollapsed } = await import('../lib/sidebarState');

    expect(getSidebarCollapsed()).toBe(false);
    expect(dataset.sidebarCollapsed).toBe('0');
    expect(storage.getItem('hm-sidebar-collapsed')).toBeNull();

    win.innerWidth = 820;
    win.dispatchEvent(new Event('resize'));
    expect(getSidebarCollapsed()).toBe(true);
    expect(dataset.sidebarCollapsed).toBe('1');

    win.innerWidth = 960;
    win.dispatchEvent(new Event('resize'));
    expect(getSidebarCollapsed()).toBe(false);
    expect(dataset.sidebarCollapsed).toBe('0');
  });

  it('persists manual toggleSidebarCollapsed in localStorage and syncs dataset', async () => {
    const { win, dataset, storage } = installBrowserStub({ innerWidth: 1280 });
    const { getSidebarCollapsed, toggleSidebarCollapsed } = await import('../lib/sidebarState');

    toggleSidebarCollapsed();
    expect(getSidebarCollapsed()).toBe(true);
    expect(storage.getItem('hm-sidebar-collapsed')).toBe('1');
    expect(dataset.sidebarCollapsed).toBe('1');

    // Manual preference holds across window resizes.
    win.innerWidth = 1440;
    win.dispatchEvent(new Event('resize'));
    expect(getSidebarCollapsed()).toBe(true);

    toggleSidebarCollapsed();
    expect(getSidebarCollapsed()).toBe(false);
    expect(storage.getItem('hm-sidebar-collapsed')).toBe('0');
    expect(dataset.sidebarCollapsed).toBe('0');
  });
});

describe('globalSearchStore', () => {
  beforeEach(() => {
    vi.resetModules();
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-28T10:00:00Z'));
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('preserves active typing within 450ms and syncs route changes afterwards', async () => {
    const {
      commitGlobalSearch,
      getGlobalSearchState,
      resetGlobalSearchForTests,
      setGlobalSearchQuery,
      syncGlobalSearchFromRoute,
    } = await import('../lib/globalSearchStore');

    resetGlobalSearchForTests();

    setGlobalSearchQuery('кино ', { fromInput: true });
    const seqAfterTyping = getGlobalSearchState().immediateSeq;

    // Route sync arriving during active typing must not strip trailing spaces or clobber input.
    vi.advanceTimersByTime(200);
    syncGlobalSearchFromRoute('кино', 'catalog');
    expect(getGlobalSearchState().query).toBe('кино ');

    syncGlobalSearchFromRoute('другое', 'files');
    expect(getGlobalSearchState().query).toBe('кино ');
    expect(getGlobalSearchState().tab).toBe('catalog');

    // After the 450ms guard window, route navigation updates the store immediately.
    vi.advanceTimersByTime(300);
    syncGlobalSearchFromRoute('другое', 'files');
    expect(getGlobalSearchState().query).toBe('другое');
    expect(getGlobalSearchState().tab).toBe('files');
    expect(getGlobalSearchState().immediateSeq).toBe(seqAfterTyping + 1);

    const beforeCommit = getGlobalSearchState().immediateSeq;
    commitGlobalSearch();
    expect(getGlobalSearchState().immediateSeq).toBe(beforeCommit + 1);
  });
});

describe('router historyNavSnapshot', () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('tracks canBack and canForward across navigate, back, forward, and branch truncation', async () => {
    const { win } = installBrowserStub({ initialHash: '#/home' });
    const { historyNavSnapshot, navigate, resetHistoryNavForTests } = await import('../lib/router');
    resetHistoryNavForTests();

    expect(historyNavSnapshot()).toEqual({ canBack: false, canForward: false });

    navigate('/search');
    navigate('/tags');
    expect(historyNavSnapshot()).toEqual({ canBack: true, canForward: false });

    win.history.back();
    expect(historyNavSnapshot()).toEqual({ canBack: true, canForward: true });

    win.history.back();
    expect(historyNavSnapshot()).toEqual({ canBack: false, canForward: true });

    win.history.forward();
    expect(historyNavSnapshot()).toEqual({ canBack: true, canForward: true });

    // Navigating to a new route from the middle of history truncates the forward branch.
    navigate('/downloads');
    expect(historyNavSnapshot()).toEqual({ canBack: true, canForward: false });
  });
});
