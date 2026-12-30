import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const slots: unknown[] = [];
let cursor = 0;
const cleanups: Array<() => void> = [];

function nextSlot<T>(init: () => T): { idx: number; val: T } {
  const idx = cursor++;
  if (!(idx in slots)) slots[idx] = init();
  return { idx, val: slots[idx] as T };
}

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useState: <T,>(initial: T | (() => T)) => {
      const { idx, val } = nextSlot(() =>
        typeof initial === 'function' ? (initial as () => T)() : initial,
      );
      const setter = (next: T | ((prev: T) => T)) => {
        const prev = slots[idx] as T;
        slots[idx] = typeof next === 'function' ? (next as (p: T) => T)(prev) : next;
      };
      return [val, setter] as const;
    },
    useRef: <T,>(initial: T) => nextSlot(() => ({ current: initial })).val,
    useLayoutEffect: (fn: () => void | (() => void)) => {
      const cleanup = fn();
      if (typeof cleanup === 'function') cleanups.push(cleanup);
    },
    useEffect: (fn: () => void | (() => void)) => {
      const cleanup = fn();
      if (typeof cleanup === 'function') cleanups.push(cleanup);
    },
  };
});

class FakePageEl extends EventTarget {
  attrs: Record<string, string> = {};
  styles = new Map<string, string>();
  style = {
    setProperty: (k: string, v: string) => {
      this.styles.set(k, v);
    },
    removeProperty: (k: string) => {
      this.styles.delete(k);
    },
  };

  setAttribute(k: string, v: string) {
    this.attrs[k] = v;
  }

  removeAttribute(k: string) {
    delete this.attrs[k];
  }

  contains(node: unknown): boolean {
    return node === this;
  }

  closest(): null {
    return null;
  }
}

function touchEvt(type: string, target: EventTarget, clientX: number, clientY: number) {
  const ev = new Event(type, { bubbles: true, cancelable: true }) as Event & {
    touches: { clientX: number; clientY: number }[];
  };
  Object.defineProperty(ev, 'target', { value: target, configurable: true });
  ev.touches = type === 'touchend' || type === 'touchcancel' ? [] : [{ clientX, clientY }];
  return ev;
}

