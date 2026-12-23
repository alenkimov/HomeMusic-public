import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const reloadMock = vi.fn();

describe('ErrorBoundary.reloadOnStaleChunk', () => {
  beforeEach(() => {
    vi.resetModules();
    reloadMock.mockReset();
    const store = new Map<string, string>();
    vi.stubGlobal('__HM_BUILD__', 'build-1');
    vi.stubGlobal('sessionStorage', {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => void store.set(k, v),
      removeItem: (k: string) => void store.delete(k),
    });
    vi.stubGlobal('window', {
      location: { hash: '#/for-you', reload: reloadMock },
    });
    vi.stubGlobal('navigator', {});
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response(JSON.stringify({ web_build: 'build-2' }), { status: 200 }))));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('reloads once per build and route, stays in-flight for duplicate callers, and avoids loops on repeat failure', async () => {
    const { reloadOnStaleChunk } = await import('../components/ErrorBoundary');
    const err = new TypeError('Failed to fetch dynamically imported module: https://host/assets/ForYou-abc.js');

    expect(reloadOnStaleChunk(new Error('ordinary render bug'))).toBe(false);
    expect(reloadOnStaleChunk(err)).toBe(true);
    // Duplicate caller while reload is already running (`vite:preloadError` + `lazyNamed`) must see `true`.
    expect(reloadOnStaleChunk(err)).toBe(true);
    await vi.waitFor(() => expect(reloadMock).toHaveBeenCalledTimes(1));
    expect(sessionStorage.getItem('hm-reloaded-for')).toBe('build-2');
  });

  it('skips automatic reload while offline or after storage-less retry guard trips', async () => {
    vi.stubGlobal('navigator', { onLine: false });
    const offlineMod = await import('../components/ErrorBoundary');
    const err = new TypeError('Failed to fetch dynamically imported module: https://host/assets/ForYou-abc.js');
    expect(offlineMod.reloadOnStaleChunk(err)).toBe(false);
    expect(reloadMock).toHaveBeenCalledTimes(0);

    vi.resetModules();
    vi.stubGlobal('navigator', { onLine: true });
    vi.stubGlobal('sessionStorage', {
      getItem: () => { throw new Error('blocked'); },
      setItem: () => { throw new Error('blocked'); },
      removeItem: () => { throw new Error('blocked'); },
    });
    const privMod = await import('../components/ErrorBoundary');
    expect(privMod.reloadOnStaleChunk(err)).toBe(true);
    await vi.waitFor(() => expect(reloadMock).toHaveBeenCalledTimes(1));
  });

  it('handles CSS preload errors and keeps lazyNamed pending while stale-chunk reload runs', async () => {
    const { lazyNamed, reloadOnStaleChunk } = await import('../components/ErrorBoundary');
    expect(reloadOnStaleChunk(new Error('Unable to preload CSS for /assets/Search-abc.css'))).toBe(true);
    await vi.waitFor(() => expect(reloadMock).toHaveBeenCalledTimes(1));

    // When a stale chunk fails (or an external preload handler returned undefined while reload is in flight),
    // lazyNamed must keep Suspense pending instead of throwing `Cannot read properties of undefined`.
    const Comp = lazyNamed(
      () => Promise.reject<{ SearchPage: () => null }>(new TypeError('Failed to fetch dynamically imported module: https://host/assets/Search-abc.js')),
      'SearchPage',
    );
    const init = Reflect.get(Comp, '_init') as (p: unknown) => unknown;
    const rawPayload = Reflect.get(Comp, '_payload');
    let settled = false;
    try {
      const p = init(rawPayload);
      if (p instanceof Promise) {
        void p.then(() => { settled = true; }, () => { settled = true; });
      }
    } catch (thrown) {
      if (thrown instanceof Promise) {
        void thrown.then(() => { settled = true; }, () => { settled = true; });
      } else {
        throw thrown;
      }
    }
    await Promise.resolve();
    expect(settled).toBe(false);
  });
});
