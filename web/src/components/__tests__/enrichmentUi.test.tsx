import { cloneElement, isValidElement, type ReactElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { MusicVideoOut, SongFactsOut, TasteExclusionsOut } from '../../api/types';
import type { ListenTrack } from '../../lib/listenTrack';

const state = vi.hoisted(() => ({
  online: true,
  reachEpoch: 0,
  desktop: true,
  nativeIos: false,
  keptImage: undefined as string | null | undefined,
  songFacts: undefined as SongFactsOut | undefined,
  musicVideo: undefined as MusicVideoOut | undefined,
  musicVideoLoading: false,
  musicVideoError: undefined as string | undefined,
  setTrackExcluded: vi.fn(),
  setPlaylistExcluded: vi.fn(),
  toast: vi.fn(),
  toastError: vi.fn(),
  setQueryData: vi.fn(),
  invalidateQueries: vi.fn(),
  pause: vi.fn(),
  postIosCommand: vi.fn(() => state.nativeIos),
  windowOpen: vi.fn(),
}));

const reactHarness = vi.hoisted(() => ({
  active: false,
  slots: [] as unknown[],
  cursor: 0,
  effects: [] as Array<() => void | (() => void)>,
  idCounter: 0,
}));

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useState: <T,>(initial: T | (() => T)) => {
      if (!reactHarness.active) return actual.useState(initial);
      const idx = reactHarness.cursor++;
      if (!(idx in reactHarness.slots)) {
        reactHarness.slots[idx] = typeof initial === 'function' ? (initial as () => T)() : initial;
      }
      const setter = (next: T | ((prev: T) => T)) => {
        const prev = reactHarness.slots[idx] as T;
        reactHarness.slots[idx] = typeof next === 'function' ? (next as (p: T) => T)(prev) : next;
      };
      return [reactHarness.slots[idx] as T, setter] as const;
    },
    useRef: <T,>(initial: T) => {
      if (!reactHarness.active) return actual.useRef(initial);
      const idx = reactHarness.cursor++;
      if (!(idx in reactHarness.slots)) reactHarness.slots[idx] = { current: initial };
      return reactHarness.slots[idx] as { current: T };
    },
    useId: () => {
      if (!reactHarness.active) return actual.useId();
      const idx = reactHarness.cursor++;
      if (!(idx in reactHarness.slots)) reactHarness.slots[idx] = `:r${++reactHarness.idCounter}:`;
      return reactHarness.slots[idx] as string;
    },
    useEffect: (fn: () => void | (() => void), deps?: readonly unknown[]) => {
      if (!reactHarness.active) return actual.useEffect(fn, deps);
      reactHarness.effects.push(fn);
    },
    useLayoutEffect: (fn: () => void | (() => void), deps?: readonly unknown[]) => {
      if (!reactHarness.active) return actual.useLayoutEffect(fn, deps);
      reactHarness.effects.push(fn);
    },
    useSyncExternalStore: <T,>(sub: (cb: () => void) => () => void, snap: () => T, server?: () => T) => {
      if (!reactHarness.active) return actual.useSyncExternalStore(sub, snap, server);
      return snap();
    },
  };
});

vi.mock('../../api/client', () => ({
  api: {
    songFacts: vi.fn(),
    musicVideoInfo: vi.fn(),
    tasteExclusions: vi.fn(),
    setTrackTasteExcluded: state.setTrackExcluded,
    setPlaylistTasteExcluded: state.setPlaylistExcluded,
  },
  errorMessage: (err: unknown) => (err instanceof Error ? err.message : String(err)),
  isAbort: () => false,
}));

vi.mock('../../lib/reach', () => ({
  useHubReachable: () => state.online,
  hubReachable: () => state.online,
  useHubReachEpoch: () => state.reachEpoch,
  hubFetch: vi.fn(),
  noteAnswer: vi.fn(),
  noteReached: vi.fn(),
  onHubBack: () => () => {},
  suspect: vi.fn(),
}));

vi.mock('../../lib/desktop', () => ({
  isDesktop: () => state.desktop,
  useDesktop: () => state.desktop,
  useWideTable: () => state.desktop,
}));

vi.mock('../../lib/nativeIos', () => ({
  isNativeIos: () => state.nativeIos,
  postIosCommand: state.postIosCommand,
}));

vi.mock('../../lib/deviceFiles', () => ({
  useKeptImage: (src: string | null | undefined) => (state.keptImage !== undefined ? state.keptImage : src),
}));

vi.mock('../../lib/query', () => ({
  useHubQuery: ({ queryKey, enabled = true }: { queryKey: readonly unknown[]; enabled?: boolean }) => {
    if (!enabled) {
      return { data: undefined, error: undefined, loading: false, reload: vi.fn(), setData: vi.fn() };
    }
    const kind = queryKey[1];
    if (kind === 'song-facts') {
      return { data: state.songFacts, error: undefined, loading: false, reload: vi.fn(), setData: vi.fn() };
    }
    if (kind === 'music-video') {
      return {
        data: state.musicVideo,
        error: state.musicVideoError,
        loading: state.musicVideoLoading,
        reload: vi.fn(),
        setData: vi.fn(),
      };
    }
    return { data: undefined, error: undefined, loading: false, reload: vi.fn(), setData: vi.fn() };
  },
}));

vi.mock('../../lib/queryClient', () => ({
  queryClient: {
    setQueryData: state.setQueryData,
    invalidateQueries: state.invalidateQueries,
  },
}));

vi.mock('../../lib/ui', () => ({
  toast: state.toast,
  toastError: state.toastError,
}));

vi.mock('../../lib/listen', () => ({
  pause: state.pause,
}));

vi.mock('../../lib/listenControls', () => ({
  pause: state.pause,
}));

vi.mock('../../lib/backDismiss', () => ({
  useBackDismiss: vi.fn(),
}));

vi.mock('../EntityMenus', () => ({
  AlbumMenu: () => null,
  CreditedArtistMenu: () => null,
  NdAlbumMenu: () => null,
}));
vi.mock('../Versions', () => ({ OtherVersions: () => null }));
vi.mock('../LikeButton', () => ({ LikeButton: () => null }));
vi.mock('../../lib/findFile', () => ({
  filePickerTarget: () => null,
  openFindFile: vi.fn(),
}));

