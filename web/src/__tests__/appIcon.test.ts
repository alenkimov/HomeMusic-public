import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { HomeMusicWindowsBridge } from '../lib/nativeWindows';

const storage = vi.hoisted(() => {
  const data = new Map<string, string>();
  const stub = {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => { data.set(k, v); },
    removeItem: (k: string) => { data.delete(k); },
    clear: () => { data.clear(); },
  };
  const iconLink: { href: string; type: string } = { href: '/icons/icon.svg', type: 'image/svg+xml' };
  vi.stubGlobal('localStorage', stub);
  vi.stubGlobal('document', {
    querySelector: vi.fn((selector: string) => (selector === 'link[rel="icon"]' ? iconLink : null)),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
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
  buildDesktopIconSvgDataUri,
  buildFaviconSvgDataUri,
  getAppIcon,
  getAppIconSpec,
  resetWindowsIconSyncForTests,
  setAppIcon,
  syncNativeWindowsIcon,
  useAppIcon,
  useFaviconSync,
} from '../lib/appIcon';
import {
  DEFAULT_APPEARANCE,
  contrastOnAccent,
  normalizeHex,
  resolveAccentHex,
  sanitizeAppearance,
} from '../lib/appearance';

const defaultDocument = {
  querySelector: vi.fn((selector: string) => (selector === 'link[rel="icon"]' ? storage.iconLink : null)),
  addEventListener: vi.fn(),
  removeEventListener: vi.fn(),
};

describe('appIcon store, appearance helpers, and frameless favicon', () => {
  beforeEach(() => {
    hookNotifications = 0;
    lastServerSnapshot = undefined;
    lastEffectCleanup = undefined;
    storage.data.clear();
    storage.iconLink.href = '/icons/icon.svg';
    storage.iconLink.type = 'image/svg+xml';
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

  it('computes contrastOnAccent, normalizeHex, resolveAccentHex, and sanitizeAppearance', () => {
    expect(contrastOnAccent('#42d675')).toBe('#000000');
    expect(contrastOnAccent('#1e1b4b')).toBe('#ffffff');
    expect(normalizeHex('#ABC')).toBe('#aabbcc');
    expect(normalizeHex('  #1E1B4B ')).toBe('#1e1b4b');
    expect(normalizeHex('not-hex')).toBeNull();

    expect(resolveAccentHex('lavender')).toBe('#af91f5');
    expect(resolveAccentHex('#ff3366')).toBe('#ff3366');
    expect(resolveAccentHex('#0af')).toBe('#00aaff');
    expect(resolveAccentHex('broken')).toBe('#42d675');

    expect(
      sanitizeAppearance({
        accent: '#0AF',
        custom_accents: ['#0af', '#00aaff', '#123456', 'bad'],
        icon: 'custom:missing',
        custom_icons: [{ id: 'c1', label: 'My Icon', tint: true, data_url: 'data:image/png;base64,AAA' }],
      }),
    ).toEqual({
      ...DEFAULT_APPEARANCE,
      accent: '#00aaff',
      custom_accents: ['#00aaff', '#123456'],
      icon: 'plectrum',
      custom_icons: [{ id: 'c1', label: 'My Icon', tint: true, data_url: 'data:image/png;base64,AAA' }],
    });

    expect(sanitizeAppearance({ icon: 'resonance' }).icon).toBe('plectrum');
    expect(sanitizeAppearance({ icon: 'overlap' }).icon).toBe('plectrum');
  });

  it('defaults to plectrum when unset, invalid, or storage throws', () => {
    expect(DEFAULT_APP_ICON).toBe('plectrum');
    expect(getAppIcon()).toBe('plectrum');

    localStorage.setItem('hm-app-icon', 'unknown-icon');
    expect(getAppIcon()).toBe('plectrum');

    localStorage.setItem('hm-app-icon', 'resonance');
    expect(getAppIcon()).toBe('plectrum');

    localStorage.setItem('hm-app-icon', 'overlap');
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

    expect(APP_ICONS.map((item) => item.id)).toEqual(['plectrum', 'crystal', 'spirit']);
    for (const spec of APP_ICONS) {
      setAppIcon(spec.id);
      expect(getAppIcon()).toBe(spec.id);
      expect(getAppIconSpec(spec.id)).toEqual(spec);
    }
  });

  it('builds frameless 512x512 desktop icon SVG without #131316 box', () => {
    const plectrumUri = buildFaviconSvgDataUri('plectrum', '#42d675');
    expect(plectrumUri).toBe(buildDesktopIconSvgDataUri('plectrum', '#42d675'));
    expect(plectrumUri.startsWith('data:image/svg+xml,')).toBe(true);
    const decodedPlectrum = decodeURIComponent(plectrumUri.slice('data:image/svg+xml,'.length));
    expect(decodedPlectrum).toContain('width="512" height="512" viewBox="0 0 256 256"');
    expect(decodedPlectrum).not.toContain('#131316');
    expect(decodedPlectrum).not.toContain('<rect');
    expect(decodedPlectrum).toContain('transform="translate(128,128) scale(1.09) translate(-134,-128)"');
    expect(decodedPlectrum).toContain('fill="#42d675"');
    expect(decodedPlectrum).toContain('fill="#121214"');

    const darkPlectrum = decodeURIComponent(
      buildDesktopIconSvgDataUri('plectrum', '#1e1b4b').slice('data:image/svg+xml,'.length),
    );
    expect(darkPlectrum).toContain('fill="#1e1b4b"');
    expect(darkPlectrum).toContain('fill="#f2f2f2"');

    const spiritUri = buildFaviconSvgDataUri('spirit', '#42d675');
    const decodedSpirit = decodeURIComponent(spiritUri.slice('data:image/svg+xml,'.length));
    expect(decodedSpirit).not.toContain('#131316');
    expect(decodedSpirit).toContain('transform="translate(128,128) scale(1.12) translate(-128,-134)"');
    expect(decodedSpirit).toContain('fill="#42d675"');
    expect(decodedSpirit).toContain('fill="#121214"');

    const crystalSpec = getAppIconSpec('crystal');
    const crystalUri = buildFaviconSvgDataUri('crystal', '#65aeff');
    const decodedCrystal = decodeURIComponent(crystalUri.slice('data:image/svg+xml,'.length));
    expect(decodedCrystal).toContain('transform="translate(128,128) scale(1.08) translate(-128,-128)"');
    expect(decodedCrystal).toContain('fill="#65aeff"');
    expect(decodedCrystal).not.toContain('fill-rule="evenodd"');
    expect(decodedCrystal).toContain(crystalSpec.path);
  });

  it('syncs link[rel="icon"] href via useFaviconSync', () => {
    setAppIcon('crystal');
    useFaviconSync('#af91f5');
    expect(storage.iconLink.type).toBe('image/svg+xml');
    expect(storage.iconLink.href).toBe(buildFaviconSvgDataUri('crystal', '#af91f5'));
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

  it('rasterizes 6-frame mipmap pyramid for native Windows bridge, deduplicates keys, and drops stale async loads', async () => {
    const send = vi.fn<HomeMusicWindowsBridge['send']>(async () => ({ ok: true }));
    vi.stubGlobal('window', {
      HomeMusicWindows: {
        versionName: '1.0.0',
        versionCode: 1,
        serverUrl: 'https://music.example',
        send,
      },
    });

    const createdSizes: number[] = [];
    vi.stubGlobal('document', {
      querySelector: vi.fn((selector: string) => (selector === 'link[rel="icon"]' ? storage.iconLink : null)),
      createElement: vi.fn(() => {
        const mockCanvas = {
          width: 0,
          height: 0,
          getContext: () => ({
            imageSmoothingEnabled: false,
            imageSmoothingQuality: 'low',
            globalCompositeOperation: 'source-over',
            fillStyle: '',
            clearRect: vi.fn(),
            drawImage: vi.fn((_img: unknown, _x: number, _y: number, w: number) => {
              createdSizes.push(w);
            }),
            fillRect: vi.fn(),
            save: vi.fn(),
            restore: vi.fn(),
            beginPath: vi.fn(),
            moveTo: vi.fn(),
            lineTo: vi.fn(),
            quadraticCurveTo: vi.fn(),
            closePath: vi.fn(),
            clip: vi.fn(),
          }),
          toDataURL: () => `data:image/png;base64,PNG_${mockCanvas.width}`,
        };
        return mockCanvas;
      }),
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
      png16: 'PNG_16',
      png24: 'PNG_24',
      png32: 'PNG_32',
      png48: 'PNG_48',
      png64: 'PNG_64',
      png256: 'PNG_256',
    });
    expect(createdSizes).toEqual([512, 256, 128, 64, 32, 16, 48, 24]);

    // Same key with uppercase hex should deduplicate and skip.
    await syncNativeWindowsIcon('crystal', '#65AEFF');
    expect(send).toHaveBeenCalledTimes(1);

    // Custom icon sends 6-frame mipmap with unique hashed key.
    const customSync = syncNativeWindowsIcon('custom:c1', '#65aeff', {
      id: 'c1',
      label: 'Custom',
      tint: true,
      data_url: 'data:image/png;base64,CUSTOM',
    });
    pendingImages[2].onload?.();
    await customSync;
    expect(send).toHaveBeenCalledTimes(2);
    const [cmd, payload] = send.mock.calls[1] ?? [];
    expect(cmd).toBe('setAppIcon');
    expect(typeof payload?.key === 'string' && payload.key.startsWith('custom-c1-t-65aeff-')).toBe(true);
    expect(payload?.png16).toBe('PNG_16');
    expect(payload?.png256).toBe('PNG_256');

    // Image error logs to console.debug and does not invoke bridge.
    const debugSpy = vi.spyOn(console, 'debug').mockImplementation(() => {});
    const errored = syncNativeWindowsIcon('spirit', '#ff5b5b');
    pendingImages[3].onerror?.('decode failed');
    await errored;
    expect(debugSpy).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledTimes(2);
  });
});
