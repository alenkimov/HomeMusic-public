import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { handoffIosIpaDownload } from '../components/IosUpdateSheet';
import {
  closeIosUpdate,
  dismissIosUpdate,
  getIosUpdateState,
  isIosUpdateAvailable,
  openIosUpdate,
  resetIosUpdateForTests,
  resolveIosIpaUrl,
  skipIosUpdate,
} from '../lib/iosUpdate';
import {
  iosNativeVersionCode,
  iosNativeVersionName,
  supportsIosWebAuth,
  versionCodeFromName,
  type HomeMusicIosBridge,
} from '../lib/nativeIos';

function createMemoryStorage() {
  const store = new Map<string, string>();
  return {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => {
      store.set(k, v);
    },
    removeItem: (k: string) => {
      store.delete(k);
    },
    clear: () => {
      store.clear();
    },
  };
}

describe('iosUpdate state & URL resolution', () => {
  const origLocalStorage = globalThis.localStorage;
  const origWindow = globalThis.window;

  beforeEach(() => {
    resetIosUpdateForTests();
    Object.defineProperty(globalThis, 'localStorage', {
      value: createMemoryStorage(),
      configurable: true,
    });
  });

  afterEach(() => {
    resetIosUpdateForTests();
    Object.defineProperty(globalThis, 'localStorage', {
      value: origLocalStorage,
      configurable: true,
    });
    if (origWindow === undefined) {
      Reflect.deleteProperty(globalThis, 'window');
    } else {
      globalThis.window = origWindow;
    }
  });

  it('resolves relative, empty, and absolute IPA URLs against serverUrl or window origin', () => {
    expect(resolveIosIpaUrl('/api/ios/HomeMusic.ipa', 'https://music.example.com')).toBe(
      'https://music.example.com/api/ios/HomeMusic.ipa',
    );
    expect(resolveIosIpaUrl(null, 'https://music.example.com/')).toBe(
      'https://music.example.com/api/ios/HomeMusic.ipa',
    );
    expect(resolveIosIpaUrl(undefined, 'music.example.com')).toBe(
      'https://music.example.com/api/ios/HomeMusic.ipa',
    );
    expect(resolveIosIpaUrl('https://cdn.example.com/HomeMusic.ipa', 'https://music.example.com')).toBe(
      'https://cdn.example.com/HomeMusic.ipa',
    );

    Object.assign(globalThis, { window: { location: { origin: 'https://hub.example.org' } } });
    expect(resolveIosIpaUrl('/api/ios/ipa')).toBe('https://hub.example.org/api/ios/ipa');
  });

  it('tracks manual open, close, dismiss, and persistent skip state', () => {
    expect(getIosUpdateState()).toEqual({
      manualOpen: false,
      dismissedCode: null,
      skippedCode: null,
    });

    openIosUpdate();
    expect(getIosUpdateState()).toEqual({
      manualOpen: true,
      dismissedCode: null,
      skippedCode: null,
    });

    closeIosUpdate();
    expect(getIosUpdateState().manualOpen).toBe(false);

    openIosUpdate();
    dismissIosUpdate(202612105);
    expect(getIosUpdateState()).toEqual({
      manualOpen: false,
      dismissedCode: 202612105,
      skippedCode: null,
    });
    expect(globalThis.localStorage.getItem('hm-ios-update-skipped')).toBeNull();

    openIosUpdate();
    skipIosUpdate(202612105);
    expect(getIosUpdateState()).toEqual({
      manualOpen: false,
      dismissedCode: 202612105,
      skippedCode: 202612105,
    });
    expect(globalThis.localStorage.getItem('hm-ios-update-skipped')).toBe('202612105');
  });

  it('derives versionCode from versionName when signer resets CFBundleVersion to 1', () => {
    expect(versionCodeFromName('2026.12.105')).toBe(20261305);
    expect(versionCodeFromName(' 2026.1.5 ')).toBe(20260105);
    expect(versionCodeFromName('1.0.0')).toBe(0);
    expect(versionCodeFromName(null)).toBe(0);

    const bridge: HomeMusicIosBridge = {
      versionName: '2026.12.105',
      versionCode: 1,
      serverUrl: 'https://music.example.com',
    };
    Object.assign(globalThis, {
      window: {
        HomeMusicIOS: bridge,
        webkit: { messageHandlers: { homemusic: { postMessage: () => {} } } },
      },
    });

    expect(iosNativeVersionName(bridge)).toBe('2026.12.105');
    expect(iosNativeVersionCode(bridge)).toBe(20261305);
    expect(supportsIosWebAuth()).toBe(true);

    expect(
      isIosUpdateAvailable(bridge, {
        available: true,
        version_name: '2026.12.105',
        version_code: 20261305,
      }),
    ).toBe(false);

    expect(
      isIosUpdateAvailable(bridge, {
        available: true,
        version_name: '2026.12.106',
        version_code: 20261306,
      }),
    ).toBe(true);

    expect(
      isIosUpdateAvailable(bridge, {
        available: true,
        version_name: '2027.1.5',
        version_code: 20270105,
      }),
    ).toBe(true);

    expect(
      isIosUpdateAvailable(
        { versionName: '2027.1.5', versionCode: 20270105, serverUrl: 'https://music.example.com' },
        { available: true, version_name: '2026.12.105', version_code: 20261305 },
      ),
    ).toBe(false);

    expect(
      isIosUpdateAvailable(
        { versionName: '1.0.0', versionCode: 1, serverUrl: 'https://music.example.com' },
        { available: true, version_name: null, version_code: 20261305 },
      ),
    ).toBe(true);

    expect(
      isIosUpdateAvailable(bridge, {
        available: false,
        version_name: '2026.12.106',
        version_code: 20261306,
      }),
    ).toBe(false);
    expect(isIosUpdateAvailable(null, { available: true, version_name: '2026.12.106', version_code: 20261306 })).toBe(
      false,
    );
  });

  it('hands off IPA download via native openExternal bridge and delays dismiss by 250ms', () => {
    vi.useFakeTimers();
    try {
      const postMessage = vi.fn();
      const windowOpen = vi.fn();
      const onDone = vi.fn();
      const ipaUrl = resolveIosIpaUrl('/api/ios/HomeMusic.ipa', 'https://music.example.com');

      Object.assign(globalThis, {
        window: {
          open: windowOpen,
          webkit: { messageHandlers: { homemusic: { postMessage } } },
        },
      });

      handoffIosIpaDownload(ipaUrl, onDone);

      expect(postMessage).toHaveBeenCalledTimes(1);
      expect(postMessage).toHaveBeenCalledWith({
        cmd: 'openExternal',
        url: 'https://music.example.com/api/ios/HomeMusic.ipa',
      });
      expect(windowOpen).not.toHaveBeenCalled();
      expect(onDone).not.toHaveBeenCalled();

      vi.advanceTimersByTime(249);
      expect(onDone).not.toHaveBeenCalled();

      vi.advanceTimersByTime(1);
      expect(onDone).toHaveBeenCalledTimes(1);

      // Falls back to window.open when native bridge handler is unavailable.
      const fallbackOpen = vi.fn();
      const onDoneFallback = vi.fn();
      Object.assign(globalThis, {
        window: {
          open: fallbackOpen,
        },
      });

      handoffIosIpaDownload(ipaUrl, onDoneFallback);

      expect(fallbackOpen).toHaveBeenCalledWith(
        'https://music.example.com/api/ios/HomeMusic.ipa',
        '_blank',
        'noopener,noreferrer',
      );
      expect(onDoneFallback).not.toHaveBeenCalled();
      vi.advanceTimersByTime(250);
      expect(onDoneFallback).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });
});