import { clientExtras } from '../../api/clientExtras';
import {
  GeniusSongFactsCard,
  formatMoreAnnotations,
  formatRelationKind,
  formatSampledInCount,
} from '../GeniusSongFactsCard';
import {
  MusicVideoModal,
  isPointerOutsideRect,
  youtubeSearchUrl,
} from '../MusicVideoModal';
import { MusicVideoCard } from '../PlayerDetails';
import { ServiceBadge, serviceName } from '../ServiceBadge';
import { Cover } from '../ui';
import { directImageFallback, imageUrl, rewriteYoutubeImageUrl } from '../../lib/img';
import { cancelFade, pauseAudio, playAudio } from '../../lib/listenMedia';
import { rt, setState } from '../../lib/listenState';
import {
  closeMusicVideo,
  isSafeHttpUrl,
  isSafeYoutubeAppUrl,
  isSafeYoutubeEmbedUrl,
  isValidYoutubeId,
  openExternalUrl,
  openMusicVideo,
  resolveYoutubeEmbedUrl,
} from '../../lib/musicVideo';
import {
  isPlaylistExcludedFromTaste,
  isTrackExcludedFromTaste,
  togglePlaylistTasteExclusion,
  toggleTrackTasteExclusion,
} from '../../lib/tasteExclusions';

type TreeNode = ReactElement | string | number | boolean | null | undefined | TreeNode[];

function expandNode(node: TreeNode): TreeNode {
  if (node == null || typeof node === 'boolean' || typeof node === 'string' || typeof node === 'number') {
    return node;
  }
  if (Array.isArray(node)) {
    return node.map(expandNode);
  }
  if (typeof node.type === 'function') {
    const fn = node.type as (props: Record<string, unknown>) => TreeNode;
    return expandNode(fn(node.props as Record<string, unknown>));
  }
  const props = node.props as { children?: TreeNode };
  if (props.children !== undefined) {
    return cloneElement(node, undefined, expandNode(props.children));
  }
  return node;
}

function renderWithHarness(renderFn: () => TreeNode): TreeNode {
  reactHarness.active = true;
  reactHarness.cursor = 0;
  reactHarness.effects = [];
  try {
    const tree = expandNode(renderFn());
    const effects = reactHarness.effects.splice(0, reactHarness.effects.length);
    for (const eff of effects) eff();
    return tree;
  } finally {
    reactHarness.active = false;
  }
}

function resetHarness() {
  reactHarness.slots = [];
  reactHarness.cursor = 0;
  reactHarness.effects = [];
  reactHarness.idCounter = 0;
}

function findElements(node: TreeNode, match: (el: ReactElement) => boolean): ReactElement[] {
  const out: ReactElement[] = [];
  const visit = (cur: TreeNode) => {
    if (cur == null || typeof cur === 'boolean' || typeof cur === 'string' || typeof cur === 'number') return;
    if (Array.isArray(cur)) {
      for (const child of cur) visit(child);
      return;
    }
    if (isValidElement(cur)) {
      if (match(cur)) out.push(cur);
      const props = cur.props as { children?: TreeNode };
      if (props.children !== undefined) visit(props.children);
    }
  };
  visit(node);
  return out;
}

const SAMPLE_TRACK: ListenTrack = {
  ref: 'ym:12345',
  title: 'Nightcall',
  artist: 'Kavinsky',
  duration_s: 258,
  library_track_id: 42,
  nd_song_id: 'nd-42',
};

function makeSongFacts(overrides: Partial<SongFactsOut> = {}): SongFactsOut {
  return {
    found: false,
    genius_url: null,
    title: null,
    artist: null,
    about: null,
    annotations: [],
    relations: [],
    sampled_in_count: 0,
    producers: [],
    writers: [],
    recording_location: null,
    release_date: null,
    language: null,
    translated: false,
    ...overrides,
  };
}

function makeMusicVideo(overrides: Partial<MusicVideoOut> = {}): MusicVideoOut {
  return {
    found: false,
    youtube_id: null,
    youtube_url: null,
    title: null,
    channel: null,
    duration_s: null,
    thumbnail_url: null,
    direct_thumbnail_url: null,
    embed_url: null,
    app_url: null,
    source: null,
    ...overrides,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  resetHarness();
});

