import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { currentDockLyric } from '../components/SeekLine';

function installWindowStub(initialHash = '#/home') {
  const stack: Array<{ state: unknown; hash: string }> = [{ state: { idx: 0 }, hash: initialHash }];
  let cursor = 0;
  const listeners = new Map<string, Set<() => void>>();
  let scrollY = 0;

  const stub = {
    get scrollY() {
      return scrollY;
    },
    scrollTo: vi.fn((_x: number, y: number) => {
      scrollY = y;
    }),
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    location: {
      get hash() {
        return stack[cursor].hash;
      },
      set hash(v: string) {
        stack[cursor].hash = v;
      },
    },
    history: {
      get state() {
        return stack[cursor].state;
      },
      pushState: vi.fn((state: unknown, _title: string, url: string) => {
        stack.splice(cursor + 1);
        stack.push({ state, hash: url });
        cursor = stack.length - 1;
      }),
      replaceState: vi.fn((state: unknown, _title: string, url: string) => {
        stack[cursor] = { state, hash: url };
      }),
      back: vi.fn(() => {
        if (cursor > 0) {
          cursor -= 1;
          listeners.get('hashchange')?.forEach((fn) => fn());
        }
      }),
    },
    addEventListener: vi.fn((type: string, fn: () => void) => {
      let set = listeners.get(type);
      if (!set) {
        set = new Set();
        listeners.set(type, set);
      }
      set.add(fn);
    }),
    removeEventListener: vi.fn((type: string, fn: () => void) => {
      listeners.get(type)?.delete(fn);
    }),
    dispatchEvent: vi.fn((ev: Event) => {
      listeners.get(ev.type)?.forEach((fn) => fn());
      return true;
    }),
    requestAnimationFrame: vi.fn((cb: FrameRequestCallback) => {
      cb(0);
      return 1;
    }),
  };
  vi.stubGlobal('window', stub);
  vi.stubGlobal('requestAnimationFrame', stub.requestAnimationFrame);
  return { stub, setScrollY: (y: number) => { scrollY = y; } };
}

describe('goBack (Spotify-style history stack)', () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('pops real in-app history across player -> file history -> back -> player -> playlist', async () => {
    const { stub, setScrollY } = installWindowStub('#/home');
    const { goBack, navigate } = await import('../lib/router');

    navigate('/playlist/10');
    setScrollY(640);
    navigate('/player', { overlay: true });
    navigate('/file/77');
    expect(stub.location.hash).toBe('#/file/77');

    goBack('/library');
    expect(stub.history.back).toHaveBeenCalledTimes(1);
    expect(stub.location.hash).toBe('#/player');
    expect(stub.scrollTo).toHaveBeenLastCalledWith(0, 640);

    goBack('/home');
    expect(stub.location.hash).toBe('#/playlist/10');
  });

  it('falls back to logical parent via replaceState on direct deep link (idx === 0)', async () => {
    const { stub } = installWindowStub('#/album/42');
    const { goBack } = await import('../lib/router');

    goBack('/artist/9');
    expect(stub.history.back).not.toHaveBeenCalled();
    expect(stub.location.hash).toBe('#/artist/9');
    expect((stub.history.state as { idx: number }).idx).toBe(0);
  });
});

describe('currentDockLyric', () => {
  it('joins multi-syllable karaoke words and clears during intro/breaks', () => {
    const lines = [
      {
        t: 2000,
        end: 4000,
        text: 'Hello beautiful world',
        opposite: false,
        bg: null,
        words: [
          { t: 2000, end: 2400, text: 'Hel', part: true },
          { t: 2400, end: 2700, text: 'lo', part: false },
          { t: 2800, end: 3400, text: 'beautiful', part: false },
          { t: 3500, end: 4000, text: 'world', part: false },
        ],
      },
      {
        t: 15000,
        end: 17000,
        text: 'Line without words',
        opposite: false,
        bg: null,
        words: null,
      },
    ];

    expect(currentDockLyric(lines, 500)).toBeNull();
    expect(currentDockLyric(lines, 2100)).toEqual({ text: 'Hello', word: true });
    expect(currentDockLyric(lines, 2500)).toEqual({ text: 'Hello', word: true });
    expect(currentDockLyric(lines, 2900)).toEqual({ text: 'beautiful', word: true });
    expect(currentDockLyric(lines, 5000)).toBeNull();
    expect(currentDockLyric(lines, 15500)).toEqual({ text: 'Line without words', word: false });
  });
});