describe('pull-to-search overscroll gesture (#HM-084)', () => {
  let vibrateMock = vi.fn();

  beforeEach(() => {
    slots.length = 0;
    cursor = 0;
    cleanups.length = 0;
    vibrateMock = vi.fn();

    vi.stubGlobal('Element', FakePageEl);
    vi.stubGlobal('Node', FakePageEl);
    vi.stubGlobal('window', {
      scrollY: 0,
      innerHeight: 844,
      matchMedia: () => ({ matches: false }),
    });
    vi.stubGlobal('navigator', {
      vibrate: vibrateMock,
    });
    const rafQueue: FrameRequestCallback[] = [];
    vi.stubGlobal('requestAnimationFrame', vi.fn((cb: FrameRequestCallback) => {
      rafQueue.push(cb);
      return rafQueue.length;
    }));
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
  });

  afterEach(() => {
    while (cleanups.length) {
      cleanups.pop()?.();
    }
    vi.unstubAllGlobals();
  });

  it('triggers registered search callback synchronously on touchend when pulled past threshold', async () => {
    const { attachPagePull, PULL_SEARCH_THRESHOLD, useRegisterPullSearch } = await import('../lib/topPull');
    const onTrigger = vi.fn();
    cursor = 0;
    useRegisterPullSearch(onTrigger);

    const page = new FakePageEl();
    const states: Array<{ pullSearchVisible: boolean; pullSearchArmed: boolean }> = [];
    const stop = attachPagePull(Object.assign(page) as HTMLElement, (s) => states.push(s));

    // Start at top and pull down past PULL_SEARCH_THRESHOLD (e.g. 160px finger move -> ~96px rubber-band >= 58px)
    page.dispatchEvent(touchEvt('touchstart', page, 100, 100));
    page.dispatchEvent(touchEvt('touchmove', page, 100, 130));
    page.dispatchEvent(touchEvt('touchmove', page, 100, 260));

    const pullPx = Number.parseFloat((page.styles.get('--hm-page-pull') ?? '0').replace('px', ''));
    expect(pullPx).toBeGreaterThanOrEqual(PULL_SEARCH_THRESHOLD);
    expect(states.at(-1)).toEqual({ pullSearchVisible: true, pullSearchArmed: true });
    expect(vibrateMock).toHaveBeenCalledTimes(1);
    expect(onTrigger).not.toHaveBeenCalled();

    // Must fire synchronously inside touchend handler and clear pull styles immediately
    let calledDuringTouchend = false;
    onTrigger.mockImplementationOnce(() => {
      calledDuringTouchend = true;
      expect(page.styles.has('--hm-page-pull')).toBe(false);
    });
    page.dispatchEvent(touchEvt('touchend', page, 100, 260));

    expect(calledDuringTouchend).toBe(true);
    expect(onTrigger).toHaveBeenCalledTimes(1);
    expect(states.at(-1)).toEqual({ pullSearchVisible: false, pullSearchArmed: false });

    stop();
  });

  it('does not trigger search on short pull or when sliding finger back up below threshold before release', async () => {
    const rafQueue: FrameRequestCallback[] = [];
    vi.stubGlobal('requestAnimationFrame', vi.fn((cb: FrameRequestCallback) => {
      rafQueue.push(cb);
      return rafQueue.length;
    }));

    const { attachPagePull, PULL_SEARCH_THRESHOLD, useRegisterPullSearch } = await import('../lib/topPull');
    const onTrigger = vi.fn();
    cursor = 0;
    useRegisterPullSearch(onTrigger);

    const page = new FakePageEl();
    const states: Array<{ pullSearchVisible: boolean; pullSearchArmed: boolean }> = [];
    const stop = attachPagePull(Object.assign(page) as HTMLElement, (s) => states.push(s));

    // 1. Short pull (< threshold): visible but unarmed, bounces back without triggering
    page.dispatchEvent(touchEvt('touchstart', page, 100, 100));
    page.dispatchEvent(touchEvt('touchmove', page, 100, 135));
    const shortPullPx = Number.parseFloat((page.styles.get('--hm-page-pull') ?? '0').replace('px', ''));
    expect(shortPullPx).toBeGreaterThanOrEqual(14);
    expect(shortPullPx).toBeLessThan(PULL_SEARCH_THRESHOLD);
    expect(states.at(-1)).toEqual({ pullSearchVisible: true, pullSearchArmed: false });

    page.dispatchEvent(touchEvt('touchend', page, 100, 135));
    expect(onTrigger).not.toHaveBeenCalled();
    expect(rafQueue.length).toBeGreaterThan(0);

    // Complete bounce animation so next pull can start cleanly
    const finishAt = performance.now() + 300;
    while (rafQueue.length) {
      rafQueue.shift()?.(finishAt);
    }
    expect(page.styles.has('--hm-page-pull')).toBe(false);

    // 2. Pull past threshold, then slide finger back up below threshold before releasing -> disarms & does not trigger
    page.dispatchEvent(touchEvt('touchstart', page, 100, 100));
    page.dispatchEvent(touchEvt('touchmove', page, 100, 260));
    expect(states.at(-1)).toEqual({ pullSearchVisible: true, pullSearchArmed: true });

    page.dispatchEvent(touchEvt('touchmove', page, 100, 130));
    expect(states.at(-1)).toEqual({ pullSearchVisible: true, pullSearchArmed: false });

    page.dispatchEvent(touchEvt('touchend', page, 100, 130));
    expect(onTrigger).not.toHaveBeenCalled();

    stop();
  });
});
