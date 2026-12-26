import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const savedQueues = new Map<number, { id: string; queue: unknown[]; originalOrder: number[] | null }>();

vi.mock('../lib/listenStore', () => ({
  saveQueue: async (account: number, data: { id: string; queue: unknown[]; originalOrder: number[] | null }) => {
    savedQueues.set(account, data);
  },
  loadQueue: async (account: number) => savedQueues.get(account) ?? null,
  dropQueue: async (account: number) => {
    savedQueues.delete(account);
  },
}));

vi.mock('../lib/manualQueue', () => ({
  restoreManualQueue: async () => undefined,
}));

describe('cold-launch playback session restore', () => {
  const store = new Map<string, string>();
  const sessStore = new Map<string, string>();

  beforeEach(() => {
    store.clear();
    sessStore.clear();
    savedQueues.clear();
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => void store.set(k, v),
      removeItem: (k: string) => void store.delete(k),
    });
    vi.stubGlobal('sessionStorage', {
      getItem: (k: string) => sessStore.get(k) ?? null,
      setItem: (k: string, v: string) => void sessStore.set(k, v),
      removeItem: (k: string) => void sessStore.delete(k),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('restores saved playing session strictly paused on cold launch unless explicit update reload was marked', async () => {
    const { rt, setState } = await import('../lib/listenState');
    const { markReloadAutoplay, restoreListening } = await import('../lib/listenPersistence');

    const calls: Array<{ position?: number | (() => number); autoplay?: boolean }> = [];
    const origStart = rt.start;
    rt.start = (_q, _idx, opts) => {
      calls.push({ position: opts?.position, autoplay: opts?.autoplay });
    };

    try {
      const track = { ref: 'dz:101', title: 'Track', artist: 'Artist', duration_s: 200 };
      savedQueues.set(7, { id: 'q-1', queue: [track], originalOrder: null });
      store.set(
        'hm-listen-session:7',
        JSON.stringify({
          version: 3,
          queueId: 'q-1',
          index: 0,
          context: 'liked',
          position: 84,
          autoplay: true,
          shuffle: false,
          repeat: 'off',
        }),
      );

      // 1. Cold launch (empty sessionStorage, e.g. after iPhone reboot) -> MUST restore paused (autoplay: false)
      rt.sessionAccount = null;
      setState({ track: null, phase: 'paused' });
      restoreListening(7);
      await new Promise((r) => setTimeout(r, 10));
      expect(calls).toHaveLength(1);
      expect(calls[0]).toEqual({ position: 84, autoplay: false });

      // 2. Explicit in-app update reload while playing -> preserves autoplay once, then consumes token
      calls.length = 0;
      rt.sessionAccount = null;
      setState({ track, phase: 'playing' });
      markReloadAutoplay();
      setState({ track: null, phase: 'paused' });
      restoreListening(7);
      await new Promise((r) => setTimeout(r, 10));
      expect(calls).toHaveLength(1);
      expect(calls[0]).toEqual({ position: 84, autoplay: true });
      expect(sessStore.has('hm-reload-autoplay')).toBe(false);
    } finally {
      rt.start = origStart;
      rt.sessionAccount = null;
    }
  });
});
