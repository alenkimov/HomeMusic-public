import { createElement, Fragment, isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReportOut } from '../../api/types';
import type { LyricsLine, LyricsOut } from '../../lib/lyrics';

const state = vi.hoisted(() => ({
  desktop: false,
  online: true,
  isAdmin: false,
  canEditLyrics: false,
  position: 10,
  phase: 'playing' as 'idle' | 'loading' | 'playing' | 'paused' | 'error',
  lyricsData: null as LyricsOut | null,
  reportsData: [] as ReportOut[],
  createReportMock: vi.fn(async () => ({ ok: true })),
  navigateMock: vi.fn(),
  toastMock: vi.fn(),
  openReportMock: vi.fn(),
  rafCallbacks: [] as FrameRequestCallback[],
  rafSeq: 0,
  setStateCalls: 0,
}));

const harness = vi.hoisted(() => ({
  active: false,
  path: 'root',
  buckets: new Map<string, unknown[]>(),
  cursors: new Map<string, number>(),
  effects: [] as Array<() => void | (() => void)>,
  cleanups: [] as Array<() => void>,
  idSeq: 0,
}));

function resetHarness() {
  harness.active = false;
  harness.path = 'root';
  harness.buckets.clear();
  harness.cursors.clear();
  harness.effects = [];
  for (const fn of harness.cleanups.splice(0)) fn();
  harness.idSeq = 0;
  state.setStateCalls = 0;
}

function nextSlot<T>(init: () => T): { bucket: unknown[]; idx: number } {
  let bucket = harness.buckets.get(harness.path);
  if (!bucket) {
    bucket = [];
    harness.buckets.set(harness.path, bucket);
  }
  const idx = harness.cursors.get(harness.path) ?? 0;
  harness.cursors.set(harness.path, idx + 1);
  if (!(idx in bucket)) bucket[idx] = init();
  return { bucket, idx };
}

function flushHarnessEffects() {
  const queue = harness.effects.splice(0);
  for (const fn of queue) {
    const c = fn();
    if (typeof c === 'function') harness.cleanups.push(c);
  }
}

vi.hoisted(() => {
  const store = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, String(v)); },
    removeItem: (k: string) => { store.delete(k); },
    clear: () => { store.clear(); },
  });
  vi.stubGlobal('navigator', {
    onLine: true,
    userAgent: 'Vitest',
    vibrate: vi.fn(),
  });
  vi.stubGlobal('window', {
    innerWidth: 390,
    innerHeight: 844,
    location: { hash: '#/player', origin: 'https://music.test', pathname: '/' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  });
  vi.stubGlobal('document', {
    hidden: false,
    visibilityState: 'visible',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    querySelector: vi.fn(() => null),
    querySelectorAll: vi.fn(() => []),
  });
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    state.rafCallbacks.push(cb);
    state.rafSeq += 1;
    return state.rafSeq;
  });
  vi.stubGlobal('cancelAnimationFrame', vi.fn());
});

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useState: <T,>(init: T | (() => T)) => {
      if (!harness.active) return actual.useState(init);
      const { bucket, idx } = nextSlot(() => (typeof init === 'function' ? (init as () => T)() : init));
      const set = (next: T | ((prev: T) => T)) => {
        state.setStateCalls += 1;
        const prev = bucket[idx] as T;
        bucket[idx] = typeof next === 'function' ? (next as (p: T) => T)(prev) : next;
      };
      return [bucket[idx] as T, set] as const;
    },
    useRef: <T,>(init: T) => {
      if (!harness.active) return actual.useRef(init);
      const { bucket, idx } = nextSlot(() => ({ current: init }));
      return bucket[idx] as { current: T };
    },
    useId: () => {
      if (!harness.active) return actual.useId();
      const { bucket, idx } = nextSlot(() => `:kc${++harness.idSeq}:`);
      return bucket[idx] as string;
    },
    useMemo: <T,>(fn: () => T, deps: readonly unknown[]) => {
      if (!harness.active) return actual.useMemo(fn, deps);
      const { bucket, idx } = nextSlot<{ val: T; deps: readonly unknown[] }>(() => ({ val: fn(), deps }));
      const entry = bucket[idx] as { val: T; deps: readonly unknown[] };
      const changed = entry.deps.length !== deps.length || deps.some((d, i) => !Object.is(d, entry.deps[i]));
      if (changed) {
        entry.val = fn();
        entry.deps = deps;
      }
      return entry.val;
    },
    useCallback: <T extends (...args: never[]) => unknown>(fn: T) => fn,
    useEffect: (fn: () => void | (() => void), deps?: readonly unknown[]) => {
      if (!harness.active) return actual.useEffect(fn, deps);
      harness.effects.push(fn);
    },
    useLayoutEffect: (fn: () => void | (() => void), deps?: readonly unknown[]) => {
      if (!harness.active) return actual.useLayoutEffect(fn, deps);
      harness.effects.push(fn);
    },
    useSyncExternalStore: <T,>(sub: (cb: () => void) => () => void, snap: () => T, server?: () => T) =>
      harness.active ? snap() : actual.useSyncExternalStore(sub, snap, server),
  };
});