describe('GeniusSongFactsCard', () => {
  beforeEach(() => {
    state.online = true;
    state.songFacts = undefined;
  });

  it('formats Russian plurals and relation labels accurately', () => {
    expect(formatMoreAnnotations(1)).toBe('Ещё 1 разбор строк');
    expect(formatMoreAnnotations(2)).toBe('Ещё 2 разбора строк');
    expect(formatMoreAnnotations(5)).toBe('Ещё 5 разборов строк');
    expect(formatMoreAnnotations(21)).toBe('Ещё 21 разбор строк');

    expect(formatSampledInCount(1)).toBe('Сэмплировано в 1 треке');
    expect(formatSampledInCount(14)).toBe('Сэмплировано в 14 треках');
    expect(formatSampledInCount(21)).toBe('Сэмплировано в 21 треке');

    expect(formatRelationKind('samples')).toBe('Сэмплирует');
    expect(formatRelationKind('interpolates')).toBe('Интерполяция');
    expect(formatRelationKind('cover_of')).toBe('Кавер на');
  });

  it('renders nothing when facts are missing or track is an upload', () => {
    state.songFacts = makeSongFacts();
    expect(
      renderToStaticMarkup(
        <GeniusSongFactsCard track={SAMPLE_TRACK} libraryId={42} songId="nd-42" cardStyle="solid" unified={false} />,
      ),
    ).toBe('');

    state.songFacts = makeSongFacts({
      found: true,
      about: 'История создания.',
    });
    const uploadTrack: ListenTrack = { ...SAMPLE_TRACK, ref: 'up:99' };
    expect(
      renderToStaticMarkup(
        <GeniusSongFactsCard track={uploadTrack} libraryId={null} songId={null} cardStyle="solid" unified={false} />,
      ),
    ).toBe('');
  });

  it('renders story, verified annotation, accordion for extra breakdowns, relations, and studio metadata', () => {
    const longAbout = 'A'.repeat(280);
    state.songFacts = {
      found: true,
      genius_url: 'https://genius.com/Kavinsky-nightcall-lyrics',
      title: 'Nightcall',
      artist: 'Kavinsky',
      about: longAbout,
      annotations: [
        {
          fragment: "I'm giving you a night call to tell you how I feel",
          body: 'Трек вдохновлён атмосферой ночного Лос-Анджелеса.',
          verified: true,
          author: 'Kavinsky',
          votes: 120,
        },
        {
          fragment: "There's something inside you",
          body: 'Вокальную партию исполнила Lovefoxxx.',
          verified: false,
          author: null,
          votes: 45,
        },
      ],
      relations: [
        { kind: 'samples', title: 'Midnight', artist: 'Test Artist', url: 'https://genius.com/test' },
      ],
      sampled_in_count: 3,
      producers: ['Guy-Manuel de Homem-Christo'],
      writers: ['Kavinsky'],
      recording_location: 'Paris',
      release_date: '2010-04-02',
      language: 'ru',
      translated: true,
    };

    const html = renderToStaticMarkup(
      <GeniusSongFactsCard track={SAMPLE_TRACK} libraryId={42} songId="nd-42" cardStyle="liquid" unified={false} />,
    );
    expect(html).toContain('О треке · Genius');
    expect(html).toContain('На Genius');
    expect(html).toContain('Читать полностью');
    expect(html).toContain('Слова артиста · Kavinsky');
    expect(html).toContain('Трек вдохновлён атмосферой ночного Лос-Анджелеса.');
    expect(html).toContain('<details');
    expect(html).toContain('Ещё 1 разбор строк');
    expect(html).toContain('Вокальную партию исполнила Lovefoxxx.');
    expect(html).toContain('Сэмплирует:');
    expect(html).toContain('Сэмплировано в 3 треках');
    expect(html).toContain('Продюсер: Guy-Manuel de Homem-Christo · Записано: Paris · Релиз: 2010-04-02');
  });

  it('uses plural producer label and omits unsafe external URLs', () => {
    state.songFacts = makeSongFacts({
      found: true,
      genius_url: 'javascript:alert(1)',
      producers: ['Guy-Manuel', 'Thomas Bangalter'],
      relations: [
        { kind: 'samples', title: 'Unsafe', artist: 'Mallory', url: 'data:text/html,boom' },
        { kind: 'cover_of', title: 'Safe', artist: 'Artist', url: 'https://genius.com/safe' },
      ],
    });

    const html = renderToStaticMarkup(
      <GeniusSongFactsCard track={SAMPLE_TRACK} libraryId={42} songId="nd-42" cardStyle="solid" unified={false} />,
    );
    expect(html).toContain('Продюсеры: Guy-Manuel, Thomas Bangalter');
    expect(html).not.toContain('На Genius');
    expect(html).toContain('<div class="inline-flex max-w-full items-center rounded-lg bg-fg/[0.05] px-2.5 py-1 text-xs"><span class="text-muted">Сэмплирует:</span> <span class="text-fg/90">Unsafe — Mallory</span></div>');
    expect(html).toContain('<button type="button" class="inline-flex max-w-full items-center gap-1 rounded-lg bg-fg/[0.05] px-2.5 py-1 text-left text-xs transition-colors hover:bg-fg/[0.1]"><span class="min-w-0 truncate"><span class="text-muted">Кавер на:</span> <span class="text-fg/90">Safe — Artist</span></span>');
  });
});

