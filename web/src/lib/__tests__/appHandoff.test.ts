import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  confirmAppHandoff,
  detectHandoffPlatform,
  dismissAppHandoff,
  getAppHandoffSnapshot,
  initBootAppHandoff,
  resetAppHandoff,
  resolveAppHandoff,
} from '../appHandoff';

function makeMemoryStorage(): Storage {
  const data = new Map<string, string>();
  return {
    get length() {
      return data.size;
    },
    clear() {
      data.clear();
    },
    getItem(key: string) {
      return data.get(key) ?? null;
    },
    key(index: number) {
      return [...data.keys()][index] ?? null;
    },
    removeItem(key: string) {
      data.delete(key);
    },
    setItem(key: string, value: string) {
      data.set(key, value);
    },
  };
}

function stubBrowserWindow(opts?: {
  ua?: string;
  maxTouchPoints?: number;
  standalone?: boolean;
  hash?: string;
  pathname?: string;
}) {
  const localStorage = makeMemoryStorage();
  const sessionStorage = makeMemoryStorage();
  const assign = vi.fn<(url: string) => void>();
  const target = new EventTarget();
  const win: {
    localStorage: Storage;
    sessionStorage: Storage;
    location: {
      assign: ReturnType<typeof vi.fn<(url: string) => void>>;
      origin: string;
      hash: string;
      pathname: string;
    };
    matchMedia: ReturnType<typeof vi.fn<() => { matches: boolean }>>;
    addEventListener: EventTarget['addEventListener'];
    removeEventListener: EventTarget['removeEventListener'];
    dispatchEvent: EventTarget['dispatchEvent'];
    __hmNativeAction?: (action: string, arg?: string) => void;
  } = {
    localStorage,
    sessionStorage,
    location: {
      assign,
      origin: 'https://music.pleasedonthackme.ru',
      hash: opts?.hash ?? '',
      pathname: opts?.pathname ?? '/',
    },
    matchMedia: vi.fn(() => ({ matches: opts?.standalone ?? false })),
    addEventListener: target.addEventListener.bind(target),
    removeEventListener: target.removeEventListener.bind(target),
    dispatchEvent: target.dispatchEvent.bind(target),
  };
  vi.stubGlobal('window', win);
  vi.stubGlobal('navigator', {
    userAgent: opts?.ua ?? '',
    maxTouchPoints: opts?.maxTouchPoints ?? 0,
    standalone: opts?.standalone ?? false,
  });
  return { localStorage, sessionStorage, assign, win };
}

afterEach(() => {
  resetAppHandoff();
  vi.unstubAllGlobals();
  vi.resetModules();
});

