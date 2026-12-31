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

const styleProps = vi.hoisted(() => new Map<string, string>());
const pendingEffects = vi.hoisted(() => [] as Array<() => void | (() => void)>);
const effectCleanups = vi.hoisted(() => [] as Array<() => void>);

function flushEffects() {
  const queue = pendingEffects.splice(0, pendingEffects.length);
  for (const fn of queue) {
    const cleanup = fn();
    if (typeof cleanup === 'function') effectCleanups.push(cleanup);
  }
}

vi.hoisted(() => {
  vi.stubGlobal('document', {
    hidden: false,
    visibilityState: 'visible',
    activeElement: null,
    body: { dataset: {} },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    querySelector: vi.fn(() => null),
    querySelectorAll: vi.fn(() => []),
    documentElement: {
      dataset: {},
      style: {
        setProperty: vi.fn((k: string, v: string) => {
          styleProps.set(k, v);
        }),
        removeProperty: vi.fn((k: string) => {
          styleProps.delete(k);
        }),
        getPropertyValue: vi.fn((k: string) => styleProps.get(k) ?? ''),
      },
    },
  });
  vi.stubGlobal('MutationObserver', class {
    observe = vi.fn();
    disconnect = vi.fn();
    takeRecords = vi.fn(() => []);
  });
  vi.stubGlobal('window', {
    location: { hash: '#/liked', origin: 'https://music.example.test', pathname: '/' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    visualViewport: { height: 800, addEventListener: vi.fn(), removeEventListener: vi.fn() },
    innerHeight: 800,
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
    useEffect: (fn: () => void | (() => void)) => {
      pendingEffects.push(fn);
    },
    useSyncExternalStore: <T,>(_sub: (cb: () => void) => () => void, getSnapshot: () => T) => getSnapshot(),
  };
});

vi.mock('react-dom', async () => {
  const actual = await vi.importActual<typeof import('react-dom')>('react-dom');
  return {
    ...actual,
    createPortal: (node: unknown) => node,
  };
});

vi.mock('../lib/reach', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/reach')>();
  return {
    ...actual,
    hubFetch: vi.fn(),
    noteAnswer: vi.fn(),
    suspect: vi.fn(),
  };
});

const desktopFlag = vi.hoisted(() => ({ value: false }));
vi.mock('../lib/desktop', () => ({
  isDesktop: () => desktopFlag.value,
  useDesktop: () => desktopFlag.value,
  useWideTable: () => desktopFlag.value,
}));

const tagsState = vi.hoisted(() => ({
  loaded: true,
  map: {
    'song:1': [1, 2],
    'song:2': [2],
    'song:3': [1],
  } as Record<string, number[]>,
  byId: new Map([
    [1, { id: 1, name: 'Рок', group: 'genre', count: 2 }],
    [2, { id: 2, name: 'Поп', group: 'genre', count: 2 }],
  ]),
}));

vi.mock('../lib/tags', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/tags')>();
  return {
    ...actual,
    useTags: () => tagsState,
  };
});

import { QueryClientProvider } from '@tanstack/react-query';
import { setApiAccount } from '../api/http';
import { AppearanceShowcase } from '../components/AppearanceShowcase';
import { FilterBarStyleSection } from '../components/AppearanceFilterBarCard';
import { ListRailStyleSection } from '../components/AppearanceListRailCard';
import { LyricsPrefsCard } from '../components/LyricsPrefsCard';
import { setForYouStyle, useForYouStyle } from '../components/ForYouTiles';
import { setPlayerCardStyle, setPlayerCardUnified } from '../components/PlayerDetails';
import { FilterSearchHeaderButton, PlaylistFilterBar } from '../components/PlaylistControls';
import { setDockLyricEnabled } from '../components/SeekLine';
import { setSeekPreviewStyle } from '../components/DockSeekPreview';
import type { ListSearch } from '../components/ListSearch';
import { setBeatIconEnabled } from '../lib/appIcon';
import {
  DEFAULT_APPEARANCE,
  appearanceQueryKey,
  clearLastAppearanceCache,
  getAppearanceSnapshot,
  getFilterBarStyle,
  getListRailStyle,
  readPendingAppearance,
  putAppearance,
  sanitizeAppearance,
  setFilterBarStyle,
  setListRailStyle,
  setQueueSwipeStyle,
  useAppearance,
  useListRailStyle,
  useQueueSwipeStyle,
} from '../lib/appearance';
import { setPillWaveEnabled } from '../lib/pillWave';
import { queryClient } from '../lib/queryClient';
import { hubFetch } from '../lib/reach';