describe('MusicVideoCard & MusicVideoModal (Variant A)', () => {
  beforeEach(() => {
    resetHarness();
    state.online = true;
    state.reachEpoch = 0;
    state.desktop = true;
    state.nativeIos = false;
    state.keptImage = undefined;
    state.musicVideo = undefined;
    state.musicVideoLoading = false;
    state.musicVideoError = undefined;
    state.pause.mockReset();
    state.postIosCommand.mockReset();
    state.postIosCommand.mockImplementation(() => state.nativeIos);
    state.windowOpen.mockReset();
    vi.stubGlobal('window', { open: state.windowOpen });
    closeMusicVideo();
  });

  it('removes prepareMusicVideo from clientExtras and renders MusicVideoCard only when found', () => {
    expect('prepareMusicVideo' in clientExtras).toBe(false);

    state.musicVideo = makeMusicVideo();
    expect(
      renderToStaticMarkup(
        <MusicVideoCard track={SAMPLE_TRACK} libraryId={42} songId="nd-42" cardStyle="solid" unified={true} />,
      ),
    ).toBe('');

    state.musicVideo = makeMusicVideo({
      found: true,
      youtube_id: 'MV_3Dpw-BRY',
      youtube_url: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
      title: 'Kavinsky - Nightcall (Official Video)',
      channel: 'KavinskyVEVO',
      duration_s: 254,
      thumbnail_url: '/api/video/thumb/MV_3Dpw-BRY',
      direct_thumbnail_url: 'https://img.youtube.com/vi/MV_3Dpw-BRY/hqdefault.jpg',
      embed_url: 'https://www.youtube-nocookie.com/embed/MV_3Dpw-BRY?autoplay=1&playsinline=1&rel=0',
      app_url: 'youtube://www.youtube.com/watch?v=MV_3Dpw-BRY',
    });

    const html = renderToStaticMarkup(
      <MusicVideoCard track={SAMPLE_TRACK} libraryId={42} songId="nd-42" cardStyle="solid" unified={true} />,
    );
    expect(html).toContain('Официальный клип');
    expect(html).toContain('Kavinsky - Nightcall (Official Video)');
    expect(html).toContain('KavinskyVEVO');
    expect(html).toContain('4:14');
    expect(html).toContain('/api/video/thumb/MV_3Dpw-BRY');
    expect(html).toContain('referrerPolicy="no-referrer"');
  });

  it('on Desktop: tapping MusicVideoCard opens MusicVideoModal with immediate YouTube embed iframe', () => {
    state.desktop = true;
    state.musicVideo = makeMusicVideo({
      found: true,
      youtube_id: 'MV_3Dpw-BRY',
      youtube_url: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
      title: 'Kavinsky - Nightcall',
      channel: 'Kavinsky',
      duration_s: 254,
      thumbnail_url: '/api/video/thumb/MV_3Dpw-BRY',
      direct_thumbnail_url: 'https://img.youtube.com/vi/MV_3Dpw-BRY/hqdefault.jpg',
      embed_url: 'https://www.youtube-nocookie.com/embed/MV_3Dpw-BRY?autoplay=1&playsinline=1&rel=0',
      app_url: 'youtube://www.youtube.com/watch?v=MV_3Dpw-BRY',
    });

    const cardTree = renderWithHarness(() => (
      <MusicVideoCard track={SAMPLE_TRACK} libraryId={42} songId="nd-42" cardStyle="solid" unified={true} />
    ));
    const [btn] = findElements(cardTree, (el) => el.type === 'button');
    expect(btn).toBeDefined();
    (btn.props as { onClick: () => void }).onClick();

    const modalHtml = renderToStaticMarkup(<MusicVideoModal />);
    expect(modalHtml).toContain('<dialog');
    expect(modalHtml).toContain('closedby="any"');
    expect(modalHtml).toContain('<iframe');
    expect(modalHtml).toContain('src="https://www.youtube.com/embed/MV_3Dpw-BRY?autoplay=1&amp;playsinline=1&amp;rel=0"');
    expect(modalHtml).toContain('Официальный клип · YouTube');
    expect(modalHtml).toContain('Открыть на YouTube');
    expect(modalHtml).toContain('Закрыть клип');
    expect(modalHtml).not.toContain('<video');
    expect(modalHtml).not.toContain('HD 720p');
    expect(modalHtml).not.toContain('Подготавливаем');

    // Interactive desktop modal checks moved to top-level describe('MusicVideoModal YouTube domain & Windows external links')
    // to keep function SLOC within CS-01 limits.
    openMusicVideo({
      track_id: 42,
      title: 'Unknown Song',
      artist: 'Unknown Artist',
      preloaded: makeMusicVideo(),
    });
    const notFoundHtml = renderToStaticMarkup(<MusicVideoModal />);
    expect(notFoundHtml).toContain('Официальный клип для «Unknown Song» не найден');
    expect(notFoundHtml).toContain('Найти на YouTube');
  });

  it('on Mobile with preloaded clip: pauses and launches native YouTube app on iOS or web URL without opening dialog', () => {
    state.desktop = false;
    state.musicVideo = makeMusicVideo({
      found: true,
      youtube_id: 'MV_3Dpw-BRY',
      youtube_url: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
      title: 'Kavinsky - Nightcall',
      app_url: 'youtube://www.youtube.com/watch?v=MV_3Dpw-BRY',
    });

    // Native iOS: launches youtube:// with https:// fallbackUrl
    state.nativeIos = true;
    const iosCard = renderWithHarness(() => (
      <MusicVideoCard track={SAMPLE_TRACK} libraryId={42} songId="nd-42" cardStyle="solid" unified={false} />
    ));
    const [iosBtn] = findElements(iosCard, (el) => el.type === 'button');
    (iosBtn.props as { onClick: () => void }).onClick();

    expect(state.pause).toHaveBeenCalledTimes(1);
    expect(state.postIosCommand).toHaveBeenCalledWith('openExternal', {
      url: 'youtube://www.youtube.com/watch?v=MV_3Dpw-BRY',
      fallbackUrl: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
    });
    expect(renderToStaticMarkup(<MusicVideoModal />)).toBe('');

    // Mobile web browser: calls window.open directly on user tap without opening dialog
    resetHarness();
    state.nativeIos = false;
    state.pause.mockReset();
    state.postIosCommand.mockReset();
    const webCard = renderWithHarness(() => (
      <MusicVideoCard track={SAMPLE_TRACK} libraryId={42} songId="nd-42" cardStyle="solid" unified={false} />
    ));
    const [webBtn] = findElements(webCard, (el) => el.type === 'button');
    (webBtn.props as { onClick: () => void }).onClick();

    expect(state.pause).toHaveBeenCalledTimes(1);
    expect(state.windowOpen).toHaveBeenCalledWith(
      'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
      '_blank',
      'noopener,noreferrer',
    );
    expect(renderToStaticMarkup(<MusicVideoModal />)).toBe('');
  });

  it('on Mobile without preloaded (TrackMenu flow): mobile web renders 16:9 CTA, native iOS auto-launches and closes', () => {
    state.desktop = false;
    state.nativeIos = false;
    state.musicVideo = makeMusicVideo({
      found: true,
      youtube_id: 'MV_3Dpw-BRY',
      youtube_url: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
      title: 'Kavinsky - Nightcall',
      thumbnail_url: '/api/video/thumb/MV_3Dpw-BRY',
      direct_thumbnail_url: 'https://img.youtube.com/vi/MV_3Dpw-BRY/hqdefault.jpg',
    });

    openMusicVideo({ track_id: 42, title: 'Nightcall', artist: 'Kavinsky' });
    const webModalHtml = renderToStaticMarkup(<MusicVideoModal />);
    expect(webModalHtml).toContain('Открыть в YouTube');
    expect(webModalHtml).toContain('/api/video/thumb/MV_3Dpw-BRY');
    expect(webModalHtml).not.toContain('<iframe');

    // Mobile web thumbnail cascade + CTA click
    const renderWebModal = () => renderWithHarness(() => <MusicVideoModal />);
    let webModalTree = renderWebModal();
    let webImgs = findElements(webModalTree, (el) => el.type === 'img');
    expect(webImgs).toHaveLength(1);
    expect((webImgs[0].props as { src: string }).src).toBe('/api/video/thumb/MV_3Dpw-BRY');
    (webImgs[0].props as { onError: () => void }).onError();
    webModalTree = renderWebModal();
    webImgs = findElements(webModalTree, (el) => el.type === 'img');
    expect(webImgs).toHaveLength(1);
    expect((webImgs[0].props as { src: string }).src).toBe('https://img.youtube.com/vi/MV_3Dpw-BRY/hqdefault.jpg');
    (webImgs[0].props as { onError: () => void }).onError();
    webModalTree = renderWebModal();
    expect(findElements(webModalTree, (el) => el.type === 'img')).toHaveLength(0);

    const openBtn = findElements(
      webModalTree,
      (el) => el.type === 'button' && JSON.stringify(el.props).includes('Открыть в YouTube'),
    )[0];
    expect(openBtn).toBeDefined();
    (openBtn.props as { onClick: () => void }).onClick();
    expect(state.windowOpen).toHaveBeenCalledWith(
      'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
      '_blank',
      'noopener,noreferrer',
    );

    // Native iOS auto-launches via useEffect and closes modal state
    resetHarness();
    state.nativeIos = true;
    state.postIosCommand.mockReset();
    state.postIosCommand.mockImplementation(() => true);
    renderWithHarness(() => <MusicVideoModal />);
    expect(state.postIosCommand).toHaveBeenCalledWith('openExternal', {
      url: 'youtube://www.youtube.com/watch?v=MV_3Dpw-BRY',
      fallbackUrl: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
    });
    expect(renderToStaticMarkup(<MusicVideoModal />)).toBe('');
  });

  it('cascades MusicVideoCard thumbnail from /api/video/thumb/{id} to direct_thumbnail_url and hides img if both fail', () => {
    state.musicVideo = makeMusicVideo({
      found: true,
      youtube_id: 'MV_3Dpw-BRY',
      thumbnail_url: '/api/video/thumb/MV_3Dpw-BRY',
      direct_thumbnail_url: 'https://img.youtube.com/vi/MV_3Dpw-BRY/hqdefault.jpg',
    });

    const renderCard = () =>
      renderWithHarness(() => (
        <MusicVideoCard track={SAMPLE_TRACK} libraryId={42} songId="nd-42" cardStyle="solid" unified={true} />
      ));

    let tree = renderCard();
    let imgs = findElements(tree, (el) => el.type === 'img');
    expect(imgs).toHaveLength(1);
    expect((imgs[0].props as { src: string; referrerPolicy?: string }).src).toBe('/api/video/thumb/MV_3Dpw-BRY');
    expect((imgs[0].props as { referrerPolicy?: string }).referrerPolicy).toBe('no-referrer');

    // Primary fails -> switches to direct_thumbnail_url
    (imgs[0].props as { onError: () => void }).onError();
    tree = renderCard();
    imgs = findElements(tree, (el) => el.type === 'img');
    expect(imgs).toHaveLength(1);
    expect((imgs[0].props as { src: string }).src).toBe('https://img.youtube.com/vi/MV_3Dpw-BRY/hqdefault.jpg');

    // Fallback also fails -> hides <img> cleanly
    (imgs[0].props as { onError: () => void }).onError();
    tree = renderCard();
    imgs = findElements(tree, (el) => el.type === 'img');
    expect(imgs).toHaveLength(0);
  });

  it('detects backdrop clicks outside dialog rect and validates URLs', () => {
    const rect = { left: 100, right: 500, top: 80, bottom: 400 };
    expect(isPointerOutsideRect(250, 200, rect)).toBe(false);
    expect(isPointerOutsideRect(99, 200, rect)).toBe(true);
    expect(isPointerOutsideRect(501, 200, rect)).toBe(true);
    expect(isPointerOutsideRect(250, 79, rect)).toBe(true);
    expect(isPointerOutsideRect(250, 401, rect)).toBe(true);

    expect(youtubeSearchUrl('Kavinsky', 'Nightcall')).toBe(
      'https://www.youtube.com/results?search_query=Kavinsky%20Nightcall%20official%20music%20video',
    );

    expect(isSafeHttpUrl('https://www.youtube.com/watch?v=MV_3Dpw-BRY')).toBe(true);
    expect(isSafeHttpUrl('http://genius.com/song')).toBe(true);
    expect(isSafeHttpUrl('javascript:alert(1)')).toBe(false);
    expect(isSafeHttpUrl('file:///etc/passwd')).toBe(false);
    expect(isSafeHttpUrl('data:text/html,<script>alert(1)</script>')).toBe(false);
    expect(isSafeHttpUrl('not a valid url')).toBe(false);
    expect(isSafeHttpUrl('')).toBe(false);
    expect(isSafeHttpUrl(null)).toBe(false);
    expect(isSafeHttpUrl(undefined)).toBe(false);

    expect(isSafeYoutubeAppUrl('youtube://www.youtube.com/watch?v=MV_3Dpw-BRY')).toBe(true);
    expect(isSafeYoutubeAppUrl('youtube://watch?v=MV_3Dpw-BRY')).toBe(true);
    expect(isSafeYoutubeAppUrl('youtube://evil.example/watch?v=MV_3Dpw-BRY')).toBe(false);
    expect(isSafeYoutubeAppUrl('https://www.youtube.com/watch?v=MV_3Dpw-BRY')).toBe(false);
    expect(isSafeYoutubeAppUrl(null)).toBe(false);

    expect(isValidYoutubeId('MV_3Dpw-BRY')).toBe(true);
    expect(isValidYoutubeId('short')).toBe(false);
    expect(isValidYoutubeId('MV_3Dpw-BRY/../../x')).toBe(false);
    expect(isValidYoutubeId(null)).toBe(false);

    expect(isSafeYoutubeEmbedUrl('https://www.youtube-nocookie.com/embed/MV_3Dpw-BRY?autoplay=1')).toBe(true);
    expect(isSafeYoutubeEmbedUrl('https://www.youtube.com/embed/MV_3Dpw-BRY')).toBe(true);
    expect(isSafeYoutubeEmbedUrl('http://www.youtube-nocookie.com/embed/MV_3Dpw-BRY')).toBe(false);
    expect(isSafeYoutubeEmbedUrl('https://www.youtube-nocookie.com.evil.com/embed/MV_3Dpw-BRY')).toBe(false);
    expect(isSafeYoutubeEmbedUrl('https://www.youtube-nocookie.com/watch?v=MV_3Dpw-BRY')).toBe(false);
    expect(isSafeYoutubeEmbedUrl('javascript:alert(1)')).toBe(false);
    expect(isSafeYoutubeEmbedUrl(null)).toBe(false);
  });
});

