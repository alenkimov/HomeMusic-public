import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const storage = vi.hoisted(() => {
  const data = new Map<string, string>();
  const stub = {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => { data.set(k, v); },
    removeItem: (k: string) => { data.delete(k); },
    clear: () => { data.clear(); },
  };
  const iconLink = { href: '/icons/icon.svg' };
  vi.stubGlobal('localStorage', stub);
  vi.stubGlobal('document', {
    querySelector: vi.fn((selector: string) => (selector === 'link[rel="icon"]' ? iconLink : null)),
  });
  return { data, stub, iconLink };
});

let hookUnsub: (() => void) | undefined;
let hookNotifications = 0;
let lastServerSnapshot: (() => unknown) | undefined;
let lastEffectCleanup: (() => void) | void;

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useEffect: (fn: () => (() => void) | void) => {
      if (typeof lastEffectCleanup === 'function') lastEffectCleanup();
      lastEffectCleanup = fn();
    },
    useSyncExternalStore: <T,>(
      sub: (cb: () => void) => () => void,
      getSnapshot: () => T,
      getServerSnapshot?: () => T,
    ) => {
      lastServerSnapshot = getServerSnapshot;
      hookUnsub?.();
      hookUnsub = sub(() => {
        hookNotifications++;
      });
      return getSnapshot();
    },
  };
});

import {
  APP_ICONS,
  DEFAULT_APP_ICON,
  buildFaviconSvgDataUri,
  getAppIcon,
  getAppIconSpec,
  resetWindowsIconSyncForTests,
  setAppIcon,
  syncNativeWindowsIcon,
  useAppIcon,
  useFaviconSync,
} from '../lib/appIcon';

const defaultDocument = {
  querySelector: vi.fn((selector: string) => (selector === 'link[rel="icon"]' ? storage.iconLink : null)),
};

