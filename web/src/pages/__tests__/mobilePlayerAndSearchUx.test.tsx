import { createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ListenOut, SearchRecent } from '../../api/types';
import type { ListenPhase } from '../../lib/listenState';
import type { ListenTrack } from '../../lib/listenTrack';
import type { Tag } from '../../lib/tags';

vi.hoisted(() => {
  const store = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, String(v)); },
    removeItem: (k: string) => { store.delete(k); },
    clear: () => { store.clear(); },
  });
  vi.stubGlobal('navigator', {
    standalone: false,
    onLine: true,
    userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X)',
    maxTouchPoints: 5,
    vibrate: vi.fn(),
  });
  vi.stubGlobal('document', {
    hidden: false,
    visibilityState: 'visible',
    fullscreenElement: null,
    body: { dataset: {} },
    documentElement: { dataset: {}, style: { setProperty: vi.fn() } },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    createElement: vi.fn(() => ({
      canPlayType: vi.fn(() => 'probably'),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      load: vi.fn(),
      pause: vi.fn(),
      removeAttribute: vi.fn(),
      setAttribute: vi.fn(),
      getAttribute: vi.fn(() => null),
    })),
    querySelector: vi.fn(() => null),
    querySelectorAll: vi.fn(() => []),
  });
  vi.stubGlobal('window', {
    innerWidth: 390,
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
});

const state = vi.hoisted(() => ({
  desktop: false,
  online: true,
  recentItems: [] as SearchRecent[],
  historyItems: [] as Array<{
    uid: string;
    day: string;
    ts: string;
    title: string;
    artist: string;
    ref: string | null;
    ms: number;
    duration_ms: number | null;
    finished: boolean;
    from: string | null;
    from_to: string | null;
    track: null;
  }>,
  listenTrack: null as ListenTrack | null,
  listenInfo: null as ListenOut | null,
  listenPhase: 'paused' as ListenPhase,
  trackPhases: new Map<string, ListenPhase>(),
  listenCalls: [] as Array<{ track: ListenTrack }>,
  navigateCalls: [] as string[],
  pickCalls: [] as string[],
  assignTagCalls: [] as Array<{ tracks: readonly string[]; add: readonly number[]; remove: readonly number[] }>,
  tagsLoaded: true,
  ownTags: [
    { id: 10, group: 'own', code: null, name: 'Ночь', emoji: '🌙', count: 3 },
    { id: 11, group: 'own', code: null, name: 'Бег', emoji: '🏃', count: 2 },
  ] as Tag[],
  genreTags: [
    { id: 20, group: 'genre', code: 'synthpop', name: 'Синтипоп', emoji: null, count: 5 },
  ] as Tag[],
  tagMap: { '42': [10, 20] } as Record<string, number[]>,
  focusLyricsLines: [
    { t: 1000, end: 3500, text: 'Midnight city lights', opposite: false, bg: null, words: null },
  ],
}));

const harness = vi.hoisted(() => ({
  active: false,
  path: 'root',
  buckets: new Map<string, unknown[]>(),
  cursors: new Map<string, number>(),
  idSeq: 0,
}));

function resetHarness() {
  harness.active = false;
  harness.path = 'root';
  harness.buckets.clear();
  harness.cursors.clear();
  harness.idSeq = 0;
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

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useState: <T,>(init: T | (() => T)) => {
      if (!harness.active) return actual.useState(init);
      const { bucket, idx } = nextSlot(() => (typeof init === 'function' ? (init as () => T)() : init));
      const set = (next: T | ((prev: T) => T)) => {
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
      const { bucket, idx } = nextSlot(() => `:m${++harness.idSeq}:`);
      return bucket[idx] as string;
    },
    useEffect: () => {},
    useLayoutEffect: () => {},
    useMemo: <T,>(fn: () => T) => fn(),
    useCallback: <T extends (...args: never[]) => unknown>(fn: T) => fn,
    useSyncExternalStore: <T,>(_sub: (cb: () => void) => () => void, snap: () => T) => snap(),
  };
});

vi.mock('react-dom', async () => {
  const actual = await vi.importActual<typeof import('react-dom')>('react-dom');
  return {
    ...actual,
    createPortal: (node: ReactNode) => node,
  };
});

vi.mock('../../api/client', () => ({
  api: {
    searchHistory: vi.fn(async () => ({ items: state.recentItems })),
    clearSearchHistory: vi.fn(async () => {}),
    forgetSearch: vi.fn(async () => {}),
    playsHistory: vi.fn(async () => ({ total: state.historyItems.length, items: state.historyItems, days: {}, next_offset: null })),
    forgetListen: vi.fn(async () => {}),
    tagCreate: vi.fn(async (name: string) => ({ id: 99, group: 'own', code: null, name, emoji: null, count: 1 })),
    tags: vi.fn(async () => ({ groups: [], map: {} })),
  },
  errorMessage: (err: unknown) => (err instanceof Error ? err.message : String(err)),
}));