describe('Double Cover Cascade (Сервер ↔ Устройство)', () => {
  beforeEach(() => {
    resetHarness();
    state.online = true;
    state.reachEpoch = 0;
    state.keptImage = undefined;
  });

  it('rewrites ytimg.com thumbnail URLs to img.youtube.com and proxies expanded CDNs', () => {
    expect(rewriteYoutubeImageUrl('https://i.ytimg.com/vi/6ObvFPLk8eI/hqdefault.jpg')).toBe(
      'https://img.youtube.com/vi/6ObvFPLk8eI/hqdefault.jpg',
    );
    expect(rewriteYoutubeImageUrl('https://i.ytimg.com/vi_webp/6ObvFPLk8eI/maxresdefault.webp')).toBe(
      'https://img.youtube.com/vi_webp/6ObvFPLk8eI/maxresdefault.webp',
    );
    expect(rewriteYoutubeImageUrl('https://i.scdn.co/image/abc')).toBe('https://i.scdn.co/image/abc');
    expect(directImageFallback('https://i.ytimg.com/vi/6ObvFPLk8eI/hqdefault.jpg')).toBe(
      'https://img.youtube.com/vi/6ObvFPLk8eI/hqdefault.jpg',
    );
    expect(directImageFallback('/api/local/cover.jpg')).toBeNull();
    expect(imageUrl('https://img.youtube.com/vi/6ObvFPLk8eI/hqdefault.jpg')).toBe(
      '/api/covers?url=https%3A%2F%2Fimg.youtube.com%2Fvi%2F6ObvFPLk8eI%2Fhqdefault.jpg',
    );
    expect(imageUrl('https://coverartarchive.org/release/123/front')).toBe(
      '/api/covers?url=https%3A%2F%2Fcoverartarchive.org%2Frelease%2F123%2Ffront',
    );
  });

  it('cascades <Cover /> from /api/covers to direct CDN URL and then to vector fallback Icon', () => {
    const src = 'https://i.ytimg.com/vi/6ObvFPLk8eI/hqdefault.jpg';
    const renderCover = () => renderWithHarness(() => <Cover src={src} size={48} alt="Cover" />);

    let tree = renderCover();
    let imgs = findElements(tree, (el) => el.type === 'img');
    expect(imgs).toHaveLength(1);
    expect((imgs[0].props as { src: string }).src).toBe(
      '/api/covers?url=https%3A%2F%2Fi.ytimg.com%2Fvi%2F6ObvFPLk8eI%2Fhqdefault.jpg',
    );

    // Hub cover proxy fails -> device tries rewritten direct CDN URL with no-referrer
    (imgs[0].props as { onError: () => void }).onError();
    tree = renderCover();
    imgs = findElements(tree, (el) => el.type === 'img');
    expect(imgs).toHaveLength(1);
    expect((imgs[0].props as { src: string; referrerPolicy?: string }).src).toBe(
      'https://img.youtube.com/vi/6ObvFPLk8eI/hqdefault.jpg',
    );
    expect((imgs[0].props as { referrerPolicy?: string }).referrerPolicy).toBe('no-referrer');

    // Direct CDN also fails -> renders clean vector fallback box without <img>
    (imgs[0].props as { onError: () => void }).onError();
    tree = renderCover();
    imgs = findElements(tree, (el) => el.type === 'img');
    expect(imgs).toHaveLength(0);
    const fallbacks = findElements(tree, (el) => el.type === 'div' && (el.props as { role?: string }).role === 'img');
    expect(fallbacks).toHaveLength(1);
  });

  it('uses direct CDN URL directly when Hub is unreachable and cover is not kept in OPFS', () => {
    state.online = false;
    const tree = renderWithHarness(() => (
      <Cover src="https://i.ytimg.com/vi/6ObvFPLk8eI/hqdefault.jpg" size={48} />
    ));
    const imgs = findElements(tree, (el) => el.type === 'img');
    expect(imgs).toHaveLength(1);
    expect((imgs[0].props as { src: string }).src).toBe('https://img.youtube.com/vi/6ObvFPLk8eI/hqdefault.jpg');
  });

  it('cascades from broken/revoked OPFS kept URL to hubSrc, directSrc, and then vector fallback', () => {
    state.online = true;
    state.keptImage = 'blob:https://music.example/revoked-cover';
    const src = 'https://i.ytimg.com/vi/6ObvFPLk8eI/hqdefault.jpg';
    const renderCover = () => renderWithHarness(() => <Cover src={src} size={48} alt="Cover" />);

    let tree = renderCover();
    let imgs = findElements(tree, (el) => el.type === 'img');
    expect(imgs).toHaveLength(1);
    expect((imgs[0].props as { src: string }).src).toBe('blob:https://music.example/revoked-cover');

    // Local blob fails -> cascades to hubSrc
    (imgs[0].props as { onError: () => void }).onError();
    tree = renderCover();
    imgs = findElements(tree, (el) => el.type === 'img');
    expect(imgs).toHaveLength(1);
    expect((imgs[0].props as { src: string }).src).toBe(
      '/api/covers?url=https%3A%2F%2Fi.ytimg.com%2Fvi%2F6ObvFPLk8eI%2Fhqdefault.jpg',
    );

    // Hub proxy fails -> cascades to directSrc
    (imgs[0].props as { onError: () => void }).onError();
    tree = renderCover();
    imgs = findElements(tree, (el) => el.type === 'img');
    expect(imgs).toHaveLength(1);
    expect((imgs[0].props as { src: string }).src).toBe('https://img.youtube.com/vi/6ObvFPLk8eI/hqdefault.jpg');

    // Direct CDN fails -> vector fallback
    (imgs[0].props as { onError: () => void }).onError();
    tree = renderCover();
    expect(findElements(tree, (el) => el.type === 'img')).toHaveLength(0);
    expect(
      findElements(tree, (el) => el.type === 'div' && (el.props as { role?: string }).role === 'img'),
    ).toHaveLength(1);
  });
});

