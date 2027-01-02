import { createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AlbumOut, FollowOut, PlaylistOut, TrackOut } from '../../api/types';
import type { LibraryMark } from '../../lib/libraryMarks';
import type { KeptList } from '../../lib/offlineDb';
import type { TagSelection } from '../../lib/tags';

vi.hoisted(() => {
  const store = new Map<string, string>();
  const ses = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, String(v)); },
    removeItem: (k: string) => { store.delete(k); },
    clear: () => { store.clear(); },
  });
  vi.stubGlobal('sessionStorage', {
    getItem: (k: string) => ses.get(k) ?? null,
    setItem: (k: string, v: string) => { ses.set(k, String(v)); },
    removeItem: (k: string) => { ses.delete(k); },
    clear: () => { ses.clear(); },
  });
  vi.stubGlobal('navigator', {
    standalone: false,
    onLine: true,
    userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X)',
    maxTouchPoints: 5,
    vibrate: vi.fn(),
  });
  vi.stubGlobal('Element', class Element {});
  vi.stubGlobal('HTMLElement', class HTMLElement {});
  vi.stubGlobal('HTMLInputElement', class HTMLInputElement {});
  vi.stubGlobal('HTMLTextAreaElement', class HTMLTextAreaElement {});
  vi.stubGlobal('document', {
    hidden: false,
    visibilityState: 'visible',
    fullscreenElement: null,
    activeElement: null,
    body: { dataset: {}, appendChild: vi.fn() },
    documentElement: { dataset: {}, style: { setProperty: vi.fn(), removeProperty: vi.fn(), getPropertyValue: () => '' } },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    createElement: vi.fn(() => ({
      type: 'search',
      tabIndex: -1,
      spellcheck: false,
      style: {},
      setAttribute: vi.fn(),
      focus: vi.fn(),
      remove: vi.fn(),
    })),
    querySelector: vi.fn(() => null),
    querySelectorAll: vi.fn(() => []),
  });
  vi.stubGlobal('window', {
    innerWidth: 390,
    innerHeight: 844,
    scrollY: 0,
    location: { hash: '#/library', origin: 'https://music.test', pathname: '/' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    scrollTo: vi.fn(),
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  });
});

const state = vi.hoisted(() => ({
  desktop: false,
  online: true,
  offlineSupported: false,
  routePath: '/library',
  playlists: [] as PlaylistOut[],
  selections: [] as TagSelection[],
  marks: [] as LibraryMark[],
  favoriteAlbums: [] as Array<{
    title: string;
    artist: string;
    artistTo: string | null;
    cover: string;
    refId: string | null;
    ndId: string | null;
    to: string;
  }>,
  following: [] as FollowOut[],
  keptLists: [] as KeptList[],
  keptTrackCount: 0,
  keptBytes: 0,
  albumData: null as AlbumOut | null,
  navigateCalls: [] as string[],
  scrollToCalls: [] as Array<{ top?: number; behavior?: string }>,
  primeFocusCalls: 0,
  pullHandlers: [] as Array<(() => void) | null>,
}));

const harness = vi.hoisted(() => ({
  active: false,
  path: 'root',
  buckets: new Map<string, unknown[]>(),
  cursors: new Map<string, number>(),
  idSeq: 0,
  effects: [] as Array<() => void>,
}));

function resetHarness() {
  harness.active = false;
  harness.path = 'root';
  harness.buckets.clear();
  harness.cursors.clear();
  harness.idSeq = 0;
  harness.effects = [];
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
      const { bucket, idx } = nextSlot(() => `:h${++harness.idSeq}:`);
      return bucket[idx] as string;
    },
    useEffect: (fn: () => void) => {
      if (harness.active) harness.effects.push(fn);
    },
    useLayoutEffect: () => {},
    useMemo: <T,>(fn: () => T) => fn(),
    useCallback: <T extends (...args: never[]) => unknown>(fn: T) => fn,
    useContext: <T,>(ctx: { _currentValue?: T }) => ctx._currentValue as T,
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