vi.mock('react-dom', async () => {
  const actual = await vi.importActual<typeof import('react-dom')>('react-dom');
  return {
    ...actual,
    createPortal: (node: ReactNode) => node,
  };
});

vi.mock('../../lib/desktop', () => ({
  isDesktop: () => state.desktop,
  useDesktop: () => state.desktop,
}));

vi.mock('../../lib/visibility', () => ({
  useDocumentVisible: () => true,
}));

vi.mock('../../lib/reach', async () => {
  const actual = await vi.importActual<typeof import('../../lib/reach')>('../../lib/reach');
  return {
    ...actual,
    useHubReachable: () => state.online,
    hubFetch: vi.fn(),
  };
});

vi.mock('../../lib/session', async () => {
  const actual = await vi.importActual<typeof import('../../lib/session')>('../../lib/session');
  return {
    ...actual,
    useSession: () => ({
      me: {
        id: 1,
        username: 'listener',
        is_admin: state.isAdmin,
        role: state.isAdmin ? 'admin' : 'user',
        permissions: state.canEditLyrics ? ['edit_lyrics', 'manage_files'] : [],
      },
    }),
  };
});

vi.mock('../../lib/permissions', async () => {
  const actual = await vi.importActual<typeof import('../../lib/permissions')>('../../lib/permissions');
  return {
    ...actual,
    hasPerm: (_me: unknown, perm: string) => (perm === 'edit_lyrics' ? state.canEditLyrics : state.isAdmin),
  };
});

vi.mock('../../lib/listen', async () => {
  const actual = await vi.importActual<typeof import('../../lib/listen')>('../../lib/listen');
  return {
    ...actual,
    getListenState: () => ({ position: state.position, phase: state.phase, track: null }),
    useListen: <T,>(sel: (s: { position: number; phase: string; track: { title: string; artist: string } | null }) => T) =>
      sel({
        position: state.position,
        phase: state.phase,
        track: { title: 'Test Song', artist: 'Test Artist' },
      }),
    seek: vi.fn(),
    listen: vi.fn(),
  };
});

vi.mock('../../lib/seek', () => ({
  useSeekAim: () => null,
}));

vi.mock('../../lib/trackLyrics', async () => {
  const actual = await vi.importActual<typeof import('../../lib/trackLyrics')>('../../lib/trackLyrics');
  return {
    ...actual,
    knownLyrics: () => state.lyricsData,
    knownTranslation: () => undefined,
    loadLyrics: vi.fn(async () => state.lyricsData),
    loadLyricsTranslationWithFallback: vi.fn(async () => ({ translation: null })),
    putLyrics: vi.fn(),
    recordFreshHubTranslation: vi.fn(),
    useRememberedLyrics: () => state.lyricsData,
  };
});

vi.mock('../../lib/tags', () => ({
  useTrackTags: () => ({ noWords: false }),
}));

vi.mock('../../lib/tidyMarks', () => ({
  dropMark: vi.fn(),
  tidyPath: () => '/tidy',
  useTidyMarks: () => [],
}));