vi.mock('../../lib/desktop', () => ({
  isDesktop: () => state.desktop,
  useDesktop: () => state.desktop,
  useWideTable: () => state.desktop,
}));

vi.mock('../../lib/reach', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/reach')>();
  return {
    ...actual,
    hubReachable: () => state.online,
    useHubReachable: () => state.online,
    useHubReachEpoch: () => 0,
    onHubBack: () => () => {},
  };
});

vi.mock('../../lib/query', () => ({
  useHubQuery: ({ queryKey }: { queryKey: readonly unknown[] }) => {
    if (queryKey[0] === 'search' && queryKey[1] === 'history') {
      return {
        data: { items: state.recentItems },
        error: undefined,
        loading: false,
        reload: vi.fn(),
        setData: vi.fn(),
      };
    }
    return { data: undefined, error: undefined, loading: false, reload: vi.fn(), setData: vi.fn() };
  },
}));

vi.mock('../../lib/router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/router')>();
  return {
    ...actual,
    Link: ({ children, to }: { children: ReactNode; to: string }) => createElement('a', { href: to }, children),
    matchPath: (pattern: string, path: string) => {
      if (pattern === '/album/:ref' && path.startsWith('/album/')) {
        return { ref: path.slice('/album/'.length) };
      }
      return null;
    },
    navigate: (to: string) => {
      state.navigateCalls.push(to);
    },
    goBack: vi.fn(),
    closePlayer: vi.fn(),
    backgroundRoute: () => null,
  };
});

vi.mock('../../lib/listen', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/listen')>();
  return {
    ...actual,
    listen: (track: ListenTrack) => {
      state.listenCalls.push({ track });
    },
    useListen: <T,>(sel: (s: {
      track: ListenTrack | null;
      phase: ListenPhase;
      info: ListenOut | null;
      pending: null;
      local: boolean;
      error: null;
      shuffle: boolean;
      smart: boolean;
      repeat: 'off';
      queue: ListenTrack[];
      manualQueue: [];
      index: number;
      context: string;
      listId: string | null;
      page: string;
      downloads: Map<string, 'queued' | 'done'>;
      position: number;
      duration: number;
    }) => T) =>
      sel({
        track: state.listenTrack,
        phase: state.listenPhase,
        info: state.listenInfo,
        pending: null,
        local: false,
        error: null,
        shuffle: false,
        smart: false,
        repeat: 'off',
        queue: state.listenTrack ? [state.listenTrack] : [],
        manualQueue: [],
        index: 0,
        context: 'search',
        listId: null,
        page: '/search',
        downloads: new Map(),
        position: 1.5,
        duration: 180,
      }),
    useTrackListenPhase: (ref: string) => state.trackPhases.get(ref) ?? null,
    cycleRepeat: vi.fn(),
    cycleShuffle: vi.fn(),
    downloadRef: vi.fn(async () => {}),
    hasNext: () => false,
    hasPrev: () => false,
    next: vi.fn(),
    prev: vi.fn(),
    toggle: vi.fn(),
  };
});

vi.mock('../../lib/tags', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/tags')>();
  return {
    ...actual,
    useTags: () => {
      const groups = [
        { id: 'own', title: 'Свои теги', tags: state.ownTags },
        { id: 'genre', title: 'Жанр', tags: state.genreTags },
      ];
      const byId = new Map<number, Tag>([...state.ownTags, ...state.genreTags].map((t) => [t.id, t]));
      return { groups, map: state.tagMap, loaded: state.tagsLoaded, byId };
    },
    assignTrackTags: async (tracks: readonly string[], add: readonly number[], remove: readonly number[]) => {
      state.assignTagCalls.push({ tracks, add, remove });
      return { ok: true, waits: false };
    },
    openTagsSheet: vi.fn(),
    setTagsData: vi.fn(),
    tagKey: (t: { key?: string | null; library_track_id?: number | null }) =>
      t.key ?? (t.library_track_id != null ? String(t.library_track_id) : null),
    tagLabel: (t: Pick<Tag, 'name' | 'emoji'>) => (t.emoji ? `${t.emoji} ${t.name}` : t.name),
  };
});