describe('iOS native pause & resume fast-paths', () => {
  it('skips fadeInOnPlaying volume=0 ramp on native iOS soft resume', () => {
    state.nativeIos = true;
    vi.stubGlobal('window', { setInterval: vi.fn(), clearInterval: vi.fn() });
    vi.stubGlobal('document', { hidden: false });
    const fakeAudio = {
      paused: true,
      readyState: 4,
      currentTime: 10,
      duration: 180,
      playbackRate: 1,
      volume: 1,
      play: vi.fn(async () => {}),
      pause: vi.fn(),
    };
    Reflect.set(rt, 'audio', fakeAudio);
    setState({ track: SAMPLE_TRACK, phase: 'paused', volume: 1, duration: 180 });
    try {
      playAudio(rt.audio!, true);
      expect(fakeAudio.volume).toBe(1);
      expect(fakeAudio.play).toHaveBeenCalledTimes(1);
    } finally {
      cancelFade(true);
      rt.audio = null;
    }
  });
  it('calls hardPause immediately on native iOS without 180ms fade interval', () => {
    state.nativeIos = true;
    const setIntervalSpy = vi.fn();
    vi.stubGlobal('window', { setInterval: setIntervalSpy, clearInterval: vi.fn() });
    vi.stubGlobal('document', { hidden: false });
    vi.stubGlobal('HTMLMediaElement', { HAVE_FUTURE_DATA: 3 });
    const pauseMock = vi.fn(function (this: { paused: boolean }) {
      this.paused = true;
    });
    const fakeAudio = {
      paused: false,
      readyState: 4,
      currentTime: 10,
      duration: 180,
      playbackRate: 1,
      volume: 1,
      pause: pauseMock,
    };
    Reflect.set(rt, 'audio', fakeAudio);
    setState({ track: SAMPLE_TRACK, phase: 'playing', duration: 180 });
    try {
      pauseAudio(rt.audio!);
      expect(pauseMock).toHaveBeenCalledTimes(1);
      expect(fakeAudio.paused).toBe(true);
      expect(setIntervalSpy).not.toHaveBeenCalled();
    } finally {
      cancelFade();
      rt.audio = null;
    }
  });
});

