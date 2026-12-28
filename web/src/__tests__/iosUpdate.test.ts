import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
  closeIosUpdate,
  dismissIosUpdate,
  getIosUpdateState,
  openIosUpdate,
  resetIosUpdateForTests,
  resolveIosIpaUrl,
  skipIosUpdate,
} from '../lib/iosUpdate';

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
});