vi.mock('../../lib/trackLyrics', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/trackLyrics')>();
  return {
    ...actual,
    useTrackLyrics: (refId: string | null) =>
      refId ? { kind: 'line', lines: state.focusLyricsLines, offset_ms: 0, text: null } : null,
    useTrackTranslation: () => ({ translation: null, prefs: { mode: 'off' } }),
  };
});

vi.mock('../../lib/karaokeClock', () => ({
  useKaraokeClock: () => 1500,
}));

vi.mock('../../components/Lyrics', () => ({
  Lyrics: ({ refId, showControls }: { refId: string; showControls?: boolean }) =>
    createElement('div', { 'data-mock-lyrics': refId, 'data-show-controls': String(Boolean(showControls)) }, 'LyricsView'),
}));

vi.mock('../../components/PlayerLight', () => ({
  PlayerLight: () => null,
}));

vi.mock('../../components/PlayerDetails', () => ({
  PlayerDetails: () => createElement('div', { 'data-mock-player-details': '1' }, 'PlayerDetails'),
}));

vi.mock('../../components/QueueList', () => ({
  QueueList: () => createElement('div', { 'data-mock-queue-list': '1' }, 'QueueList'),
}));

vi.mock('../../components/PlaybackDevices', () => ({
  PlaybackDevicesButton: () => null,
}));

vi.mock('../../components/PlaylistsButton', () => ({
  SaveButton: () => null,
}));

vi.mock('../../components/TrackMenu', () => ({
  TrackMenuButton: () => null,
  menuTrackOf: () => ({ title: 'T', artist: 'A', ref: 'dz:1', key: '42', has_file: true }),
}));

vi.mock('../../components/NowPlaying', () => ({
  PlayingTitle: ({ track }: { track: ListenTrack }) => createElement('span', null, track.title),
  PlayingArtists: ({ track }: { track: ListenTrack }) => createElement('span', null, track.artist),
  PlayingMarks: () => null,
}));

vi.mock('../../components/LikeButton', () => ({
  LikeButton: () => null,
}));

vi.mock('../../components/TrackTitle', () => ({
  TrackTitle: ({ title }: { title: ReactNode }) => createElement('span', null, title),
}));

vi.mock('../../lib/equalizer', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/equalizer')>();
  return {
    ...actual,
    activeEqLabel: () => '',
    openEqualizer: vi.fn(),
    useEqualizer: () => ({ enabled: false }),
  };
});

vi.mock('../../lib/playlistQueries', () => ({
  usePlaylistIndex: () => ({ data: undefined }),
}));

vi.mock('../../lib/trackMenu', () => ({
  trackMenuProps: () => ({}),
}));

vi.mock('../../lib/quickPlay', () => ({
  playCatalogAlbum: vi.fn(async () => {}),
}));

vi.mock('../../lib/ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/ui')>();
  return {
    ...actual,
    toast: vi.fn(),
    toastError: vi.fn(),
    attempt: async <T,>(fn: () => Promise<T>) => fn(),
  };
});

import { RecentSearches } from '../../components/RecentSearches';
import { isIosUpdateAvailable } from '../../lib/iosUpdate';
import { isIosStandalonePwa } from '../../lib/nativeIos';
import { isNewerVersion } from '../../lib/versionTuple';
import { PlayerPage } from '../Player';

function collectElements(
  node: ReactNode,
  out: ReactElement<Record<string, unknown>>[] = [],
  path = 'root',
): ReactElement<Record<string, unknown>>[] {
  if (Array.isArray(node)) {
    node.forEach((item, i) => collectElements(item, out, `${path}[${i}]`));
    return out;
  }
  if (!isValidElement(node)) return out;
  const el = node as ReactElement<Record<string, unknown>>;
  if (typeof el.type === 'function') {
    const fn = el.type as ((p: Record<string, unknown>) => ReactNode) & { name?: string };
    const nextPath = `${path}/${fn.name || 'fn'}`;
    const prevPath = harness.path;
    harness.path = nextPath;
    harness.cursors.set(nextPath, 0);
    const rendered = fn(el.props);
    harness.path = prevPath;
    collectElements(rendered, out, nextPath);
    return out;
  }
  out.push(el);
  if (el.props.children !== undefined) collectElements(el.props.children as ReactNode, out, path);
  return out;
}

function textOf(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (isValidElement(node)) {
    if (typeof node.type === 'function') {
      const fn = node.type as (p: Record<string, unknown>) => ReactNode;
      return textOf(fn(node.props as Record<string, unknown>));
    }
    return textOf((node.props as { children?: ReactNode }).children);
  }
  return '';
}

function renderWithHarness(element: ReactElement): ReactElement<Record<string, unknown>>[] {
  harness.active = true;
  harness.path = 'root';
  harness.cursors.clear();
  return collectElements(element);
}