vi.mock('../../lib/mobileSearch', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/mobileSearch')>();
  return {
    ...actual,
    primeMobileSearchFocus: () => {
      state.primeFocusCalls += 1;
      actual.primeMobileSearchFocus();
    },
  };
});

vi.mock('../../lib/topPull', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/topPull')>();
  return {
    ...actual,
    useRegisterPullSearch: (onTrigger: (() => void) | null) => {
      state.pullHandlers.push(onTrigger);
    },
  };
});

vi.mock('../../lib/session', () => ({
  useSession: () => ({ me: { id: 1, username: 'tester', is_admin: false, permissions: [] } }),
}));

vi.mock('../../lib/router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/router')>();
  return {
    ...actual,
    useRoute: () => ({ path: state.routePath, query: new URLSearchParams(), full: state.routePath }),
    Link: ({ children, to, onClick, className, 'aria-current': ariaCurrent }: {
      children: ReactNode;
      to: string;
      onClick?: (e: { preventDefault: () => void }) => void;
      className?: string;
      'aria-current'?: string;
    }) => createElement('a', { href: to, onClick, className, 'aria-current': ariaCurrent }, children),
    navigate: (to: string) => {
      state.navigateCalls.push(to);
    },
    goBack: vi.fn(),
    useCanonicalPath: vi.fn(),
  };
});

vi.mock('../../lib/query', () => ({
  useHubQuery: ({ queryKey }: { queryKey: readonly unknown[] }) => {
    const key = queryKey.join(':');
    if (key === 'library:playlists') {
      return { data: state.playlists, error: undefined, loading: false, reload: vi.fn(), setData: vi.fn() };
    }
    if (key === 'library:selections') {
      return { data: state.selections, error: undefined, loading: false, reload: vi.fn(), setData: vi.fn() };
    }
    if (key === 'library:recent') {
      return { data: [], error: undefined, loading: false, reload: vi.fn(), setData: vi.fn() };
    }
    return { data: undefined, error: undefined, loading: false, reload: vi.fn(), setData: vi.fn() };
  },
}));

vi.mock('../../lib/favoriteAlbums', () => ({
  useAlbumLinks: () => state.favoriteAlbums,
}));

vi.mock('../../components/LibraryMarks', () => ({
  PinButton: () => null,
  MarkButtons: () => null,
  useMarkActions: () => ({ marks: state.marks, toggle: vi.fn(), reorder: vi.fn() }),
}));

vi.mock('../../lib/offline', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/offline')>();
  return {
    ...actual,
    offlineSupported: () => state.offlineSupported,
    useDownloadedPlaylist: () => false,
    useKeptList: () => ({ kept: false, total: 0, done: 0, failed: 0, busy: false }),
    useKeptLists: () => ({
      lists: state.keptLists,
      bytes: state.keptBytes,
      tracks: state.keptTrackCount,
      sizeOf: (l: KeptList) => l.refs.length * 1024,
      stateOf: (l: KeptList) => ({ kept: true, total: l.refs.length, done: l.refs.length, failed: 0, busy: false }),
    }),
  };
});

vi.mock('../../lib/releases', () => ({
  useReleases: () => ({
    data: { items: [], following: state.following, artists: state.following.length, unseen: 0 },
    error: undefined,
    loading: false,
    reload: vi.fn(),
  }),
}));

vi.mock('../../lib/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/hooks')>();
  return {
    ...actual,
    useSourceRequest: () => ({
      res: {
        data: state.albumData,
        loading: false,
        error: undefined,
        reload: vi.fn(),
        setData: vi.fn(),
      },
      sources: [],
    }),
  };
});

vi.mock('../../lib/listen', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/listen')>();
  return {
    ...actual,
    useListen: <T,>(sel: (s: {
      track: null;
      phase: 'paused';
      listId: null;
      page: '';
      manualQueue: [];
    }) => T) => sel({ track: null, phase: 'paused', listId: null, page: '', manualQueue: [] }),
    useTrackListenPhase: () => null,
  };
});

