import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const playEventMock = vi.fn((..._args: unknown[]) => true);

vi.mock('../lib/plays', () => ({
  newEventId: () => 'ev-test-id',
  playEvent: (...args: unknown[]) => playEventMock(...args),
}));

vi.mock('../lib/listenState', () => ({
  FINISH_SHARE: 0.85,
  getListenState: () => ({ track: null, queue: [], index: 0, phase: 'paused', context: 'album', duration: 0, position: 0 }),
  rt: { startedAt: 0, pendingPlayback: null },
}));

vi.mock('../lib/reach', () => ({
  hubFetch: vi.fn(() => Promise.resolve(new Response(null, { status: 200 }))),
}));

vi.mock('../api/client', () => ({
  api: { warmArtists: vi.fn(() => Promise.resolve()) },
}));

describe('listenTelemetry checkpoint()', () => {
  const storage = new Map<string, string>();

  beforeEach(() => {
    storage.clear();
    playEventMock.mockClear();
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => storage.get(k) ?? null,
      setItem: (k: string, v: string) => { storage.set(k, v); },
      removeItem: (k: string) => { storage.delete(k); },
      get length() { return storage.size; },
      key: (i: number) => Array.from(storage.keys())[i] ?? null,
    });
    vi.stubGlobal('sessionStorage', {
      getItem: () => 'tab-1',
      setItem: () => {},
    });
    vi.stubGlobal('document', {
      addEventListener: () => {},
      visibilityState: 'visible',
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('does not emit duplicate progress events while paused with unchanged listenedMs', async () => {
    const { checkpoint, setPlayed, suspendClock } = await import('../lib/listenTelemetry');

    setPlayed({
      ref: 'dz:123',
      context: 'album:1',
      launch: { id: 'l1', origin: 'album' },
      started: true,
      playbackId: 'pb-1',
      listenedMs: 1170,
      lastReportedMs: 0,
      anchor: null,
      account: 1,
    });

    // Pause flush emits one progress event with 1170 ms.
    suspendClock();
    expect(playEventMock).toHaveBeenCalledTimes(1);
    expect(playEventMock.mock.calls[0]?.[0]).toBe('progress');

    // Subsequent 15-second ticks while paused must NOT emit any duplicate progress events.
    checkpoint();
    checkpoint();
    checkpoint();
    expect(playEventMock).toHaveBeenCalledTimes(1);

    // Once playback resumes and listenedMs advances, checkpoint emits again.
    setPlayed({
      ref: 'dz:123',
      context: 'album:1',
      launch: { id: 'l1', origin: 'album' },
      started: true,
      playbackId: 'pb-1',
      listenedMs: 16170,
      lastReportedMs: 1170,
      anchor: null,
      account: 1,
    });
    checkpoint();
    expect(playEventMock).toHaveBeenCalledTimes(2);
    expect(playEventMock.mock.calls[1]?.[2]).toMatchObject({ listened_ms: 16170 });

    setPlayed(null);
  });
});