vi.mock('../../lib/backDismiss', () => ({
  useBackDismiss: vi.fn(),
}));

vi.mock('../../lib/events', () => ({
  hubEvents: { on: () => () => {} },
}));

vi.mock('../../lib/query', () => ({
  useHubQuery: () => ({
    data: state.reportsData,
    loading: false,
    error: null,
    reload: vi.fn(),
  }),
}));

vi.mock('../../lib/router', () => ({
  navigate: state.navigateMock,
  Link: ({ children, to }: { children: ReactNode; to: string }) => createElement('a', { href: to }, children),
}));

vi.mock('../../lib/reportTrack', () => ({
  openReportTrack: state.openReportMock,
  closeReportTrack: vi.fn(),
  useReportTrack: () => ({
    track_id: 77,
    title: 'Track 77',
    artist: 'Artist',
    defaultReason: 'lyrics_desync' as const,
  }),
}));

vi.mock('../../lib/ui', () => ({
  toast: state.toastMock,
  toastError: vi.fn(),
  confirmDialog: vi.fn(async () => true),
  attempt: async <T,>(fn: () => Promise<T>, success?: string) => {
    const r = await fn();
    if (success) state.toastMock(success, 'success');
    return r;
  },
}));

vi.mock('../../api/client', async () => {
  const actual = await vi.importActual<typeof import('../../api/client')>('../../api/client');
  return {
    ...actual,
    api: {
      ...actual.api,
      createReport: state.createReportMock,
    },
  };
});

import { RefreshIcon } from '../../../../monitor/src/icons';
import { Icon } from '../../components/Icon';
import { Lyrics } from '../../components/Lyrics';
import { LyricsInspectorSheet } from '../../components/LyricsInspectorSheet';
import { BackgroundVocals, KaraokeWords, evaluateWordProgress, wordFeatherPct } from '../../components/LyricsKaraoke';
import { ReportModal } from '../../components/ReportModal';
import { rt } from '../../lib/listenState';
import { TidyReportsTab } from '../TidyReports';

interface FakeSpan {
  className: string;
  style: {
    backgroundImage: string;
    transform: string;
    textShadow: string;
    opacity: string;
  };
}

function makeFakeSpan(): FakeSpan {
  return {
    className: '',
    style: {
      backgroundImage: '',
      transform: '',
      textShadow: '',
      opacity: '',
    },
  };
}

function collectElements(
  node: ReactNode,
  out: ReactElement<Record<string, unknown>>[] = [],
  path = 'root',
  spanRefs?: FakeSpan[],
): ReactElement<Record<string, unknown>>[] {
  if (Array.isArray(node)) {
    node.forEach((item, i) => collectElements(item, out, `${path}[${i}]`, spanRefs));
    return out;
  }
  if (!isValidElement(node)) return out;
  const el = node as ReactElement<Record<string, unknown>>;
  if (el.type === Fragment) {
    collectElements(el.props.children as ReactNode, out, path, spanRefs);
    return out;
  }
  if (typeof el.type === 'function') {
    const fn = el.type as ((p: Record<string, unknown>) => ReactNode) & { name?: string };
    const nextPath = `${path}/${fn.name || 'fn'}`;
    const prevPath = harness.path;
    harness.path = nextPath;
    harness.cursors.set(nextPath, 0);
    const rendered = fn(el.props);
    harness.path = prevPath;
    collectElements(rendered, out, nextPath, spanRefs);
    return out;
  }
  if (el.type === 'span' && spanRefs && typeof el.props.ref === 'function') {
    const fake = makeFakeSpan();
    spanRefs.push(fake);
    (el.props.ref as (node: FakeSpan | null) => void)(fake);
  }
  out.push(el);
  if (el.props.children !== undefined) collectElements(el.props.children as ReactNode, out, path, spanRefs);
  return out;
}

function elementText(el: ReactElement<Record<string, unknown>>): string {
  const walk = (n: ReactNode): string => {
    if (typeof n === 'string' || typeof n === 'number') return String(n);
    if (Array.isArray(n)) return n.map(walk).join('');
    if (isValidElement<{ children?: ReactNode }>(n)) return walk(n.props.children);
    return '';
  };
  return walk(el);
}