function propString(el: ReactElement<Record<string, unknown>> | undefined, key: string): string {
  const value = el?.props[key];
  return typeof value === 'string' ? value : '';
}

function invokeProp<Args extends unknown[]>(
  el: ReactElement<Record<string, unknown>> | undefined,
  prop: string,
  ...args: Args
): unknown {
  expect(el).toBeDefined();
  const fn = el!.props[prop] as ((...a: Args) => unknown) | undefined;
  expect(typeof fn).toBe('function');
  return fn!(...args);
}

function installGlobals(opts?: { standalone?: boolean; nativeIos?: boolean }) {
  vi.stubGlobal('localStorage', {
    getItem: () => null,
    setItem: vi.fn(),
    removeItem: vi.fn(),
  });
  vi.stubGlobal('navigator', {
    standalone: opts?.standalone ?? false,
    onLine: true,
    userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X)',
    vibrate: vi.fn(),
  });
  vi.stubGlobal('document', {
    hidden: false,
    visibilityState: 'visible',
    fullscreenElement: null,
    body: {},
    documentElement: { dataset: {}, style: { setProperty: vi.fn() } },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const winObj: Record<string, unknown> = {
    innerWidth: 390,
    location: { hash: '#/player', origin: 'https://music.test' },
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    setTimeout,
    clearTimeout,
  };
  if (opts?.nativeIos) {
    winObj.HomeMusicIOS = { versionName: '2026.12.138', versionCode: 202612138, serverUrl: 'https://music.test' };
    winObj.webkit = { messageHandlers: { homemusic: { postMessage: vi.fn() } } };
  }
  vi.stubGlobal('window', winObj);
}

describe('versionTuple & iOS PWA detection', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('compares YYYY.M.N tuples strictly without falling back to incompatible integer strides', () => {
    expect(isNewerVersion('2026.12.108', 202612108, '2026.12.124', 20261324)).toBe(true);
    expect(isNewerVersion('2026.12.138', 20261338, '2026.12.124', 202612124)).toBe(false);
    expect(isNewerVersion('2026.12.138', 20261338, '2026.12.138', 202612138)).toBe(false);
    expect(isNewerVersion('2027.1.2', 20270102, '2026.12.999', 202612999)).toBe(false);

    expect(
      isIosUpdateAvailable(
        { versionName: '2026.12.138', versionCode: 20261338, serverUrl: 'https://music.test' },
        { available: true, version_name: '2026.12.124', version_code: 202612124 },
      ),
    ).toBe(false);
  });

  it('detects standalone iOS Safari PWA without matching native Swift .ipa', () => {
    installGlobals({ standalone: true, nativeIos: false });
    expect(isIosStandalonePwa()).toBe(true);

    installGlobals({ standalone: true, nativeIos: true });
    expect(isIosStandalonePwa()).toBe(false);

    installGlobals({ standalone: false, nativeIos: false });
    expect(isIosStandalonePwa()).toBe(false);
  });
});

