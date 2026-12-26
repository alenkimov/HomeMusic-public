import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

interface MockIosWindow {
  HomeMusicIOS?: {
    versionName: string;
    versionCode: number;
    serverUrl: string;
    getVersionCode?: () => number;
  };
  webkit?: {
    messageHandlers?: {
      homemusic?: {
        postMessage: (msg: Record<string, unknown>) => void;
      };
    };
  };
  __hmIosAuthEvent?: (kind: string, value?: string) => void;
  setTimeout: typeof globalThis.setTimeout;
  clearTimeout: typeof globalThis.clearTimeout;
}

describe('nativeIos WebAuth safeguards', () => {
  const originalWindow = globalThis.window;
  let posted: Record<string, unknown>[];
  let mockWin: MockIosWindow;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.resetModules();
    posted = [];
    mockWin = {
      HomeMusicIOS: {
        versionName: '2026.12.66',
        versionCode: 20261266,
        serverUrl: 'https://music.example.test',
        getVersionCode: () => mockWin.HomeMusicIOS?.versionCode ?? 0,
      },
      webkit: {
        messageHandlers: {
          homemusic: {
            postMessage: (msg) => {
              posted.push(msg);
            },
          },
        },
      },
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    };
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      writable: true,
      value: mockWin,
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      writable: true,
      value: originalWindow,
    });
  });

  it('rejects immediately on older IPA builds (< 20261267) instead of hanging forever', async () => {
    const { supportsIosWebAuth, startIosWebAuth } = await import('../lib/nativeIos');
    expect(supportsIosWebAuth()).toBe(false);
    const res = await startIosWebAuth('/?ios_auth=1');
    expect(res.kind).toBe('failed');
    expect(res.value).toContain('.ipa');
    expect(posted).toHaveLength(0);
  });

  it('times out cleanly within 2000ms on >= 20261269 if native Swift never sends started ack', async () => {
    mockWin.HomeMusicIOS!.versionCode = 20261269;
    const { supportsIosWebAuth, startIosWebAuth } = await import('../lib/nativeIos');
    expect(supportsIosWebAuth()).toBe(true);

    const pending = startIosWebAuth('/?ios_auth=1');
    expect(posted).toEqual([{ cmd: 'startWebAuth', path: '/?ios_auth=1' }]);

    vi.advanceTimersByTime(2100);
    const res = await pending;
    expect(res.kind).toBe('failed');
  });

  it('stays open after started ack and resolves handoff code or manual cancellation', async () => {
    mockWin.HomeMusicIOS!.versionCode = 20261269;
    const { cancelIosWebAuth, startIosWebAuth } = await import('../lib/nativeIos');

    const pending = startIosWebAuth('/?ios_auth=1');
    mockWin.__hmIosAuthEvent?.('started', '');
    vi.advanceTimersByTime(5000);
    mockWin.__hmIosAuthEvent?.('code', 'handoff-123');
    await expect(pending).resolves.toEqual({ kind: 'code', value: 'handoff-123' });

    const second = startIosWebAuth('/?ios_auth=1');
    mockWin.__hmIosAuthEvent?.('started', '');
    cancelIosWebAuth();
    await expect(second).resolves.toEqual({ kind: 'cancelled', value: '' });
    expect(posted.at(-1)).toEqual({ cmd: 'cancelWebAuth' });
  });
});