describe('appIcon store and favicon', () => {
  beforeEach(() => {
    hookNotifications = 0;
    lastServerSnapshot = undefined;
    lastEffectCleanup = undefined;
    storage.data.clear();
    storage.iconLink.href = '/icons/icon.svg';
    resetWindowsIconSyncForTests();
    vi.stubGlobal('localStorage', storage.stub);
    vi.stubGlobal('document', defaultDocument);
  });

  afterEach(() => {
    hookUnsub?.();
    hookUnsub = undefined;
    resetWindowsIconSyncForTests();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.stubGlobal('localStorage', storage.stub);
    vi.stubGlobal('document', defaultDocument);
  });

  it('defaults to plectrum when unset, invalid, or storage throws', () => {
    expect(DEFAULT_APP_ICON).toBe('plectrum');
    expect(getAppIcon()).toBe('plectrum');

    localStorage.setItem('hm-app-icon', 'unknown-icon');
    expect(getAppIcon()).toBe('plectrum');

    localStorage.setItem('hm-app-icon', '');
    expect(getAppIcon()).toBe('plectrum');

    const debugSpy = vi.spyOn(console, 'debug').mockImplementation(() => {});
    vi.stubGlobal('localStorage', {
      getItem: () => {
        throw new Error('blocked');
      },
      setItem: () => {
        throw new Error('blocked');
      },
    });
    expect(getAppIcon()).toBe('plectrum');
    expect(() => setAppIcon('spirit')).not.toThrow();
    expect(debugSpy).toHaveBeenCalledTimes(2);
  });

  it('persists spirit, notifies subscribers, and falls back to default spec', () => {
    expect(useAppIcon()).toBe('plectrum');
    expect(lastServerSnapshot?.()).toBe('plectrum');
    expect(getAppIconSpec().id).toBe('plectrum');

    const before = hookNotifications;
    setAppIcon('spirit');
    expect(localStorage.getItem('hm-app-icon')).toBe('spirit');
    expect(getAppIcon()).toBe('spirit');
    expect(useAppIcon()).toBe('spirit');
    expect(hookNotifications).toBe(before + 1);

    for (const spec of APP_ICONS) {
      setAppIcon(spec.id);
      expect(getAppIcon()).toBe(spec.id);
      expect(getAppIconSpec(spec.id)).toEqual(spec);
    }
  });

  it('encodes selected mark path and accent hex on #131316 in buildFaviconSvgDataUri', () => {
    const spiritSpec = getAppIconSpec('spirit');
    const spiritUri = buildFaviconSvgDataUri('spirit', '#42d675');
    expect(spiritUri.startsWith('data:image/svg+xml,')).toBe(true);
    const decodedSpirit = decodeURIComponent(spiritUri.slice('data:image/svg+xml,'.length));
    expect(decodedSpirit).toContain('fill="#131316"');
    expect(decodedSpirit).toContain('stroke="#42d675"');
    expect(decodedSpirit).toContain('stroke-opacity="0.24"');
    expect(decodedSpirit).toContain('stroke-width="6"');
    expect(decodedSpirit).toContain('<g transform="translate(38.4,38.4) scale(0.70)">');
    expect(decodedSpirit).toContain(`fill="#42d675"`);
    expect(decodedSpirit).toContain('fill-rule="evenodd"');
    expect(decodedSpirit).toContain(spiritSpec.path);

    const crystalSpec = getAppIconSpec('crystal');
    const crystalUri = buildFaviconSvgDataUri('crystal', '#65aeff');
    const decodedCrystal = decodeURIComponent(crystalUri.slice('data:image/svg+xml,'.length));
    expect(decodedCrystal).toContain('stroke="#65aeff"');
    expect(decodedCrystal).toContain('fill="#65aeff"');
    expect(decodedCrystal).not.toContain('fill-rule="evenodd"');
    expect(decodedCrystal).toContain(crystalSpec.path);
  });

  it('syncs link[rel="icon"] href via useFaviconSync', () => {
    setAppIcon('overlap');
    useFaviconSync('#af91f5');
    expect(storage.iconLink.href).toBe(buildFaviconSvgDataUri('overlap', '#af91f5'));
  });

  it('remains safe in useFaviconSync under jsdom when window.HomeMusicWindows is mocked', async () => {
    const send = vi.fn(async () => ({ ok: true }));
    vi.stubGlobal('window', {
      HomeMusicWindows: {
        versionName: '1.0.0',
        versionCode: 1,
        serverUrl: 'https://music.example',
        send,
      },
    });
    vi.stubGlobal('document', {
      querySelector: vi.fn((selector: string) => (selector === 'link[rel="icon"]' ? storage.iconLink : null)),
      createElement: vi.fn(() => ({
        width: 0,
        height: 0,
        getContext: () => null,
        toDataURL: () => '',
      })),
    });

    class MockImage {
      onload: (() => void) | null = null;
      onerror: ((err: unknown) => void) | null = null;
      set src(_value: string) {
        queueMicrotask(() => {
          this.onload?.();
        });
      }
    }
    vi.stubGlobal('Image', MockImage);

    setAppIcon('spirit');
    expect(() => useFaviconSync('#42d675')).not.toThrow();
    expect(storage.iconLink.href).toBe(buildFaviconSvgDataUri('spirit', '#42d675'));

    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(send).not.toHaveBeenCalled();
  });

  it('rasterizes 32/64/256 PNGs for native Windows bridge, deduplicates keys, and drops stale async loads', async () => {
    const send = vi.fn(async () => ({ ok: true }));
    vi.stubGlobal('window', {
      HomeMusicWindows: {
        versionName: '1.0.0',
        versionCode: 1,
        serverUrl: 'https://music.example',
        send,
      },
    });

    const drawnSizes: number[] = [];
    const canvas = {
      width: 0,
      height: 0,
      getContext: () => ({
        clearRect: vi.fn(),
        drawImage: vi.fn((_img: unknown, _x: number, _y: number, w: number) => {
          drawnSizes.push(w);
        }),
      }),
      toDataURL: () => `data:image/png;base64,PNG_${canvas.width}`,
    };
    vi.stubGlobal('document', {
      querySelector: vi.fn((selector: string) => (selector === 'link[rel="icon"]' ? storage.iconLink : null)),
      createElement: vi.fn(() => canvas),
    });

    const pendingImages: Array<{ onload: (() => void) | null; onerror: ((err: unknown) => void) | null }> = [];
    class DeferredImage {
      onload: (() => void) | null = null;
      onerror: ((err: unknown) => void) | null = null;
      constructor() {
        pendingImages.push(this);
      }
      set src(_value: string) {}
    }
    vi.stubGlobal('Image', DeferredImage);

    const first = syncNativeWindowsIcon('plectrum', '#42D675');
    const second = syncNativeWindowsIcon('crystal', '#65aeff');
    expect(pendingImages).toHaveLength(2);

    pendingImages[1].onload?.();
    await second;
    pendingImages[0].onload?.();
    await first;

    expect(send).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledWith('setAppIcon', {
      key: 'crystal-65aeff',
      png32: 'PNG_32',
      png64: 'PNG_64',
      png256: 'PNG_256',
    });
    expect(drawnSizes).toEqual([32, 64, 256]);

    // Same key with uppercase hex should deduplicate and skip.
    await syncNativeWindowsIcon('crystal', '#65AEFF');
    expect(send).toHaveBeenCalledTimes(1);

    // Image error logs to console.debug and does not invoke bridge.
    const debugSpy = vi.spyOn(console, 'debug').mockImplementation(() => {});
    const errored = syncNativeWindowsIcon('resonance', '#ff5b5b');
    pendingImages[2].onerror?.('decode failed');
    await errored;
    expect(debugSpy).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledTimes(1);
  });
});
