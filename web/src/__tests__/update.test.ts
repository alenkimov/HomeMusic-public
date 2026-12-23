import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const store = new Map<string, string>();
const sessionStorageMock = {
  getItem: (k: string) => store.get(k) ?? null,
  setItem: (k: string, v: string) => { store.set(k, v); },
  removeItem: (k: string) => { store.delete(k); },
  clear: () => { store.clear(); },
};

let busy = false;
let serverBuild: string | null = 'build-1';
const reloadSpy = vi.fn();
const updateSpy = vi.fn(async () => {});

vi.mock('../lib/listen', () => ({ listenBusy: () => busy }));
vi.mock('../lib/reach', () => ({
  hubFetch: vi.fn(async () => ({
    ok: true,
    json: async () => ({ web_build: serverBuild }),
  })),
}));

beforeEach(() => {
  vi.resetModules();
  store.clear();
  busy = false;
  serverBuild = 'build-1';
  reloadSpy.mockClear();
  updateSpy.mockClear();
  vi.stubGlobal('__HM_BUILD__', 'build-1');
  vi.stubGlobal('HTMLInputElement', class {});
  vi.stubGlobal('HTMLTextAreaElement', class {});
  vi.stubGlobal('sessionStorage', sessionStorageMock);
  vi.stubGlobal('document', {
    visibilityState: 'visible',
    activeElement: null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {},
  });
  vi.stubGlobal('window', {
    location: { hash: '#/home', reload: reloadSpy },
    addEventListener: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
  });
  vi.stubGlobal('navigator', {
    serviceWorker: {
      controller: null,
      addEventListener: () => {},
      getRegistration: async () => ({ update: updateSpy, installing: null, waiting: null }),
    },
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('update banner and reliable reload', () => {
  it('auto-reloads quietly when a new build appears while idle', async () => {
    serverBuild = 'build-2';
    const mod = await import('../lib/update');
    mod.startUpdateWatcher();
    await vi.waitFor(() => expect(reloadSpy).toHaveBeenCalledTimes(1));
    expect(sessionStorage.getItem('hm-reloaded-for')).toBe('build-2');
    expect(mod.getUpdateState().available).toBe('build-2');
  });

  it('defers reload and surfaces update state while playback is busy', async () => {
    busy = true;
    serverBuild = 'build-2';
    const mod = await import('../lib/update');
    mod.startUpdateWatcher();
    await vi.waitFor(() => expect(mod.getUpdateState().available).toBe('build-2'));
    expect(reloadSpy).not.toHaveBeenCalled();

    mod.dismissUpdate();
    expect(mod.getUpdateState().dismissedFor).toBe('build-2');
    expect(sessionStorage.getItem('hm-update-dismissed')).toBe('build-2');

    // Manual apply bypasses listenBusy() and RELOADED_FOR
    store.set('hm-reloaded-for', 'build-2');
    await mod.applyUpdateNow();
    expect(reloadSpy).toHaveBeenCalledTimes(1);
  });

  it('runs registration.update() before reloading when applying manually with an older active SW', async () => {
    busy = true;
    serverBuild = 'build-2';
    vi.stubGlobal('MessageChannel', class {
      port1: { onmessage: ((e: { data: string }) => void) | null } = { onmessage: null };
      port2 = {
        send: (data: string) => {
          this.port1.onmessage?.({ data });
        },
      };
    });
    vi.stubGlobal('navigator', {
      serviceWorker: {
        controller: {
          postMessage: (_msg: unknown, ports: { send: (data: string) => void }[]) => {
            ports[0].send('build-1');
          },
        },
        addEventListener: () => {},
        getRegistration: async () => ({ update: updateSpy, installing: null, waiting: null }),
      },
    });
    const mod = await import('../lib/update');
    mod.startUpdateWatcher();
    await vi.waitFor(() => expect(mod.getUpdateState().available).toBe('build-2'));
    expect(reloadSpy).not.toHaveBeenCalled();

    await mod.applyUpdateNow();
    expect(updateSpy).toHaveBeenCalledTimes(1);
    expect(reloadSpy).toHaveBeenCalledTimes(1);
  });
});
