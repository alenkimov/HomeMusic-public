import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

function makeStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() {
      return map.size;
    },
    clear() {
      map.clear();
    },
    getItem(k: string) {
      return map.get(k) ?? null;
    },
    key(i: number) {
      return [...map.keys()][i] ?? null;
    },
    removeItem(k: string) {
      map.delete(k);
    },
    setItem(k: string, v: string) {
      map.set(k, String(v));
    },
  };
}

describe('nativeWindows desktop player bridge & self-updater', () => {
  beforeEach(() => {
    const local = makeStorage();
    const session = makeStorage();
    vi.stubGlobal('localStorage', local);
    vi.stubGlobal('sessionStorage', session);
    vi.stubGlobal('navigator', {
      userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/134.0.0.0 Safari/537.36',
      onLine: true,
    });
    vi.stubGlobal('document', {
      hidden: false,
      visibilityState: 'visible',
      documentElement: { style: { setProperty: vi.fn() } },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    vi.stubGlobal('window', {
      location: { origin: 'https://music.example.test', hash: '#/home' },
      matchMedia: () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout,
      clearTimeout,
      setInterval,
      clearInterval,
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('detects Windows browser vs native Windows desktop shell and enables isNativeApp without isNativeMobile', async () => {
    const {
      getNativeWindows,
      isNativeWindows,
      isWindowsBrowser,
      openWindowsServerPrompt,
      windowsInstallMode,
      windowsNativeVersionCode,
    } = await import('../lib/nativeWindows');
    const { isNativeApp, isNativeMobile } = await import('../lib/nativeAndroid');

    expect(isNativeWindows()).toBe(false);
    expect(isWindowsBrowser()).toBe(true);
    expect(isNativeApp()).toBe(false);
    expect(isNativeMobile()).toBe(false);

    const send = vi.fn(() => Promise.resolve({ ok: true }));
    const bridge = {
      versionName: '2026.12.71',
      versionCode: 20261271,
      installMode: 'portable' as const,
      serverUrl: 'https://music.example.test',
      send,
    };
    Object.assign(window, { HomeMusicWindows: bridge });

    expect(getNativeWindows()).toBe(bridge);
    expect(isNativeWindows()).toBe(true);
    expect(isWindowsBrowser()).toBe(false);
    expect(windowsNativeVersionCode()).toBe(20261271);
    expect(windowsInstallMode()).toBe('portable');
    expect(isNativeApp()).toBe(true);
    expect(isNativeMobile()).toBe(false);

    openWindowsServerPrompt();
    expect(send).toHaveBeenCalledWith('openServerSetup', undefined);
  });

  it('applies downloaded update immediately when player is idle, and defers until track end when playing', async () => {
    const { rt, setState } = await import('../lib/listenState');
    const {
      getWindowsUpdateState,
      resetWindowsUpdateForTests,
      startWindowsUpdate,
    } = await import('../lib/windowsUpdate');
    const { pickReleases } = await import('../components/ReleaseNotesList');

    resetWindowsUpdateForTests();

    const picked = pickReleases(
      [
        { version: '2026.12.73', date: '2026-12-26', intro: '', sections: [{ title: '', items: ['Автообновление'] }] },
        { version: '2026.12.72', date: '2026-12-26', intro: '', sections: [{ title: '', items: ['Кнопки в панели задач'] }] },
        { version: '2026.12.71', date: '2026-12-26', intro: '', sections: [{ title: '', items: ['Первый релиз'] }] },
      ],
      '2026.12.71',
      '2026.12.73',
    );
    expect(picked.map((r) => r.version)).toEqual(['2026.12.73', '2026.12.72']);

    // Case 1: Idle player -> applies immediately as soon as download is ready
    const sendIdle = vi.fn((cmd: string) => {
      if (cmd === 'startUpdateDownload') {
        return Promise.resolve({
          ok: true,
          status: {
            state: 'ready' as const,
            version: '2026.12.73',
            downloaded_bytes: 1_800_000,
            total_bytes: 1_800_000,
          },
        });
      }
      return Promise.resolve({ ok: true });
    });

    Object.assign(window, {
      HomeMusicWindows: {
        versionName: '2026.12.71',
        versionCode: 20261271,
        installMode: 'setup',
        serverUrl: 'https://music.example.test',
        send: sendIdle,
      },
    });
    setState({ track: null, phase: 'paused' });

    await startWindowsUpdate({
      available: true,
      version_name: '2026.12.73',
      version_code: 20261273,
      size_bytes: 1_800_000,
      sha256: 'a'.repeat(64),
      download_url: '/api/windows/HomeMusic-Setup.exe',
      portable_url: '/api/windows/HomeMusic-Portable.exe',
      portable_size_bytes: 6_800_000,
      portable_sha256: 'b'.repeat(64),
    });

    expect(sendIdle).toHaveBeenCalledWith('startUpdateDownload', {
      url: '/api/windows/HomeMusic-Setup.exe',
      version: '2026.12.73',
      sha256: 'a'.repeat(64),
    });
    expect(sendIdle).toHaveBeenCalledWith('applyDownloadedUpdate');

    // Case 2: Music is playing -> enters waiting_track and arms trackEndBarrier
    resetWindowsUpdateForTests();
    const sendPlaying = vi.fn((cmd: string) => {
      if (cmd === 'startUpdateDownload') {
        return Promise.resolve({
          ok: true,
          status: {
            state: 'ready' as const,
            version: '2026.12.73',
            downloaded_bytes: 6_800_000,
            total_bytes: 6_800_000,
          },
        });
      }
      return Promise.resolve({ ok: true });
    });

    Object.assign(window, {
      HomeMusicWindows: {
        versionName: '2026.12.71',
        versionCode: 20261271,
        installMode: 'portable',
        serverUrl: 'https://music.example.test',
        send: sendPlaying,
      },
    });
    const track1 = { ref: 'ym:1', title: 'Song 1', artist: 'Artist' };
    const track2 = { ref: 'ym:2', title: 'Song 2', artist: 'Artist' };
    setState({
      track: track1,
      queue: [track1, track2],
      index: 0,
      phase: 'playing',
    });

    await startWindowsUpdate({
      available: true,
      version_name: '2026.12.73',
      version_code: 20261273,
      size_bytes: 1_800_000,
      sha256: 'a'.repeat(64),
      download_url: '/api/windows/HomeMusic-Setup.exe',
      portable_url: '/api/windows/HomeMusic-Portable.exe',
      portable_size_bytes: 6_800_000,
      portable_sha256: 'b'.repeat(64),
    });

    expect(sendPlaying).toHaveBeenCalledWith('startUpdateDownload', {
      url: '/api/windows/HomeMusic-Portable.exe',
      version: '2026.12.73',
      sha256: 'b'.repeat(64),
    });
    expect(sendPlaying).not.toHaveBeenCalledWith('applyDownloadedUpdate');
    expect(getWindowsUpdateState().phase).toBe('waiting_track');
    expect(rt.trackEndBarrier).not.toBeNull();

    // Simulate natural track end -> barrier triggers applyDownloadedUpdate!
    const intercepted = rt.trackEndBarrier?.();
    expect(intercepted).toBe(true);
    await Promise.resolve();
    expect(sendPlaying).toHaveBeenCalledWith('applyDownloadedUpdate');

    resetWindowsUpdateForTests();
  });
});
