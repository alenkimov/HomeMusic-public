import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  getNativeWindows,
  isNativeWindows,
  isWindowsBrowser,
  openWindowsServerPrompt,
  windowsNativeVersionCode,
  type HomeMusicWindowsBridge,
} from '../lib/nativeWindows';
import { isNativeApp, isNativeMobile } from '../lib/nativeAndroid';

describe('nativeWindows desktop player bridge', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('detects Windows browser vs native Windows desktop shell and enables isNativeApp without isNativeMobile', () => {
    vi.stubGlobal('navigator', {
      userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/134.0.0.0 Safari/537.36',
    });
    vi.stubGlobal('window', {});

    expect(isNativeWindows()).toBe(false);
    expect(isWindowsBrowser()).toBe(true);
    expect(isNativeApp()).toBe(false);
    expect(isNativeMobile()).toBe(false);

    const send = vi.fn(() => Promise.resolve({ ok: true }));
    const bridge: HomeMusicWindowsBridge = {
      versionName: '2026.12.71',
      versionCode: 20261271,
      serverUrl: 'https://music.example.test',
      send,
    };
    vi.stubGlobal('window', { HomeMusicWindows: bridge });

    expect(getNativeWindows()).toBe(bridge);
    expect(isNativeWindows()).toBe(true);
    expect(isWindowsBrowser()).toBe(false);
    expect(windowsNativeVersionCode()).toBe(20261271);
    expect(isNativeApp()).toBe(true);
    expect(isNativeMobile()).toBe(false);

    openWindowsServerPrompt();
    expect(send).toHaveBeenCalledWith('openServerSetup', undefined);
  });
});