describe('taste exclusions helpers', () => {
  const sampleData: TasteExclusionsOut = {
    playlist_ids: [7, 19],
    track_ids: [42],
    refs: ['ym:999'],
    nd_song_ids: ['nd-77'],
    items: [],
  };

  beforeEach(() => {
    state.setTrackExcluded.mockReset();
    state.setPlaylistExcluded.mockReset();
    state.toast.mockReset();
    state.toastError.mockReset();
    state.setQueryData.mockReset();
    state.invalidateQueries.mockReset();
  });

  it('checks track and playlist exclusion across all identifier types', () => {
    expect(isTrackExcludedFromTaste(null, { track_id: 42 })).toBe(false);
    expect(isTrackExcludedFromTaste(sampleData, { track_id: 42 })).toBe(true);
    expect(isTrackExcludedFromTaste(sampleData, { ref: 'ym:999' })).toBe(true);
    expect(isTrackExcludedFromTaste(sampleData, { nd_song_id: 'nd-77' })).toBe(true);
    expect(isTrackExcludedFromTaste(sampleData, { track_id: 10, ref: 'ym:10', nd_song_id: 'nd-10' })).toBe(false);

    expect(isPlaylistExcludedFromTaste(null, 7)).toBe(false);
    expect(isPlaylistExcludedFromTaste(sampleData, null)).toBe(false);
    expect(isPlaylistExcludedFromTaste(sampleData, 7)).toBe(true);
    expect(isPlaylistExcludedFromTaste(sampleData, 8)).toBe(false);
  });

  it('updates cache, invalidates taste queries, and shows Russian toast on toggle', async () => {
    state.setTrackExcluded.mockResolvedValueOnce(sampleData);
    const res = await toggleTrackTasteExclusion({ track_id: 42, title: 'Nightcall' }, true);
    expect(res).toEqual(sampleData);
    expect(state.setTrackExcluded).toHaveBeenCalledWith({ track_id: 42, title: 'Nightcall', excluded: true });
    expect(state.setQueryData).toHaveBeenCalled();
    expect(state.invalidateQueries).toHaveBeenCalledTimes(3);
    expect(state.toast).toHaveBeenCalledWith(
      'Трек не учитывается во вкусе и статистике',
      'success',
      undefined,
      false,
      { icon: 'eyeOff' },
    );

    state.setPlaylistExcluded.mockResolvedValueOnce(sampleData);
    await togglePlaylistTasteExclusion(7, false);
    expect(state.setPlaylistExcluded).toHaveBeenCalledWith(7, false);
    expect(state.toast).toHaveBeenCalledWith(
      'Плейлист снова учитывается во вкусе',
      'success',
      undefined,
      false,
      { icon: 'check' },
    );

    const boom = new Error('network down');
    state.setPlaylistExcluded.mockRejectedValueOnce(boom);
    expect(await togglePlaylistTasteExclusion(7, true)).toBeNull();
    expect(state.toastError).toHaveBeenCalledWith(boom);
  });
});