function installDomStubs() {
  vi.stubGlobal('document', {
    hidden: false,
    visibilityState: 'visible',
    activeElement: null,
    body: { dataset: {} },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    querySelector: vi.fn(() => null),
    querySelectorAll: vi.fn(() => []),
    documentElement: {
      dataset: {},
      style: {
        setProperty: vi.fn((k: string, v: string) => {
          styleProps.set(k, v);
        }),
        removeProperty: vi.fn((k: string) => {
          styleProps.delete(k);
        }),
        getPropertyValue: vi.fn((k: string) => styleProps.get(k) ?? ''),
      },
    },
  });
  vi.stubGlobal('MutationObserver', class {
    observe = vi.fn();
    disconnect = vi.fn();
    takeRecords = vi.fn(() => []);
  });
  vi.stubGlobal('window', {
    location: { hash: '#/liked', origin: 'https://music.example.test', pathname: '/' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    visualViewport: { height: 800, addEventListener: vi.fn(), removeEventListener: vi.fn() },
    innerHeight: 800,
    setTimeout,
    clearTimeout,
    setInterval: vi.fn(),
    clearInterval: vi.fn(),
  });
}

function makeListSearch(overrides?: Partial<ListSearch>): ListSearch {
  return {
    found: null,
    open: false,
    alone: false,
    q: '',
    keepQueryOnClose: true,
    show: vi.fn(),
    close: vi.fn(),
    clear: vi.fn(),
    dismiss: vi.fn(),
    field: createElement('input', { 'aria-label': 'Поиск в списке' }),
    renderField: () => createElement('input', { 'aria-label': 'Поиск в списке' }),
    ...overrides,
  };
}

describe('account-synced appearance UI preferences & filter_bar_style', () => {
  beforeEach(() => {
    storage.data.clear();
    styleProps.clear();
    pendingEffects.length = 0;
    effectCleanups.length = 0;
    queryClient.clear();
    setApiAccount(null);
    desktopFlag.value = false;
    installDomStubs();
    vi.mocked(hubFetch).mockReset();
    vi.mocked(hubFetch).mockResolvedValue(
      new Response(JSON.stringify({ ...DEFAULT_APPEARANCE, ui_prefs_synced: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }),
    );
  });

  afterEach(() => {
    pendingEffects.length = 0;
    for (const cleanup of effectCleanups) cleanup();
    effectCleanups.length = 0;
    setApiAccount(null);
    vi.restoreAllMocks();
  });

  it('sanitizes all 10 UI preference fields and syncs optimistic changes to PUT /api/auth/appearance', async () => {
    expect(
      sanitizeAppearance({ filter_bar_style: 'unknown', player_card_style: 'bad', queue_swipe_style: 'laser', list_rail_style: 'giant' }),
    ).toEqual(DEFAULT_APPEARANCE);

    const uid = 42;
    setApiAccount(uid);
    queryClient.setQueryData(appearanceQueryKey(uid), { ...DEFAULT_APPEARANCE, ui_prefs_synced: true });

    setBeatIconEnabled(false);
    setPlayerCardStyle('smoked');
    setPlayerCardUnified(true);
    setForYouStyle('sleeves');
    setSeekPreviewStyle('drum');
    setDockLyricEnabled(true);
    setPillWaveEnabled(true);
    setFilterBarStyle('icon');
    setQueueSwipeStyle('undo');
    setListRailStyle('labels');

    expect(getAppearanceSnapshot(uid)).toMatchObject({
      beat_icon: false,
      player_card_style: 'smoked',
      player_card_unified: true,
      for_you_style: 'sleeves',
      seek_preview_style: 'drum',
      dock_lyric: true,
      pill_wave: true,
      filter_bar_style: 'icon',
      queue_swipe_style: 'undo',
      list_rail_style: 'labels',
    });
    expect(getFilterBarStyle()).toBe('icon');
    expect(useQueueSwipeStyle()).toBe('undo');
    expect(getListRailStyle()).toBe('labels');
    expect(useListRailStyle()).toBe('labels');

    await vi.waitFor(() => {
      expect(vi.mocked(hubFetch)).toHaveBeenCalledWith(
        '/api/auth/appearance',
        expect.objectContaining({ method: 'PUT' }),
      );
    });
    const lastBody = JSON.parse((vi.mocked(hubFetch).mock.lastCall?.[1] as { body?: string })?.body ?? '{}');
    expect(lastBody).toEqual({ list_rail_style: 'labels' });
    // Logged-in updates must never leak back into un-namespaced LEGACY_KEYS.
    expect(localStorage.getItem('hm-beat-icon')).toBeNull();
    expect(localStorage.getItem('hm-player-card-style')).toBeNull();
    expect(localStorage.getItem('hm-pill-wave')).toBeNull();
    expect(localStorage.getItem('hm_queue_swipe_style')).toBeNull();
  });

  it('migrates legacy localStorage preferences once when ui_prefs_synced is false, clears legacy keys, and skips empty fresh devices', async () => {
    const uid = 99;
    setApiAccount(uid);
    localStorage.setItem('hm-beat-icon', '0');
    localStorage.setItem('hm-player-card-style', 'liquid');
    localStorage.setItem('hm-player-card-unified', '1');
    localStorage.setItem('hm-for-you-style', 'sleeves');
    localStorage.setItem('hm-seek-preview-style', 'drum');
    localStorage.setItem('hm-dock-lyric', '1');
    localStorage.setItem('hm-pill-wave', '1');
    localStorage.setItem('hm_queue_swipe_style', 'stack');

    // Simulate fetched server payload with ui_prefs_synced: false (dataUpdatedAt > 0).
    queryClient.setQueryData(appearanceQueryKey(uid), { ...DEFAULT_APPEARANCE, ui_prefs_synced: false });

    function Probe() {
      const state = useAppearance(uid);
      const fy = useForYouStyle();
      return createElement('div', null, `${state.filter_bar_style}:${fy}`);
    }

    renderToStaticMarkup(createElement(Probe));
    flushEffects();

    expect(localStorage.getItem(`hm-ui-prefs-migrated-v1:${uid}`)).toBe('1');
    await vi.waitFor(() => {
      expect(vi.mocked(hubFetch)).toHaveBeenCalledWith(
        '/api/auth/appearance',
        expect.objectContaining({ method: 'PUT' }),
      );
    });

    const putCall = vi.mocked(hubFetch).mock.calls.find(
      ([url, init]) => url === '/api/auth/appearance' && (init as RequestInit)?.method === 'PUT',
    );
    expect(putCall).toBeDefined();
    expect(JSON.parse((putCall?.[1] as { body?: string })?.body ?? '{}')).toEqual({
      beat_icon: false,
      player_card_style: 'liquid',
      player_card_unified: true,
      for_you_style: 'sleeves',
      seek_preview_style: 'drum',
      dock_lyric: true,
      pill_wave: true,
      queue_swipe_style: 'stack',
    });
    for (const k of [
      'hm-beat-icon',
      'hm-player-card-style',
      'hm-player-card-unified',
      'hm-for-you-style',
      'hm-seek-preview-style',
      'hm-dock-lyric',
      'hm-pill-wave',
      'hm_queue_swipe_style',
    ]) {
      expect(localStorage.getItem(k)).toBeNull();
    }

    // Fresh device with NO legacy keys and ui_prefs_synced: false must NOT send a dummy PUT.
    vi.mocked(hubFetch).mockClear();
    const uidFresh = 101;
    setApiAccount(uidFresh);
    queryClient.setQueryData(appearanceQueryKey(uidFresh), { ...DEFAULT_APPEARANCE, ui_prefs_synced: false });
    function ProbeFresh() {
      const state = useAppearance(uidFresh);
      return createElement('div', null, state.filter_bar_style);
    }
    renderToStaticMarkup(createElement(ProbeFresh));
    flushEffects();
    expect(localStorage.getItem(`hm-ui-prefs-migrated-v1:${uidFresh}`)).toBe('1');
    expect(vi.mocked(hubFetch)).not.toHaveBeenCalled();

    // Already synced account on a fresh device must NOT migrate or overwrite server preferences.
    vi.mocked(hubFetch).mockClear();
    const uid2 = 100;
    setApiAccount(uid2);
    queryClient.setQueryData(appearanceQueryKey(uid2), {
      ...DEFAULT_APPEARANCE,
      filter_bar_style: 'icon',
      ui_prefs_synced: true,
    });
    function Probe2() {
      const state = useAppearance(uid2);
      return createElement('div', null, state.filter_bar_style);
    }
    renderToStaticMarkup(createElement(Probe2));
    flushEffects();
    expect(localStorage.getItem(`hm-ui-prefs-migrated-v1:${uid2}`)).toBeNull();
    expect(vi.mocked(hubFetch)).not.toHaveBeenCalled();
  });

  it('preserves newer concurrent pending patches on putAppearance completion and clears last-cache on logout', async () => {
    const uid = 55;
    setApiAccount(uid);
    queryClient.setQueryData(appearanceQueryKey(uid), { ...DEFAULT_APPEARANCE, ui_prefs_synced: true });
    localStorage.setItem(`hm-appearance-pending:${uid}`, JSON.stringify({ pill_wave: true }));

    let resolvePut: ((res: Response) => void) | undefined;
    vi.mocked(hubFetch).mockImplementationOnce(
      () => new Promise<Response>((resolve) => { resolvePut = resolve; }),
    );

    const pendingPut = putAppearance({ beat_icon: false }, uid);
    await vi.waitFor(() => {
      expect(resolvePut).toBeDefined();
    });
    // Simulate a newer concurrent patch written while the first PUT is in flight.
    localStorage.setItem(`hm-appearance-pending:${uid}`, JSON.stringify({ pill_wave: true, dock_lyric: true }));
    resolvePut!(
      new Response(JSON.stringify({ ...DEFAULT_APPEARANCE, beat_icon: false, ui_prefs_synced: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }),
    );
    await pendingPut;
    expect(readPendingAppearance(uid)).toEqual({ pill_wave: true, dock_lyric: true });

    // When pending is unchanged during PUT completion, it is cleared.
    await putAppearance({ filter_bar_style: 'icon' }, uid);
    expect(readPendingAppearance(uid)).toBeNull();
    expect(localStorage.getItem('hm-appearance-last-v3')).not.toBeNull();

    setApiAccount(null);
    clearLastAppearanceCache();
    expect(localStorage.getItem('hm-appearance-last-v3')).toBeNull();
    expect(getAppearanceSnapshot()).toEqual(DEFAULT_APPEARANCE);
  });

  it('renders FilterBarStyleSection selector with both ribbon and icon preview cards', () => {
    const ribbonHtml = renderToStaticMarkup(createElement(FilterBarStyleSection));
    expect(ribbonHtml).toContain('role="radiogroup"');
    expect(ribbonHtml).toContain('aria-label="Поиск и теги в списках"');
    expect(ribbonHtml).toContain('Лента с тегами');
    expect(ribbonHtml).toContain('Кнопка в шапке');
    expect(ribbonHtml).toMatch(/aria-checked="true"[^>]*>[\s\S]*Лента с тегами[\s\S]*aria-checked="false"[^>]*>[\s\S]*Кнопка в шапке/);

    setFilterBarStyle('icon');
    const iconHtml = renderToStaticMarkup(createElement(FilterBarStyleSection));
    expect(iconHtml).toContain('Только значок поиска рядом с сортировкой');
    expect(iconHtml).toMatch(/aria-checked="false"[^>]*>[\s\S]*Лента с тегами[\s\S]*aria-checked="true"[^>]*>[\s\S]*Кнопка в шапке/);
  });

  it('renders ListRailStyleSection selector with off, labels, and tracks preview cards', () => {
    const defaultHtml = renderToStaticMarkup(createElement(ListRailStyleSection));
    expect(defaultHtml).toContain('role="radiogroup"');
    expect(defaultHtml).toContain('aria-label="Быстрая шкала справа в списках"');
    expect(defaultHtml).toContain('Выключено');
    expect(defaultHtml).toContain('Годы и буквы');
    expect(defaultHtml).toContain('Годы и трек');
    expect(defaultHtml).toMatch(/aria-checked="false"[^>]*>[\s\S]*Выключено[\s\S]*aria-checked="false"[^>]*>[\s\S]*Годы и буквы[\s\S]*aria-checked="true"[^>]*>[\s\S]*Годы и трек/);

    setListRailStyle('off');
    const offHtml = renderToStaticMarkup(createElement(ListRailStyleSection));
    expect(offHtml).toMatch(/aria-checked="true"[^>]*>[\s\S]*Выключено[\s\S]*aria-checked="false"[^>]*>[\s\S]*Годы и буквы[\s\S]*aria-checked="false"[^>]*>[\s\S]*Годы и трек/);

    setListRailStyle('labels');
    const labelsHtml = renderToStaticMarkup(createElement(ListRailStyleSection));
    expect(labelsHtml).toMatch(/aria-checked="false"[^>]*>[\s\S]*Выключено[\s\S]*aria-checked="true"[^>]*>[\s\S]*Годы и буквы[\s\S]*aria-checked="false"[^>]*>[\s\S]*Годы и трек/);
  });

  it('renders FilterSearchHeaderButton only in icon mode and highlights active filters', () => {
    const search = makeListSearch();
    expect(renderToStaticMarkup(createElement(FilterSearchHeaderButton, { search, filter: {} }))).toBe('');

    setFilterBarStyle('icon');
    const idleHtml = renderToStaticMarkup(createElement(FilterSearchHeaderButton, { search, filter: {} }));
    expect(idleHtml).toContain('aria-label="Поиск и теги"');
    expect(idleHtml).not.toContain('after:bg-accent');

    const activeHtml = renderToStaticMarkup(
      createElement(FilterSearchHeaderButton, { search: makeListSearch({ q: 'muse' }), filter: { '1': 'yes' } }),
    );
    expect(activeHtml).toContain('aria-label="Поиск и теги (фильтр включён)"');
    expect(activeHtml).toContain('!text-accent');
    expect(activeHtml).toContain('after:bg-accent');
  });

  it('hides bottom ribbon and clears --filter-bar-h in mobile icon mode at rest, reveals tags on search tap, and shows only active pills when filtered', () => {
    setFilterBarStyle('icon');
    desktopFlag.value = false;
    const songIds = ['song:1', 'song:2', 'song:3'];

    // 1. Mobile closed, no active filters: ribbon hidden & --filter-bar-h set to 0px.
    const restHtml = renderToStaticMarkup(
      createElement(PlaylistFilterBar, {
        search: makeListSearch({ open: false, q: '' }),
        songIds,
        shownSongIds: songIds,
        filter: {},
        onFilterChange: vi.fn(),
        shownCount: 3,
      }),
    );
    flushEffects();
    expect(restHtml).not.toContain('aria-label="Поиск и фильтры"');
    expect(styleProps.get('--filter-bar-h')).toBe('0px');

    for (const cleanup of effectCleanups) cleanup();
    effectCleanups.length = 0;
    expect(styleProps.has('--filter-bar-h')).toBe(false);

    // 2. Mobile open search with empty query: shows search dock + [Теги] chip + quick tags above dock.
    const openEmptyHtml = renderToStaticMarkup(
      createElement(PlaylistFilterBar, {
        search: makeListSearch({ open: true, q: '' }),
        songIds,
        shownSongIds: songIds,
        filter: {},
        onFilterChange: vi.fn(),
        shownCount: 3,
      }),
    );
    expect(openEmptyHtml).toContain('aria-label="Поиск в списке"');
    expect(openEmptyHtml).toContain('aria-label="Быстрые теги"');
    expect(openEmptyHtml).toContain('Теги');
    expect(openEmptyHtml).toContain('Рок');
    expect(openEmptyHtml).toContain('Поп');

    // 2b. Mobile open search with non-matching query still keeps [Теги] accessible.
    const openQueryHtml = renderToStaticMarkup(
      createElement(PlaylistFilterBar, {
        search: makeListSearch({ open: true, q: 'nomatch' }),
        songIds,
        shownSongIds: [],
        filter: {},
        onFilterChange: vi.fn(),
        shownCount: 0,
      }),
    );
    expect(openQueryHtml).toContain('aria-label="Подходящие теги"');
    expect(openQueryHtml).toContain('>Теги<');

    // 3. Mobile closed with active query & selected tag: shows reset, query pill, [Теги] chip, and active tag pill (no unselected Поп, no Поиск).
    const filteredClosedHtml = renderToStaticMarkup(
      createElement(PlaylistFilterBar, {
        search: makeListSearch({ open: false, q: 'live' }),
        songIds,
        shownSongIds: ['song:1'],
        filter: { '1': 'yes' },
        onFilterChange: vi.fn(),
        shownCount: 1,
      }),
    );
    expect(filteredClosedHtml).toContain('aria-label="Поиск и фильтры"');
    expect(filteredClosedHtml).toContain('aria-label="Сбросить все фильтры"');
    expect(filteredClosedHtml).toContain('live');
    expect(filteredClosedHtml).toContain('Рок');
    expect(filteredClosedHtml).toContain('>Теги<');
    expect(filteredClosedHtml).not.toContain('Поп');
    expect(filteredClosedHtml).not.toContain('>Поиск<');

    // 4. Desktop icon mode: hidden at rest, shown when search is open.
    desktopFlag.value = true;
    const desktopRest = renderToStaticMarkup(
      createElement(PlaylistFilterBar, {
        search: makeListSearch({ open: false, q: '' }),
        songIds,
        shownSongIds: songIds,
        filter: {},
        onFilterChange: vi.fn(),
        shownCount: 3,
      }),
    );
    expect(desktopRest).toBe('');

    const desktopOpen = renderToStaticMarkup(
      createElement(PlaylistFilterBar, {
        search: makeListSearch({ open: true, q: '' }),
        songIds,
        shownSongIds: songIds,
        filter: {},
        onFilterChange: vi.fn(),
        shownCount: 3,
      }),
    );
    expect(desktopOpen).toContain('aria-label="Поиск и фильтры"');
    expect(desktopOpen).toContain('Теги');
  });

  it('renders AppearanceShowcase and LyricsPrefsCard with all visual previews collapsed initially and gated by platform', () => {
    // Mobile viewport: shows mobile gesture group, hides desktop lyrics-dock cross-link & desktop karaoke dock card.
    desktopFlag.value = false;
    const mobileAppearanceHtml = renderToStaticMarkup(createElement(AppearanceShowcase, { meId: 1 }));
    expect(mobileAppearanceHtml).toContain('Иконка приложения');
    expect(mobileAppearanceHtml).toContain('Живая иконка под бит');
    expect(mobileAppearanceHtml).toContain('Фон карточек в плеере');
    expect(mobileAppearanceHtml).toContain('Раздел «Для вас»');
    expect(mobileAppearanceHtml).toContain('Поиск и теги в списках');
    expect(mobileAppearanceHtml).toContain('Быстрая шкала справа в списках');
    expect(mobileAppearanceHtml).toContain('Жесты на телефоне');
    expect(mobileAppearanceHtml).toContain('Анимация свайпа в очередь');
    expect(mobileAppearanceHtml).toContain('Живая лента фильтров');
    expect(mobileAppearanceHtml).not.toContain('Тексты и караоке →');
    expect(mobileAppearanceHtml).not.toContain('Windows');
    // Zero previews open on initial load:
    expect(mobileAppearanceHtml).not.toContain('aria-expanded="true"');
    expect(mobileAppearanceHtml).not.toContain('role="radiogroup"');

    const mobileLyricsHtml = renderToStaticMarkup(
      createElement(QueryClientProvider, { client: queryClient }, createElement(LyricsPrefsCard)),
    );
    expect(mobileLyricsHtml).toContain('Транскрипция азиатских песен');
    expect(mobileLyricsHtml).not.toContain('Панель плеера на компьютере');
    expect(mobileLyricsHtml).not.toContain('Подсказка текста при перемотке');

    // Desktop viewport: hides mobile gesture group, shows desktop lyrics-dock cross-link & collapsed desktop karaoke dock card.
    desktopFlag.value = true;
    const desktopAppearanceHtml = renderToStaticMarkup(createElement(AppearanceShowcase, { meId: 1 }));
    expect(desktopAppearanceHtml).not.toContain('Жесты на телефоне');
    expect(desktopAppearanceHtml).not.toContain('Анимация свайпа в очередь');
    expect(desktopAppearanceHtml).toContain('Тексты и караоке →');
    expect(desktopAppearanceHtml).not.toContain('aria-expanded="true"');

    const desktopLyricsHtml = renderToStaticMarkup(
      createElement(QueryClientProvider, { client: queryClient }, createElement(LyricsPrefsCard)),
    );
    expect(desktopLyricsHtml).toContain('Панель плеера на компьютере');
    expect(desktopLyricsHtml).toContain('Караоке вместо кнопок плеера');
    expect(desktopLyricsHtml).toContain('Подсказка текста при перемотке');
    expect(desktopLyricsHtml).not.toContain('aria-expanded="true"');
    expect(desktopLyricsHtml).not.toContain('Демонстрационная полоса перемотки');
  });
});