vi.mock('../../components/Offline', () => ({
  DownloadedPlaylist: () => null,
  OfflineButton: () => null,
}));

vi.mock('../../components/Album', () => ({
  AlbumHero: ({ album }: { album: { title: string } }) => createElement('div', { 'data-album-hero': album.title }, album.title),
  catalogLook: (a: AlbumOut) => ({ title: a.title, type: a.record_type, artist: a.artist, year: a.year }),
}));

vi.mock('../../components/catalog', () => ({
  ArtistBubble: () => null,
  TrackRow: ({ track }: { track: TrackOut }) => createElement('div', { 'data-track-row': track.ref }, track.title),
  TrackTableHeader: () => null,
  playAll: vi.fn(),
  listenTrack: (t: TrackOut) => t,
}));

vi.mock('../../components/TrackTable', () => ({
  TrackTable: ({ children }: { children: ReactNode }) => createElement('div', { 'data-track-table': '1' }, children),
}));

vi.mock('../../components/LikeButton', () => ({
  LikeButton: () => null,
}));

vi.mock('../../components/AlbumEdit', () => ({ AlbumEdit: () => null }));
vi.mock('../../components/AlbumEditions', () => ({ AlbumEditions: () => null }));
vi.mock('../../components/ArtistsEdit', () => ({ AlbumArtists: () => null }));
vi.mock('../../components/CatalogCorrectionMark', () => ({ CatalogCorrectionMark: () => null }));
vi.mock('../../components/SourceStatuses', () => ({ SourceStatuses: () => null }));
vi.mock('../../components/EntityMenus', () => ({ externalAlbumMenuEntries: () => [] }));
vi.mock('../../components/MenuDestination', () => ({ useMenuDestination: () => ({}) }));

import { useListSearch, useSearchField } from '../../components/ListSearch';
import { TabBar } from '../../components/TabBar';
import { setLibraryFilter, useLibraryFilter } from '../../lib/libraryFilterStore';
import { AlbumPage } from '../Album';
import { LibraryPage } from '../Library';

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

function renderWithHarness(element: ReactElement): ReactElement<Record<string, unknown>>[] {
  harness.active = true;
  harness.path = 'root';
  harness.cursors.clear();
  harness.effects = [];
  state.pullHandlers = [];
  const tree = collectElements(element);
  for (const eff of harness.effects) eff();
  return tree;
}

function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (isValidElement(node)) {
    if (typeof node.type === 'function') {
      const fn = node.type as (p: Record<string, unknown>) => ReactNode;
      return textOf(fn(node.props as Record<string, unknown>));
    }
    return textOf((node.props as { children?: unknown }).children);
  }
  return '';
}

const mkPlaylist = (id: string, name: string, count: number): PlaylistOut => ({
  id,
  name,
  song_count: count,
  pending_count: 0,
  cover_url: null,
  editable: true,
  kind: 'user',
} as PlaylistOut);

const mkTrack = (ref: string, title: string, trackNo = 1): TrackOut => ({
  ref,
  title,
  artist: 'Тестовый артист',
  duration_s: 180,
  owned: true,
  track_no: trackNo,
} as TrackOut);