describe('MusicVideoModal YouTube domain & Windows external links', () => {
  beforeEach(() => {
    resetHarness();
    state.online = true;
    state.reachEpoch = 0;
    state.desktop = true;
    state.nativeIos = false;
    state.keptImage = undefined;
    state.musicVideo = makeMusicVideo({
      found: true,
      youtube_id: 'MV_3Dpw-BRY',
      youtube_url: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
      title: 'Kavinsky - Nightcall',
      channel: 'Kavinsky',
      duration_s: 254,
      thumbnail_url: '/api/video/thumb/MV_3Dpw-BRY',
      direct_thumbnail_url: 'https://img.youtube.com/vi/MV_3Dpw-BRY/hqdefault.jpg',
      embed_url: 'https://www.youtube-nocookie.com/embed/MV_3Dpw-BRY?autoplay=1&playsinline=1&rel=0',
      app_url: 'youtube://www.youtube.com/watch?v=MV_3Dpw-BRY',
    });
    state.musicVideoLoading = false;
    state.musicVideoError = undefined;
    state.pause.mockReset();
    state.postIosCommand.mockReset();
    state.postIosCommand.mockImplementation(() => state.nativeIos);
    state.windowOpen.mockReset();
    closeMusicVideo();
  });

  it('keeps outer slow-loading overlay pointer-events-none with pointer-events-auto helper card and supports both footer buttons', () => {
    const windowsSend = vi.fn(async () => ({ ok: true }));
    vi.stubGlobal('window', {
      open: state.windowOpen,
      location: { origin: 'https://music.example.test' },
      HomeMusicWindows: {
        versionName: '1.0.0',
        versionCode: 1,
        serverUrl: 'https://music.example.test',
        send: windowsSend,
      },
    });
    openMusicVideo({
      track_id: 42,
      title: 'Nightcall',
      artist: 'Kavinsky',
      preloaded: state.musicVideo,
    });

    vi.useFakeTimers();
    try {
      let modalTree = renderWithHarness(() => <MusicVideoModal />);
      let iframes = findElements(modalTree, (el) => el.type === 'iframe');
      expect(iframes).toHaveLength(1);
      expect((iframes[0].props as { src: string }).src).toBe(
        'https://www.youtube.com/embed/MV_3Dpw-BRY?autoplay=1&playsinline=1&rel=0&origin=https%3A%2F%2Fmusic.example.test',
      );
      expect(findElements(modalTree, (el) => el.type === 'img')).toHaveLength(1);

      vi.advanceTimersByTime(7000);
      modalTree = renderWithHarness(() => <MusicVideoModal />);
      const outerOverlay = findElements(
        modalTree,
        (el) =>
          el.type === 'div' &&
          typeof (el.props as { className?: string }).className === 'string' &&
          (el.props as { className: string }).className.includes('pointer-events-none') &&
          (el.props as { className: string }).className.includes('inset-0'),
      );
      expect(outerOverlay).toHaveLength(1);
      const helperCard = findElements(
        modalTree,
        (el) =>
          el.type === 'div' &&
          typeof (el.props as { className?: string }).className === 'string' &&
          (el.props as { className: string }).className.includes('pointer-events-auto') &&
          (el.props as { className: string }).className.includes('bg-black/85'),
      );
      expect(helperCard).toHaveLength(1);
      expect(JSON.stringify(modalTree)).toContain('Клип долго загружается с YouTube');

      const footerLeftBtn = findElements(
        modalTree,
        (el) => el.type === 'button' && JSON.stringify(el.props).includes('Официальный клип · YouTube'),
      )[0];
      const footerRightBtn = findElements(
        modalTree,
        (el) => el.type === 'button' && JSON.stringify(el.props).includes('ServiceBadge') === false &&
          JSON.stringify(el.props).includes('Открыть на YouTube') &&
          typeof (el.props as { className?: string }).className === 'string' &&
          (el.props as { className: string }).className.includes('bg-raised'),
      )[0];
      expect(footerLeftBtn).toBeDefined();
      expect(footerRightBtn).toBeDefined();

      (footerLeftBtn.props as { onClick: () => void }).onClick();
      (footerRightBtn.props as { onClick: () => void }).onClick();
      expect(windowsSend).toHaveBeenCalledTimes(2);
      expect(windowsSend).toHaveBeenNthCalledWith(1, 'openExternal', {
        url: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
      });
      expect(windowsSend).toHaveBeenNthCalledWith(2, 'openExternal', {
        url: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
      });
      expect(state.windowOpen).not.toHaveBeenCalled();

      iframes = findElements(modalTree, (el) => el.type === 'iframe');
      (iframes[0].props as { onLoad: () => void }).onLoad();
      modalTree = renderWithHarness(() => <MusicVideoModal />);
      expect(findElements(modalTree, (el) => el.type === 'img')).toHaveLength(0);
      expect(JSON.stringify(modalTree)).not.toContain('Клип долго загружается с YouTube');
    } finally {
      vi.useRealTimers();
    }
  });

  it('canonicalizes embed URLs from scratch, strips untrusted parts, and routes openExternalUrl through Windows bridge', () => {
    vi.stubGlobal('window', {
      open: state.windowOpen,
      location: { origin: 'https://music.example.test' },
    });
    expect(
      resolveYoutubeEmbedUrl('abc12345678', 'https://www.youtube-nocookie.com/embed/abc12345678?autoplay=0&start=42&evil=1#frag'),
    ).toBe('https://www.youtube.com/embed/abc12345678?autoplay=1&playsinline=1&rel=0&start=42&origin=https%3A%2F%2Fmusic.example.test');
    expect(
      resolveYoutubeEmbedUrl('abc12345678', 'https://user:pass@www.youtube-nocookie.com:8443/embed/abc12345678?start=99#x'),
    ).toBe('https://www.youtube.com/embed/abc12345678?autoplay=1&playsinline=1&rel=0&origin=https%3A%2F%2Fmusic.example.test');
    expect(
      resolveYoutubeEmbedUrl('bad-id', 'https://www.youtube-nocookie.com/embed/abc12345678?start=15'),
    ).toBe('https://www.youtube.com/embed/abc12345678?autoplay=1&playsinline=1&rel=0&start=15&origin=https%3A%2F%2Fmusic.example.test');
    expect(resolveYoutubeEmbedUrl('bad-id', 'https://evil.example/embed/abc12345678')).toBe('about:blank');

    expect(isSafeYoutubeEmbedUrl('https://www.youtube.com:8443/embed/MV_3Dpw-BRY')).toBe(false);
    expect(isSafeYoutubeEmbedUrl('https://user:pass@www.youtube.com/embed/MV_3Dpw-BRY')).toBe(false);

    const windowsSend = vi.fn(async () => ({ ok: true }));
    vi.stubGlobal('window', {
      open: state.windowOpen,
      HomeMusicWindows: {
        versionName: '1.0.0',
        versionCode: 1,
        serverUrl: 'https://music.example.test',
        send: windowsSend,
      },
    });
    openExternalUrl('https://www.youtube.com/watch?v=abc12345678');
    expect(windowsSend).toHaveBeenCalledWith('openExternal', {
      url: 'https://www.youtube.com/watch?v=abc12345678',
    });
    expect(state.windowOpen).not.toHaveBeenCalled();
  });
});

describe('translation provider badges', () => {
  it('exposes Amalgama-Lab and Литературный перевод labels', () => {
    expect(serviceName('amalgama')).toBe('Amalgama-Lab');
    expect(serviceName('llm_human')).toBe('Литературный перевод');
    expect(renderToStaticMarkup(<ServiceBadge service="amalgama" />)).toContain('Amalgama-Lab');
    expect(renderToStaticMarkup(<ServiceBadge service="llm_human" />)).toContain('Литературный перевод');
  });
});