describe('classic refresh icon, 60fps karaoke curve renderer, and 1-tap desync UI', () => {
  beforeEach(() => {
    resetHarness();
    state.desktop = false;
    state.online = true;
    state.isAdmin = false;
    state.canEditLyrics = false;
    state.position = 10;
    state.phase = 'playing';
    state.lyricsData = null;
    state.reportsData = [];
    state.rafCallbacks = [];
    state.createReportMock.mockClear();
    state.navigateMock.mockClear();
    state.toastMock.mockClear();
    state.openReportMock.mockClear();
    rt.audio = null;
  });

  afterEach(() => {
    resetHarness();
    rt.audio = null;
  });

  it('uses the centered classic clockwise refresh arrow in web Icon and monitor RefreshIcon', () => {
    const webHtml = renderToStaticMarkup(createElement(Icon, { name: 'refresh' }));
    expect(webHtml).toContain('d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8M21 3v5h-5"');
    expect(webHtml).not.toContain('M20 11a8');

    const monHtml = renderToStaticMarkup(createElement(RefreshIcon, { size: 16 }));
    expect(monHtml).toContain('d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"');
    expect(monHtml).toContain('d="M21 3v5h-5"');
  });

  it('evaluates piecewise-linear sub-word curves and scales feather width inversely with word length', () => {
    expect(evaluateWordProgress(900, 1000, 2000, [[20, 50]])).toBe(0);
    expect(evaluateWordProgress(2000, 1000, 2000, [[20, 50]])).toBe(1);
    expect(evaluateWordProgress(1500, 1000, 2000)).toBeCloseTo(0.5, 5);
    expect(evaluateWordProgress(1500, 1000, 2000, [[0, 0], [100, 100]])).toBeCloseTo(0.5, 5);

    // Unsorted knots [[80, 75], [20, 50]]: t=25% -> 10%, t=50% -> 20%, t=62.5% -> 50%, t=87.5% -> 90%
    const curve: ReadonlyArray<readonly [number, number]> = [[80, 75], [20, 50]];
    expect(evaluateWordProgress(1250, 1000, 2000, curve)).toBeCloseTo(0.1, 5);
    expect(evaluateWordProgress(1500, 1000, 2000, curve)).toBeCloseTo(0.2, 5);
    expect(evaluateWordProgress(1625, 1000, 2000, curve)).toBeCloseTo(0.5, 5);
    expect(evaluateWordProgress(1875, 1000, 2000, curve)).toBeCloseTo(0.9, 5);

    // Feather width scales inversely (~0.95ch): 2 chars -> 32%, 5 chars -> 19%, 14+ chars -> 7%
    expect(wordFeatherPct('Мы')).toBe(32);
    expect(wordFeatherPct('hello')).toBe(19);
    expect(wordFeatherPct('синхронизация!')).toBe(7);

    // SSR render uses curve progress & inverse feather
    const curvedLine: LyricsLine = {
      t: 1000,
      end: 2000,
      text: 'Мы синхронизация!',
      opposite: false,
      bg: null,
      words: [
        { t: 1000, end: 1500, text: 'Мы ', part: false, curve: [[20, 50]] },
        { t: 1500, end: 2000, text: 'синхронизация!', part: false },
      ],
    };
    const ssrHtml = renderToStaticMarkup(createElement(KaraokeWords, { line: curvedLine, ms: 1250 }));
    // At ms=1250 (timePct=50%), 'Мы' has p=0.20, feather=32 -> lead=26.4 -> pct=0.0%, edge=26.4%
    expect(ssrHtml).toContain('0.0%, color-mix(in srgb, var(--color-fg) 35%, transparent) 26.4%');
  });

  it('animates active line spans at 60fps via DOM refs on both mobile and desktop with zero React setState re-renders', () => {
    for (const desktopMode of [false, true]) {
      resetHarness();
      state.desktop = desktopMode;
      state.position = 10;
      state.phase = 'playing';
      const fakeAudio = {
        paused: false,
        ended: false,
        currentTime: 10.2,
        playbackRate: 1,
      };
      rt.audio = fakeAudio as HTMLAudioElement;
      state.lyricsData = {
        track_id: 55,
        variant_id: 1,
        kind: 'word',
        source: 'aligned',
        source_title: 'Aligned',
        text_sources: [],
        lines: [
          {
            t: 10_000,
            end: 12_000,
            text: 'Slow sweep',
            opposite: false,
            bg: null,
            words: [
              { t: 10_000, end: 11_000, text: 'Slow ', part: false, curve: [[20, 50]] },
              { t: 11_000, end: 12_000, text: 'sweep', part: false },
            ],
          },
        ],
        plain: null,
        offset_ms: 0,
        pinned: false,
        text_pinned: false,
        auto_v2: false,
        reading: null,
      };

      const spanRefs: FakeSpan[] = [];
      harness.active = true;
      state.rafCallbacks = [];
      collectElements(createElement(Lyrics, { refId: 'lib:55' }), [], 'root', spanRefs);
      flushHarnessEffects();
      expect(spanRefs.length).toBeGreaterThanOrEqual(2);

      const t0 = performance.now();
      const rendersBeforeRaf = state.setStateCalls;
      // Frame 1 at +16ms (full 60fps on both mobile and desktop; no 33ms mobile throttle)
      fakeAudio.currentTime = 10.5;
      const frame1 = state.rafCallbacks.splice(0);
      expect(frame1.length).toBeGreaterThanOrEqual(2);
      for (const cb of frame1) cb(t0 + 16);

      expect(state.setStateCalls).toBe(rendersBeforeRaf);
      expect(spanRefs[0].style.backgroundImage).toContain('linear-gradient(90deg,');
      if (desktopMode) {
        expect(spanRefs[0].style.transform).toContain('translateY(');
      } else {
        expect(spanRefs[0].style.transform).toBe('');
      }

      // Frame 2 just +16ms later (+32ms total) updates DOM refs again without React re-render
      fakeAudio.currentTime = 10.75;
      const frame2 = state.rafCallbacks.splice(0);
      expect(frame2.length).toBeGreaterThanOrEqual(2);
      for (const cb of frame2) cb(t0 + 32);
      expect(state.setStateCalls).toBe(rendersBeforeRaf);
      expect(spanRefs[0].style.backgroundImage).toContain('linear-gradient(90deg,');
    }
  });

  it('keeps BackgroundVocals live within [bg.t - 150, bg.end + 450] even after main phrase finishes', () => {
    const bg = [
      {
        t: 2000,
        end: 3000,
        text: '(ooh)',
        words: [{ t: 2000, end: 3000, text: '(ooh)', part: false }],
      },
    ];
    const duringTail = renderToStaticMarkup(createElement(BackgroundVocals, { items: bg, ms: 3400, active: false }));
    expect(duringTail).toContain('text-fg/75');

    const afterTail = renderToStaticMarkup(createElement(BackgroundVocals, { items: bg, ms: 3500, active: false }));
    expect(afterTail).toContain('text-fg/35');
    expect(afterTail).not.toContain('text-fg/75');
  });

  it('captures openedAudioMs on line menu open and submits 1-tap line/full desync reports', async () => {
    const fakeAudio = {
      paused: false,
      ended: false,
      currentTime: 42.345,
      playbackRate: 1,
    };
    rt.audio = fakeAudio as HTMLAudioElement;
    state.position = 42.345;
    state.phase = 'playing';
    state.lyricsData = {
      track_id: 99,
      variant_id: 3,
      timing_id: 888,
      kind: 'word',
      source: 'lrclib',
      source_title: 'LRCLIB',
      text_sources: [],
      lines: [
        { t: 40_000, end: 43_000, text: 'Первая строка', words: null, opposite: false, bg: null },
        { t: 44_000, end: 47_000, text: 'Вторая строка', words: null, opposite: false, bg: null },
      ],
      plain: null,
      offset_ms: 500,
      pinned: false,
      text_pinned: false,
      auto_v2: false,
      reading: null,
    };

    harness.active = true;
    let els = collectElements(createElement(Lyrics, { refId: 'lib:99' }));
    flushHarnessEffects();

    const lineBtn = els.find((e) => e.type === 'button' && e.props['data-line'] === 1);
    expect(lineBtn).toBeDefined();

    // Open context menu at 42.345s
    const onContextMenu = lineBtn?.props.onContextMenu as ((ev: { preventDefault: () => void; stopPropagation: () => void; nativeEvent: { pointerType: string }; currentTarget: { getBoundingClientRect: () => DOMRect } }) => void) | undefined;
    onContextMenu?.({
      preventDefault: vi.fn(),
      stopPropagation: vi.fn(),
      nativeEvent: { pointerType: 'mouse' },
      currentTarget: { getBoundingClientRect: () => ({ top: 100, left: 10, width: 200, height: 40 }) as DOMRect },
    });

    // Playback advances 4 seconds before the user taps the menu item
    fakeAudio.currentTime = 46.5;

    els = collectElements(createElement(Lyrics, { refId: 'lib:99' }));
    const lineDesyncBtn = els.find((e) => e.type === 'button' && e.props.role === 'menuitem' && elementText(e).includes('Рассинхрон с этой строки'));
    const fullDesyncBtn = els.find((e) => e.type === 'button' && e.props.role === 'menuitem' && elementText(e).includes('Рассинхрон всего текста'));
    expect(lineDesyncBtn).toBeDefined();
    expect(fullDesyncBtn).toBeDefined();

    (lineDesyncBtn?.props.onClick as (() => void) | undefined)?.();
    await Promise.resolve();
    expect(state.createReportMock).toHaveBeenCalledWith({
      track_id: 99,
      reason: 'lyrics_desync',
      comment: 'Строка #2: Вторая строка',
      context: {
        scope: 'line',
        line_index: 1,
        line_text: 'Вторая строка',
        line_ms: 44_500,
        audio_ms: 42_345,
        source: 'lrclib',
        timing_id: 888,
        offset_ms: 500,
      },
    });
    expect(state.toastMock).toHaveBeenCalledWith('Отметка о рассинхроне со строки отправлена', 'success');

    // Reopen and tap whole-lyrics desync
    state.createReportMock.mockClear();
    state.toastMock.mockClear();
    fakeAudio.currentTime = 47.0;
    onContextMenu?.({
      preventDefault: vi.fn(),
      stopPropagation: vi.fn(),
      nativeEvent: { pointerType: 'mouse' },
      currentTarget: { getBoundingClientRect: () => ({ top: 100, left: 10, width: 200, height: 40 }) as DOMRect },
    });
    els = collectElements(createElement(Lyrics, { refId: 'lib:99' }));
    const fullBtn2 = els.find((e) => e.type === 'button' && e.props.role === 'menuitem' && elementText(e).includes('Рассинхрон всего текста'));
    (fullBtn2?.props.onClick as (() => void) | undefined)?.();
    await Promise.resolve();
    expect(state.createReportMock).toHaveBeenCalledWith({
      track_id: 99,
      reason: 'lyrics_desync',
      comment: null,
      context: {
        scope: 'full',
        audio_ms: 47_000,
        source: 'lrclib',
        timing_id: 888,
        offset_ms: 500,
      },
    });
    expect(state.toastMock).toHaveBeenCalledWith('Отметка о рассинхроне текста отправлена', 'success');
  });

  it('shows 1-tap full desync in LyricsInspectorSheet for both listeners and admins, plus ReportModal and TidyReports admin view', async () => {
    const sampleData: LyricsOut = {
      track_id: 77,
      variant_id: 5,
      timing_id: 321,
      kind: 'word',
      source: 'aligned',
      source_title: 'Aligned',
      text_sources: [],
      lines: [{ t: 5000, end: 8000, text: 'Строка', words: null, opposite: false, bg: null }],
      plain: null,
      offset_ms: 250,
      pinned: false,
      text_pinned: false,
      auto_v2: false,
      reading: null,
    };

    for (const canEdit of [false, true]) {
      resetHarness();
      harness.active = true;
      state.canEditLyrics = canEdit;
      state.isAdmin = canEdit;
      state.position = 12.5;
      state.phase = 'paused';
      state.createReportMock.mockClear();

      const els = collectElements(
        createElement(LyricsInspectorSheet, {
          tab: 'edit',
          onTabChange: vi.fn(),
          onClose: vi.fn(),
          data: sampleData,
          onLyricsChanged: vi.fn(),
          canEditLyrics: canEdit,
          onReportWrongLyrics: vi.fn(),
          look: { reading: false, furigana: false, blur: false },
          reading: null,
          timed: true,
          offsetMs: 250,
          onShiftOffset: vi.fn(),
          prefs: { on: true, lang: 'ru', mode: 'below', skip: [] },
          tr: null,
          trBusy: false,
          trError: null,
          onForceTranslate: vi.fn(),
          onTranslationChanged: vi.fn(),
          initialManualText: 'Строка',
        }),
      );
      const desyncBtn = els.find((e) => e.type === 'button' && elementText(e).includes('Сообщить о рассинхроне текста'));
      expect(desyncBtn).toBeDefined();
      (desyncBtn?.props.onClick as (() => void) | undefined)?.();
      await Promise.resolve();
      expect(state.createReportMock).toHaveBeenCalledWith({
        track_id: 77,
        reason: 'lyrics_desync',
        comment: null,
        context: {
          scope: 'full',
          audio_ms: 12_500,
          source: 'aligned',
          timing_id: 321,
          offset_ms: 250,
        },
      });
    }

    // ReportModal includes lyrics_desync option
    resetHarness();
    const modalHtml = renderToStaticMarkup(createElement(ReportModal));
    expect(modalHtml).toContain('Рассинхрон караоке');
    expect(modalHtml).toContain('слова спешат или отстают от голоса');

    // TidyReports renders lyrics_desync badge, Russian context chip, and «На стенд» -> /lyrics-lab
    state.reportsData = [
      {
        id: 1,
        track_id: 77,
        reason: 'lyrics_desync',
        reason_label: 'lyrics_desync',
        comment: null,
        status: 'open',
        reporter_id: 2,
        reporter_name: 'alice',
        created_at: '2027-01-02T10:00:00Z',
        resolved_by_name: null,
        resolved_at: null,
        resolution_note: null,
        track: null,
        codec: 'flac',
        bitrate_kbps: 950,
        source: 'yandex',
        context: {
          scope: 'line',
          line_index: 11,
          line_text: 'Припев',
          line_ms: 84_000,
          audio_ms: 87_000,
          source: 'lrclib',
          timing_id: 10,
          offset_ms: 0,
        },
      },
      {
        id: 2,
        track_id: 78,
        reason: 'lyrics_desync',
        reason_label: 'Рассинхрон караоке',
        comment: null,
        status: 'open',
        reporter_id: 2,
        reporter_name: 'bob',
        created_at: '2027-01-02T10:05:00Z',
        resolved_by_name: null,
        resolved_at: null,
        resolution_note: null,
        track: null,
        codec: null,
        bitrate_kbps: null,
        source: null,
        context: {
          scope: 'full',
          source: 'aligned',
        },
      },
    ];
    const tidyHtml = renderToStaticMarkup(createElement(TidyReportsTab, { onChange: vi.fn() }));
    expect(tidyHtml).toContain('Рассинхрон караоке');
    expect(tidyHtml).toContain('Строка #12 · метка 1:24 / звук 1:27 · источник lrclib');
    expect(tidyHtml).toContain('Весь текст · источник aligned');
    expect(tidyHtml).toContain('На стенд');

    harness.active = true;
    const tidyEls = collectElements(createElement(TidyReportsTab, { onChange: vi.fn() }));
    const labBtn = tidyEls.find((e) => e.type === 'button' && elementText(e).includes('На стенд'));
    expect(labBtn).toBeDefined();
    (labBtn?.props.onClick as (() => void) | undefined)?.();
    expect(state.navigateMock).toHaveBeenCalledWith('/lyrics-lab');
  });
});