describe('appHandoff', () => {
  it('detects iPhone Safari / Telegram in-app browser on /open and auto-launches once per session', () => {
    const { sessionStorage, assign } = stubBrowserWindow({
      ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_3 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148',
    });

    const loc = {
      pathname: '/open',
      search: '?album=lib%3A15',
      hash: '',
      origin: 'https://music.pleasedonthackme.ru',
    };

    const first = initBootAppHandoff(loc);
    expect(first).toEqual({
      platform: 'ios',
      cleanQuery: 'album=lib%3A15',
      appUrl: 'homemusic://open?album=lib%3A15',
    });
    expect(assign).toHaveBeenCalledTimes(1);
    expect(assign).toHaveBeenCalledWith('homemusic://open?album=lib%3A15');
    expect(sessionStorage.getItem('hm.handoffFired')).toBe('album=lib%3A15');

    // Reload on the rewritten hash URL: banner remains available, auto-launch does not loop.
    const reload = initBootAppHandoff({
      pathname: '/',
      search: '',
      hash: '#/open?album=lib%3A15',
      origin: 'https://music.pleasedonthackme.ru',
    });
    expect(reload).toEqual(first);
    expect(assign).toHaveBeenCalledTimes(1);
  });

  it('detects iPadOS desktop-class UA (Macintosh + maxTouchPoints = 5) as iOS external browser', () => {
    const platform = detectHandoffPlatform({
      ua: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15',
      maxTouchPoints: 5,
      standalone: false,
      isNativeApp: false,
    });
    expect(platform).toBe('ios');
  });

  it('builds Android intent:// URI with browser_fallback_url for /open?pl=42 and guards non-http origin', () => {
    const androidEnv = {
      ua: 'Mozilla/5.0 (Linux; Android 15; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Mobile Safari/537.36',
      maxTouchPoints: 5,
      standalone: false,
      isNativeApp: false,
    };

    expect(
      resolveAppHandoff(
        {
          pathname: '/open/',
          search: '?pl=42',
          hash: '',
          origin: 'https://music.pleasedonthackme.ru',
        },
        androidEnv,
      ),
    ).toEqual({
      platform: 'android',
      cleanQuery: 'pl=42',
      appUrl:
        'intent://open?pl=42#Intent;scheme=homemusic;package=ru.homemusic.app;S.browser_fallback_url=https%3A%2F%2Fmusic.pleasedonthackme.ru%2Fopen%3Fpl%3D42%26web%3D1;end',
    });

    expect(
      resolveAppHandoff(
        {
          pathname: '/',
          search: '',
          hash: '#/open/?pl=42',
          origin: 'null',
        },
        androidEnv,
      ),
    ).toEqual({
      platform: 'android',
      cleanQuery: 'pl=42',
      appUrl: 'intent://open?pl=42#Intent;scheme=homemusic;package=ru.homemusic.app;end',
    });
  });

  it('rejects /open links without recognized non-empty deep-link query params', () => {
    const iosEnv = {
      ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_3 like Mac OS X) AppleWebKit/605.1.15',
      standalone: false,
      isNativeApp: false,
    };

    expect(
      resolveAppHandoff(
        { pathname: '/open', search: '?utm_source=tg', hash: '', origin: 'https://music.pleasedonthackme.ru' },
        iosEnv,
      ),
    ).toBeNull();

    expect(
      resolveAppHandoff(
        { pathname: '/open', search: '?pl=%20%20', hash: '', origin: 'https://music.pleasedonthackme.ru' },
        iosEnv,
      ),
    ).toBeNull();

    expect(
      resolveAppHandoff(
        { pathname: '/open', search: '?dz=123', hash: '', origin: 'https://music.pleasedonthackme.ru' },
        iosEnv,
      ),
    ).not.toBeNull();
  });

  it('skips handoff and auto-launch on Android fallback URL (?web=1) to avoid redirect loops', () => {
    const { assign } = stubBrowserWindow({
      ua: 'Mozilla/5.0 (Linux; Android 15; Pixel 8) AppleWebKit/537.36 Mobile Safari/537.36',
      maxTouchPoints: 5,
    });

    const handoff = initBootAppHandoff({
      pathname: '/open',
      search: '?pl=42&web=1',
      hash: '',
      origin: 'https://music.pleasedonthackme.ru',
    });

    expect(handoff).toBeNull();
    expect(assign).not.toHaveBeenCalled();
  });

  it('returns null for native iOS/Android shells, standalone PWAs, and desktop browsers', () => {
    const loc = {
      pathname: '/open',
      search: '?pl=42',
      hash: '',
      origin: 'https://music.pleasedonthackme.ru',
    };

    expect(
      resolveAppHandoff(loc, {
        ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_3 like Mac OS X) AppleWebKit/605.1.15',
        isNativeApp: true,
      }),
    ).toBeNull();

    expect(
      resolveAppHandoff(loc, {
        ua: 'Mozilla/5.0 (Linux; Android 15; Pixel 8) AppleWebKit/537.36',
        isNativeApp: true,
      }),
    ).toBeNull();

    expect(
      resolveAppHandoff(loc, {
        ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_3 like Mac OS X) AppleWebKit/605.1.15',
        standalone: true,
        isNativeApp: false,
      }),
    ).toBeNull();

    expect(
      resolveAppHandoff(loc, {
        ua: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/134.0.0.0 Safari/537.36',
        maxTouchPoints: 0,
        standalone: false,
        isNativeApp: false,
      }),
    ).toBeNull();

    expect(
      resolveAppHandoff(loc, {
        ua: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15',
        maxTouchPoints: 0,
        standalone: false,
        isNativeApp: false,
      }),
    ).toBeNull();
  });

  it('keeps banner on first resolved /open redirect and clears it on subsequent navigation away', () => {
    const { win } = stubBrowserWindow({
      ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_3 like Mac OS X) AppleWebKit/605.1.15',
      hash: '#/open?pl=42',
    });

    initBootAppHandoff({
      pathname: '/open',
      search: '?pl=42',
      hash: '',
      origin: 'https://music.pleasedonthackme.ru',
    });
    expect(getAppHandoffSnapshot()?.cleanQuery).toBe('pl=42');

    // First redirect from /open -> /playlist/42 keeps the banner visible on the destination screen.
    win.location.hash = '#/playlist/42';
    win.dispatchEvent(new CustomEvent('hm:route'));
    expect(getAppHandoffSnapshot()?.cleanQuery).toBe('pl=42');

    // Navigating later to another tab (/home) clears the banner automatically.
    win.location.hash = '#/home';
    win.dispatchEvent(new CustomEvent('hm:route'));
    expect(getAppHandoffSnapshot()).toBeNull();
  });

  it('persists dismissAppHandoff(true) in sessionStorage (not localStorage) and confirmAppHandoff() clears both', () => {
    const { localStorage, sessionStorage, assign } = stubBrowserWindow({
      ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_3 like Mac OS X) AppleWebKit/605.1.15',
    });

    dismissAppHandoff(true);
    expect(sessionStorage.getItem('hm.preferWebSession')).toBe('1');
    expect(localStorage.getItem('hm.preferWebOpen')).toBeNull();

    const handoff = initBootAppHandoff({
      pathname: '/open',
      search: '?dz=12345',
      hash: '',
      origin: 'https://music.pleasedonthackme.ru',
    });
    expect(handoff).toEqual({
      platform: 'ios',
      cleanQuery: 'dz=12345',
      appUrl: 'homemusic://open?dz=12345',
    });
    expect(assign).not.toHaveBeenCalled();

    localStorage.setItem('hm.preferWebOpen', '1');
    confirmAppHandoff();
    expect(sessionStorage.getItem('hm.preferWebSession')).toBeNull();
    expect(localStorage.getItem('hm.preferWebOpen')).toBeNull();
  });

  it('coalesces dedicated pendingOpenRoute without eviction by 16-item cap and drains media queue on setNativeMediaHandlers', async () => {
    vi.resetModules();
    const { win } = stubBrowserWindow();

    const { initNativeAndroidBridge, setNativeMediaHandlers } = await import('../nativeAndroid');

    expect(typeof win.__hmNativeAction).toBe('function');
    win.__hmNativeAction?.('openRoute', '/open?pl=1');
    for (let i = 0; i < 20; i += 1) {
      win.__hmNativeAction?.('toggleLike');
    }
    win.__hmNativeAction?.('openRoute', '/open?pl=7');
    win.__hmNativeAction?.('play');
    win.__hmNativeAction?.('seekto', '12500');

    const onOpenRoute = vi.fn<(route: string) => void>();
    const onToggleLike = vi.fn<() => void>();
    initNativeAndroidBridge({
      getCurrentLiked: () => false,
      onToggleLike,
      onBack: () => false,
      onOpenRoute,
    });

    expect(onOpenRoute).toHaveBeenCalledTimes(1);
    expect(onOpenRoute).toHaveBeenCalledWith('/open?pl=7');
    expect(onToggleLike).toHaveBeenCalledTimes(16);

    const resume = vi.fn<() => void>();
    const seek = vi.fn<(seconds: number) => void>();
    setNativeMediaHandlers({
      resume,
      pause: vi.fn(),
      next: null,
      prev: vi.fn(),
      seek,
    });

    expect(resume).toHaveBeenCalledTimes(1);
    expect(seek).toHaveBeenCalledWith(12.5);
  });
});
