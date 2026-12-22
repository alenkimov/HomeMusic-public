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

  it('reloads once per build and route, avoids loops on repeat failure, and ignores non-chunk errors', async () => {
    const { reloadOnStaleChunk } = await import('../components/ErrorBoundary');
    const err = new TypeError('Failed to fetch dynamically imported module: https://host/assets/ForYou-abc.js');

    expect(reloadOnStaleChunk(new Error('ordinary render bug'))).toBe(false);
    expect(reloadOnStaleChunk(err)).toBe(true);
    await vi.waitFor(() => expect(reloadMock).toHaveBeenCalledTimes(1));
    expect(sessionStorage.getItem('hm-reloaded-for')).toBe('build-2');

    expect(reloadOnStaleChunk(err)).toBe(false);
    expect(reloadMock).toHaveBeenCalledTimes(1);
  });
});