describe('Mobile Hybrid Library (A + B2) & Universal Pull-Down-to-Search', () => {
  beforeEach(() => {
    resetHarness();
    localStorage.clear();
    sessionStorage.clear();
    setLibraryFilter('all');
    state.desktop = false;
    state.online = true;
    state.offlineSupported = false;
    state.routePath = '/library';
    state.playlists = [];
    state.selections = [];
    state.marks = [];
    state.favoriteAlbums = [];
    state.following = [];
    state.keptLists = [];
    state.keptTrackCount = 0;
    state.keptBytes = 0;
    state.albumData = null;
    state.navigateCalls = [];
    state.scrollToCalls = [];
    state.primeFocusCalls = 0;
    state.pullHandlers = [];
    window.scrollY = 0;
    vi.mocked(window.scrollTo).mockImplementation((opts?: ScrollToOptions | number) => {
      if (typeof opts === 'object' && opts !== null) {
        state.scrollToCalls.push({ top: opts.top, behavior: opts.behavior });
      }
    });
  });

  afterEach(() => {
    resetHarness();
  });

  it('renders unified feed on filter=all with Любимое, pinned items, unpinned playlists+albums sorted by visit recency, and hides tags when selections=[]', () => {
    state.playlists = [
      mkPlaylist('p-pinned', 'Закреплённый микс', 8),
      mkPlaylist('p-recent', 'Свежий плейлист', 12),
      mkPlaylist('p-older', 'Старый плейлист', 5),
    ];
    state.favoriteAlbums = [
      {
        title: 'Альбом Б',
        artist: 'Артист Б',
        artistTo: null,
        cover: '',
        refId: 'dz:2',
        ndId: null,
        to: '/album/dz:2',
      },
      {
        title: 'Закреплённый альбом',
        artist: 'Артист А',
        artistTo: null,
        cover: '',
        refId: 'dz:1',
        ndId: null,
        to: '/album/dz:1',
      },
    ];
    state.marks = [
      { kind: 'playlist', path: '/playlist/p-pinned', title: 'Закреплённый микс', pinned: true, liked: false, artist: '', cover: null },
      { kind: 'album', path: '/album/dz:1', title: 'Закреплённый альбом', pinned: true, liked: true, artist: 'Артист А', cover: null },
    ];
    localStorage.setItem('library:visits:1', JSON.stringify(['/album/dz:2', '/playlist/p-recent', '/playlist/p-older']));
    state.selections = [];

    const tree = renderWithHarness(createElement(LibraryPage));

    // Filter chips: no "Теги" and no "На устройстве" when selections=[] and offlineSupported=false
    const chipButtons = tree.filter((el) => el.type === 'button' && el.props['aria-pressed'] !== undefined);
    const chipLabels = chipButtons.map((b) => textOf(b.props.children));
    expect(chipLabels).toEqual(['Все', 'Плейлисты', 'Альбомы', 'Исполнители']);

    // Unified rows order: Любимое -> pinned (p-pinned, dz:1) -> unpinned sorted by visits (dz:2, p-recent, p-older)
    const rowLinks = tree.filter(
      (el) => el.type === 'a' && typeof el.props.href === 'string' && /^\/(liked|playlist\/|album\/|selection\/)/.test(String(el.props.href)),
    );
    expect(rowLinks.map((a) => a.props.href)).toEqual([
      '/liked',
      '/playlist/p-pinned',
      '/album/dz:1',
      '/album/dz:2',
      '/playlist/p-recent',
      '/playlist/p-older',
    ]);

    const rowTexts = rowLinks.map((a) => textOf(a.props.children));
    expect(rowTexts[1]).toContain('Плейлист · 8 треков');
    expect(rowTexts[2]).toContain('Альбом · Артист А');
    expect(rowTexts[3]).toContain('Альбом · Артист Б');
    expect(rowTexts[4]).toContain('Плейлист · 12 треков');
  });

  it('shows Теги chip and selection rows only when selections.length > 0, and auto-defaults to downloaded when offline with kept items', () => {
    state.selections = [{ id: 7, name: 'Ночной синт', scope: 'liked', filter: {} }];
    state.offlineSupported = true;
    state.online = false;
    state.keptTrackCount = 5;
    state.keptLists = [{ key: 'liked', title: 'Любимое', to: '/liked', refs: ['lib:1', 'lib:2'], at: 100 }];

    let tree = renderWithHarness(createElement(LibraryPage));
    expect(useLibraryFilter()).toBe('downloaded');

    tree = renderWithHarness(createElement(LibraryPage));
    const chipButtons = tree.filter((el) => el.type === 'button' && el.props['aria-pressed'] !== undefined);
    expect(chipButtons.map((b) => textOf(b.props.children))).toEqual([
      'Все',
      'Плейлисты',
      'Альбомы',
      'Исполнители',
      'На устройстве',
      'Теги',
    ]);

    // Downloaded feed renders kept list and reset pill appears in header
    expect(tree.some((el) => el.type === 'a' && el.props.href === '/liked')).toBe(true);
    expect(tree.some((el) => el.type === 'button' && el.props['aria-label'] === 'Сбросить фильтр библиотеки')).toBe(true);

    // Tapping "Все" switches back to 'all' and includes TagSelection row at bottom
    const allChip = chipButtons.find((b) => textOf(b.props.children) === 'Все');
    (allChip!.props.onClick as () => void)();
    tree = renderWithHarness(createElement(LibraryPage));
    expect(useLibraryFilter()).toBe('all');
    expect(tree.some((el) => el.type === 'a' && el.props.href === '/selection/7')).toBe(true);
  });

  it('shows both pinned and unpinned playlists on filter=playlists and opens library/search on pull-down', () => {
    state.playlists = [
      mkPlaylist('p1', 'Закреплённый', 3),
      mkPlaylist('p2', 'Обычный плейлист', 9),
    ];
    state.marks = [
      { kind: 'playlist', path: '/playlist/p1', title: 'Закреплённый', pinned: true, liked: false, artist: '', cover: null },
    ];
    setLibraryFilter('playlists');

    const tree = renderWithHarness(createElement(LibraryPage));
    const links = tree.filter((el) => el.type === 'a' && String(el.props.href).startsWith('/playlist/'));
    expect(links.map((l) => l.props.href)).toEqual(['/playlist/p1', '/playlist/p2']);

    // Pull-down handler registered by LibraryPage triggers primeMobileSearchFocus + navigate('/library/search')
    const pull = state.pullHandlers.find((h) => h !== null);
    expect(pull).toBeTypeOf('function');
    pull!();
    expect(state.primeFocusCalls).toBe(1);
    expect(state.navigateCalls).toEqual(['/library/search']);
  });

  it('handles TabBar repeat-tap on /library: scroll-to-top when scrolled > 24, else cycles filter & morphs icon/label/dots', () => {
    const renderTabBar = () => renderWithHarness(createElement(TabBar, { active: 'library', last: {} }));
    const getLibraryLink = (tree: ReactElement<Record<string, unknown>>[]) =>
      tree.find((el) => el.type === 'a' && el.props.href === '/library');

    // 1. When scrolled > 24, tapping Библиотека scrolls to top instead of cycling
    window.scrollY = 120;
    let tree = renderTabBar();
    let prevented = false;
    (getLibraryLink(tree)!.props.onClick as (e: { preventDefault: () => void }) => void)({
      preventDefault: () => { prevented = true; },
    });
    expect(prevented).toBe(true);
    expect(state.scrollToCalls).toEqual([{ top: 0, behavior: 'smooth' }]);
    expect(useLibraryFilter()).toBe('all');

    // 2. When at scroll top (<= 24), repeat-tapping cycles all -> playlists -> albums -> artists -> all
    window.scrollY = 0;
    const tapAtTop = () => {
      const currentTree = renderTabBar();
      (getLibraryLink(currentTree)!.props.onClick as (e: { preventDefault: () => void }) => void)({
        preventDefault: vi.fn(),
      });
    };

    tapAtTop();
    expect(useLibraryFilter()).toBe('playlists');
    tree = renderTabBar();
    expect(textOf(getLibraryLink(tree)!.props.children)).toContain('Плейлисты');

    tapAtTop();
    expect(useLibraryFilter()).toBe('albums');
    tree = renderTabBar();
    expect(textOf(getLibraryLink(tree)!.props.children)).toContain('Альбомы');

    tapAtTop();
    expect(useLibraryFilter()).toBe('artists');
    tree = renderTabBar();
    expect(textOf(getLibraryLink(tree)!.props.children)).toContain('Артисты');

    tapAtTop();
    expect(useLibraryFilter()).toBe('all');
    tree = renderTabBar();
    expect(textOf(getLibraryLink(tree)!.props.children)).toContain('Библиотека');

    // 3. When leaving /library (e.g. /playlist/1), TabBar reverts to Библиотека without cycle-intercepting
    setLibraryFilter('playlists');
    state.routePath = '/playlist/1';
    tree = renderTabBar();
    const libLinkAway = getLibraryLink(tree)!;
    expect(textOf(libLinkAway.props.children)).toContain('Библиотека');
    expect(libLinkAway.props.onClick).toBeUndefined();
  });

  it('registers pull-to-search inside useSearchField without double-registering in useListSearch', () => {
    function FieldProbe() {
      const sf = useSearchField('Поиск', '/probe-field');
      return createElement('div', { 'data-open': String(sf.open) });
    }

    renderWithHarness(createElement(FieldProbe));
    expect(state.pullHandlers).toHaveLength(1);
    expect(state.pullHandlers[0]).toBeTypeOf('function');

    // Triggering pull-search opens the field and primes mobile keyboard focus
    state.pullHandlers[0]!();
    expect(state.primeFocusCalls).toBe(1);

    const treeAfterOpen = renderWithHarness(createElement(FieldProbe));
    expect(treeAfterOpen[0].props['data-open']).toBe('true');
    // While open, pull handler is unregistered (null)
    expect(state.pullHandlers).toEqual([null]);

    // useListSearch passes registerPull: false to useSearchField, registering only once when tracks.length > 0
    resetHarness();
    const tracks = [mkTrack('t1', 'First')];
    function ListProbe() {
      const ls = useListSearch(tracks, 'Поиск', '/probe-list');
      return createElement('div', { 'data-open': String(ls.open) });
    }
    renderWithHarness(createElement(ListProbe));
    expect(state.pullHandlers).toEqual([null, expect.any(Function)]);
  });

  it('wires pull-down-to-search and live track filtering on AlbumPage', () => {
    state.albumData = {
      ref: 'dz:99',
      title: 'Тестовый альбом',
      artist: 'Тестовый артист',
      artist_ref: 'dz:10',
      record_type: 'album',
      cover_url: null,
      tracks: [
        mkTrack('t1', 'Солнечный день', 1),
        mkTrack('t2', 'Ночной дождь', 2),
      ],
    } as AlbumOut;

    let tree = renderWithHarness(createElement(AlbumPage, { refId: 'dz:99' }));
    expect(tree.filter((el) => el.props['data-track-row']).map((el) => el.props['data-track-row'])).toEqual(['t1', 't2']);
    expect(tree.some((el) => el.props['data-album-hero'])).toBe(true);

    // Pull handler is registered and opens mobile search dock (alone=true -> AlbumHero steps aside)
    const albumPull = state.pullHandlers.find((h) => h !== null);
    expect(albumPull).toBeTypeOf('function');
    albumPull!();

    tree = renderWithHarness(createElement(AlbumPage, { refId: 'dz:99' }));
    expect(tree.some((el) => el.props['data-album-hero'])).toBe(false);
    const searchInput = tree.find((el) => el.type === 'input' && el.props.type === 'search');
    expect(searchInput).toBeDefined();

    // Typing a query filters album tracks live
    (searchInput!.props.onChange as (e: { target: { value: string } }) => void)({ target: { value: 'Ночной' } });
    tree = renderWithHarness(createElement(AlbumPage, { refId: 'dz:99' }));
    expect(tree.filter((el) => el.props['data-track-row']).map((el) => el.props['data-track-row'])).toEqual(['t2']);
  });
});
