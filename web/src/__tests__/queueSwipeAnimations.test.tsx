import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const storage = vi.hoisted(() => {
  const data = new Map<string, string>();
  const stub = {
    get length() {
      return data.size;
    },
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => {
      data.set(k, String(v));
    },
    removeItem: (k: string) => {
      data.delete(k);
    },
    clear: () => {
      data.clear();
    },
    key: (i: number) => [...data.keys()][i] ?? null,
  };
  vi.stubGlobal('localStorage', stub);
  vi.stubGlobal('sessionStorage', stub);
  return { data, stub };
});

const reducedMotion = vi.hoisted(() => ({ value: false }));
const toastCalls = vi.hoisted(() => [] as Array<{ text: string; kind: string | undefined }>);

vi.hoisted(() => {
  vi.stubGlobal('document', {
    hidden: false,
    visibilityState: 'visible',
    activeElement: null,
    body: { dataset: {} },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    createElement: vi.fn(() => ({
      preload: '',
      crossOrigin: '',
      volume: 1,
      src: '',
      canPlayType: vi.fn(() => 'probably'),
      load: vi.fn(),
      pause: vi.fn(),
      removeAttribute: vi.fn(),
      setAttribute: vi.fn(),
      getAttribute: vi.fn(() => null),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
    querySelector: vi.fn(() => null),
    querySelectorAll: vi.fn(() => []),
    documentElement: {
      dataset: {},
      style: {
        setProperty: vi.fn(),
        removeProperty: vi.fn(),
        getPropertyValue: vi.fn(() => ''),
      },
    },
  });
  vi.stubGlobal('window', {
    location: { hash: '#/liked', origin: 'https://music.example.test', pathname: '/' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    matchMedia: vi.fn((query: string) => ({
      matches: query === '(prefers-reduced-motion: reduce)' ? reducedMotion.value : false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    requestAnimationFrame: (cb: FrameRequestCallback) => {
      cb(0);
      return 1;
    },
    setTimeout,
    clearTimeout,
    setInterval: vi.fn(),
    clearInterval: vi.fn(),
  });
});

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useEffect: () => {},
    useLayoutEffect: () => {},
    useSyncExternalStore: <T,>(_sub: (cb: () => void) => () => void, getSnapshot: () => T) => getSnapshot(),
  };
});

vi.mock('../lib/reach', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/reach')>();
  return {
    ...actual,
    hubFetch: vi.fn(),
    hubReachable: () => false,
    noteAnswer: vi.fn(),
    suspect: vi.fn(),
  };
});

vi.mock('../lib/ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/ui')>();
  return {
    ...actual,
    toast: vi.fn((text: string, kind?: string) => {
      toastCalls.push({ text, kind });
      return toastCalls.length;
    }),
  };
});

vi.mock('../lib/listenStore', () => ({
  loadManualQueue: vi.fn(async () => undefined),
  saveManualQueue: vi.fn(async () => {}),
  loadPlaying: vi.fn(async () => null),
  savePlaying: vi.fn(async () => {}),
}));

import { QueueSwipeStyleSection } from '../components/AppearanceQueueSwipeCard';
import { MiniPlayer } from '../components/MiniPlayer';
import {
  clearLastAppearanceCache,
  getAppearanceUiSnapshot,
  setQueueSwipeStyle,
} from '../lib/appearance';
import { getListenState, setState as setListenState } from '../lib/listenState';
import type { ListenTrack } from '../lib/listenTrack';
import '../lib/listenManualQueue';
import { addOneToQueue, pendingManualQueue, restoreManualQueue } from '../lib/manualQueue';
import { setListeningAccount } from '../lib/plays';
import {
  getQueueSwipeFeedback,
  performTrackSwipeQueue,
  resetQueueSwipeFeedbackForTests,
  undoLastSwipeQueue,
} from '../lib/queueSwipeFeedback';

const sampleTrack: ListenTrack = {
  ref: 'ym:101',
  title: 'Ночной экспресс',
  artist: 'Спутник-7',
  cover_small_url: 'https://img.example.test/101.jpg',
};

const secondTrack: ListenTrack = {
  ref: 'ym:202',
  title: 'Огни проспекта',
  artist: 'Северный ветер',
  cover_small_url: 'https://img.example.test/202.jpg',
};

let nextAccountId = 100;

function clearOutboxStorage() {
  for (const k of storage.data.keys()) {
    if (k.startsWith('hm-outbox:')) storage.data.delete(k);
  }
}

describe('queue swipe animations & MiniPlayer feedback', () => {
  beforeEach(async () => {
    storage.data.clear();
    toastCalls.length = 0;
    reducedMotion.value = false;
    clearLastAppearanceCache();
    resetQueueSwipeFeedbackForTests();
    setListenState({
      track: null,
      pending: null,
      manualQueue: [],
      queue: [],
      index: 0,
      phase: 'paused',
      info: null,
      error: null,
    });
    const uid = ++nextAccountId;
    setListeningAccount(uid);
    await restoreManualQueue(uid);
  });

  afterEach(() => {
    resetQueueSwipeFeedbackForTests();
    clearOutboxStorage();
    vi.restoreAllMocks();
  });

  it('renders QueueSwipeStyleSection with 3 options, excludes the removed mode, and updates queue_swipe_style on selection', () => {
    const initialHtml = renderToStaticMarkup(createElement(QueueSwipeStyleSection));
    expect(initialHtml).toContain('role="radiogroup"');
    expect(initialHtml).toContain('Полёт в ⏭');
    expect(initialHtml).toContain('Стопка у ⏭');
    expect(initialHtml).toContain('Отклик с отменой');
    expect(initialHtml).not.toContain('Луч в полосу плеера');
    expect(initialHtml).toMatch(/aria-checked="true"[^>]*>[\s\S]*Полёт в ⏭/);

    setQueueSwipeStyle('stack');
    expect(getAppearanceUiSnapshot().queue_swipe_style).toBe('stack');
    const stackHtml = renderToStaticMarkup(createElement(QueueSwipeStyleSection));
    expect(stackHtml).toMatch(/aria-checked="true"[^>]*>[\s\S]*Стопка у ⏭/);

    setQueueSwipeStyle('undo');
    expect(getAppearanceUiSnapshot().queue_swipe_style).toBe('undo');
    const undoHtml = renderToStaticMarkup(createElement(QueueSwipeStyleSection));
    expect(undoHtml).toMatch(/aria-checked="true"[^>]*>[\s\S]*Отклик с отменой/);
  });

  it('adds the track via performTrackSwipeQueue without top success toasts, while showing info toast on needsFile', async () => {
    await performTrackSwipeQueue({
      needsFile: true,
      track: sampleTrack,
      title: sampleTrack.title,
      front: false,
      ctx: { rowEl: null, coverEl: null, dir: 'right', dx: 0 },
    });
    expect(toastCalls).toEqual([{ text: 'У трека нет файла: выберите его в меню', kind: 'info' }]);
    expect(pendingManualQueue()).toHaveLength(0);

    toastCalls.length = 0;
    reducedMotion.value = true;
    await performTrackSwipeQueue({
      needsFile: false,
      track: sampleTrack,
      title: sampleTrack.title,
      front: true,
      ctx: { rowEl: null, coverEl: null, dir: 'left', dx: 0 },
    });
    expect(toastCalls).toEqual([]);
    expect(pendingManualQueue()).toHaveLength(1);
    expect(getQueueSwipeFeedback().flights).toHaveLength(0);
    expect(getQueueSwipeFeedback().landing).toMatchObject({
      front: true,
      title: 'Ночной экспресс',
      queueTotal: 1,
    });
  });

  it('populates undoBanner in undo mode and removes only that exact swiped entryKey on undoLastSwipeQueue()', async () => {
    const existingKey = await addOneToQueue(sampleTrack);
    expect(existingKey).toBeTruthy();

    setQueueSwipeStyle('undo');
    await performTrackSwipeQueue({
      needsFile: false,
      track: sampleTrack,
      title: sampleTrack.title,
      front: true,
      ctx: { rowEl: null, coverEl: null, dir: 'left', dx: 0 },
    });

    const feedback = getQueueSwipeFeedback();
    expect(feedback.undoBanner).not.toBeNull();
    expect(feedback.undoBanner?.entryKey).not.toBe(existingKey);
    expect(pendingManualQueue().map((e) => e.key)).toEqual([feedback.undoBanner!.entryKey, existingKey!]);

    undoLastSwipeQueue();

    expect(getQueueSwipeFeedback().undoBanner).toBeNull();
    expect(pendingManualQueue().map((e) => e.key)).toEqual([existingKey!]);
    expect(getListenState().manualQueue.map((e) => e.key)).toEqual([existingKey!]);
  });

  it('renders MiniPlayer stack peek covers in stack mode and inline Отменить button in undo mode', async () => {
    await addOneToQueue(sampleTrack);
    await addOneToQueue(secondTrack);
    setListenState({
      track: {
        ref: 'ym:999',
        title: 'Текущий трек',
        artist: 'Исполнитель',
        cover_small_url: 'https://img.example.test/999.jpg',
      },
      phase: 'playing',
    });

    setQueueSwipeStyle('stack');
    const stackHtml = renderToStaticMarkup(createElement(MiniPlayer));
    expect(stackHtml).toContain('data-mini-player-box');
    expect(stackHtml).toContain('data-mini-next-btn');
    expect(stackHtml).toContain('202.jpg');
    expect(stackHtml).toContain('101.jpg');
    expect(stackHtml).toContain('>2<');

    setQueueSwipeStyle('undo');
    await performTrackSwipeQueue({
      needsFile: false,
      track: secondTrack,
      title: secondTrack.title,
      front: true,
      ctx: { rowEl: null, coverEl: null, dir: 'left', dx: 0 },
    });
    const undoHtml = renderToStaticMarkup(createElement(MiniPlayer));
    expect(undoHtml).toContain('«Огни проспекта»');
    expect(undoHtml).toContain('Следующим');
    expect(undoHtml).toContain('>Отменить<');
  });
});