describe('RecentSearches direct track playback & loading indicator', () => {
  beforeEach(() => {
    resetHarness();
    installGlobals();
    state.desktop = false;
    state.listenCalls = [];
    state.navigateCalls = [];
    state.pickCalls = [];
    state.trackPhases.clear();
    state.recentItems = [
      {
        key: 'track:dz:1',
        kind: 'track',
        ref: 'dz:1',
        title: 'Ночной дождь',
        subtitle: 'Кино',
        cover_url: '/img/1.jpg',
        link: '/album/dz-alb-1',
      },
      {
        key: 'album:dz:2',
        kind: 'album',
        ref: 'dz:2',
        title: 'Группа крови',
        subtitle: 'Кино',
        cover_url: '/img/2.jpg',
        link: '/album/dz:2',
      },
    ];
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('plays track row directly on click instead of navigating to album, and shows spinner while resolving', () => {
    state.trackPhases.set('dz:1', 'resolving');
    const els = renderWithHarness(createElement(RecentSearches, { onPick: (q: string) => state.pickCalls.push(q) }));

    const rowButtons = els.filter((el) => el.type === 'button' && textOf(el).includes('Ночной дождь'));
    const trackRowBtn = rowButtons.find((el) => !propString(el, 'aria-label').startsWith('Слушать:'));
    expect(trackRowBtn).toBeDefined();
    expect(trackRowBtn?.props['aria-busy']).toBe(true);

    invokeProp(trackRowBtn, 'onClick');
    expect(state.listenCalls).toHaveLength(1);
    expect(state.listenCalls[0].track).toMatchObject({ ref: 'dz:1', title: 'Ночной дождь', artist: 'Кино' });
    expect(state.navigateCalls).toEqual([]);

    const overlayBtn = els.find((el) => el.type === 'button' && el.props['aria-label'] === 'Слушать: Ночной дождь');
    expect(propString(overlayBtn, 'className')).toContain('opacity-100');

    const albumRowBtn = els.find(
      (el) => el.type === 'button' && textOf(el).includes('Группа крови') && !el.props['aria-label'],
    );
    invokeProp(albumRowBtn, 'onClick');
    expect(state.navigateCalls).toEqual(['/album/dz:2']);
  });
});

describe('Mobile Player header, immersion mode, and 3-pane swipe stage', () => {
  beforeEach(() => {
    resetHarness();
    installGlobals();
    state.desktop = false;
    state.listenPhase = 'playing';
    state.assignTagCalls = [];
    state.listenTrack = {
      ref: 'lib:42',
      library_track_id: 42,
      title: 'Midnight City',
      artist: 'M83',
      cover_url: '/img/42.jpg',
    };
    state.listenInfo = {
      track_id: 42,
      nd_song_id: 'nd-42',
      kind: 'library',
      title: 'Midnight City',
      artist: 'M83',
    } as ListenOut;
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('omits removed expand button, opens full lyrics from header [💬], toggles immersion on cover tap, and switches to Tags pane', async () => {
    let els = renderWithHarness(createElement(PlayerPage));

    expect(els.find((el) => el.props['aria-label'] === 'Текст во весь экран')).toBeUndefined();
    expect(els.find((el) => propString(el, 'className').includes('from-black/92'))).toBeUndefined();

    const lyricsToggle = els.find((el) => el.type === 'button' && el.props['aria-label'] === 'Текст песни');
    invokeProp(lyricsToggle, 'onClick');

    els = renderWithHarness(createElement(PlayerPage));
    expect(els.find((el) => el.props['aria-label'] === 'Текст песни во весь экран')).toBeDefined();

    const shrinkBtn = els.find((el) => el.type === 'button' && el.props['aria-label'] === 'Свернуть текст');
    invokeProp(shrinkBtn, 'onClick');

    els = renderWithHarness(createElement(PlayerPage));
    const coverBtn = els.find((el) => el.type === 'button' && el.props['aria-label'] === 'Режим погружения');
    invokeProp(coverBtn, 'onClick');

    els = renderWithHarness(createElement(PlayerPage));
    const rootWithImmersion = els.find((el) => el.props['data-mobile-immersion'] === '1');
    expect(rootWithImmersion).toBeDefined();
    expect(els.find((el) => el.props['aria-label'] === 'Открыть полный текст песни')).toBeDefined();
    expect(els.find((el) => el.props['data-mock-player-details'] === '1')).toBeUndefined();

    const exitCoverBtn = els.find((el) => el.type === 'button' && el.props['aria-label'] === 'Выйти из режима погружения');
    invokeProp(exitCoverBtn, 'onClick');

    els = renderWithHarness(createElement(PlayerPage));
    const stage = els.find((el) => el.props['data-mobile-stage'] !== undefined);
    expect(stage?.props['data-stage-pane']).toBe('cover');

    // Simulate left-to-right swipe across the cover stage (> 72px) to reveal Теги pane.
    invokeProp(stage, 'onPointerDown', {
      isPrimary: true,
      pointerType: 'touch',
      button: 0,
      clientX: 100,
      clientY: 220,
      pointerId: 1,
      target: { closest: () => null },
      currentTarget: { setPointerCapture: vi.fn() },
    });
    invokeProp(stage, 'onPointerMove', {
      clientX: 220,
      clientY: 222,
      pointerId: 1,
      currentTarget: { setPointerCapture: vi.fn() },
    });
    invokeProp(stage, 'onPointerUp');

    els = renderWithHarness(createElement(PlayerPage));
    expect(els.find((el) => el.props['data-stage-pane'] === 'tags')).toBeDefined();
    const tagsPane = els.find((el) => el.props['data-mobile-tags-pane'] !== undefined);
    expect(tagsPane).toBeDefined();
    const tagsText = textOf(tagsPane);
    expect(tagsText).toContain('🌙 Ночь');
    expect(tagsText).toContain('Синтипоп');
    expect(tagsText).toContain('🏃 Бег');

    const addRunBtn = els.find((el) => el.type === 'button' && el.props['aria-label'] === 'Добавить тег «Бег»');
    await (invokeProp(addRunBtn, 'onClick') as Promise<void>);
    expect(state.assignTagCalls).toEqual([{ tracks: ['42'], add: [11], remove: [] }]);
  });
});
