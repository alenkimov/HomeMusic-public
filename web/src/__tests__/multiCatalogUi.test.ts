import { createElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { CatalogArtist, ForYouOut, TrackOut, UploadOut } from '../api/types';
import type { MenuEntry, MenuItemSpec } from '../components/ContextMenu';

const mockedQueryData = vi.hoisted(() => {
  const storage = new Map<string, string>();
  const storageStub = {
    get length() {
      return storage.size;
    },
    getItem: (k: string) => storage.get(k) ?? null,
    setItem: (k: string, v: string) => {
      storage.set(k, String(v));
    },
    removeItem: (k: string) => {
      storage.delete(k);
    },
    clear: () => {
      storage.clear();
    },
    key: (i: number) => [...storage.keys()][i] ?? null,
  };
  vi.stubGlobal('localStorage', storageStub);
  vi.stubGlobal('sessionStorage', storageStub);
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
        setProperty: vi.fn(),
        removeProperty: vi.fn(),
        getPropertyValue: vi.fn(() => ''),
      },
    },
  });
  vi.stubGlobal('window', {
    location: { hash: '#/home', origin: 'https://music.example.test', pathname: '/' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    visualViewport: { height: 800, addEventListener: vi.fn(), removeEventListener: vi.fn() },
    innerHeight: 800,
    setTimeout,
    clearTimeout,
    setInterval: vi.fn(() => 1),
    clearInterval: vi.fn(),
  });
  return {
    tracks: [] as TrackOut[],
    forYou: null as ForYouOut | null,
  };
});

vi.mock('react-dom', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-dom')>();
  return {
    ...actual,
    createPortal: (node: ReactNode) => node,
  };
});

vi.mock('../lib/session', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/session')>();
  return {
    ...actual,
    useSession: () => ({
      me: {
        is_admin: false,
        role: 'moderator',
        artist_map: true,
        permissions: ['edit_artwork', 'edit_metadata'],
      },
    }),
  };
});

vi.mock('../lib/versionLabels', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/versionLabels')>();
  return {
    ...actual,
    useVersionLabel: () => null,
  };
});

vi.mock('../lib/reach', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/reach')>();
  return {
    ...actual,
    useHubReachable: () => true,
  };
});

vi.mock('../lib/query', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/query')>();
  return {
    ...actual,
    useHubQuery: ({ queryKey }: { queryKey: readonly unknown[] }) => {
      if (queryKey[0] === 'forYou') {
        return { data: mockedQueryData.forYou, loading: false, error: null, reload: vi.fn() };
      }
      if (queryKey[0] === 'search') {
        return { data: mockedQueryData.tracks, loading: false, error: null, reload: vi.fn() };
      }
      return { data: undefined, loading: false, error: null, reload: vi.fn() };
    },
  };
});

vi.mock('../lib/listen', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/listen')>();
  return {
    ...actual,
    listen: vi.fn(),
    next: vi.fn(() => false),
    stopListening: vi.fn(),
    useListen: () => null,
  };
});

vi.mock('../lib/events', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/events')>();
  return {
    ...actual,
    useHubEvent: vi.fn(),
  };
});

vi.mock('../lib/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/hooks')>();
  return {
    ...actual,
    useDebounced: <T,>(v: T) => v,
    useInterval: vi.fn(),
  };
});

vi.mock('../lib/desktop', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/desktop')>();
  return {
    ...actual,
    useDesktop: () => true,
  };
});

vi.mock('../lib/appearance', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/appearance')>();
  return {
    ...actual,
    useFilterBarStyle: () => 'ribbon',
  };
});

vi.mock('../lib/tagFilterStore', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/tagFilterStore')>();
  return {
    ...actual,
    useSavedTagFilter: () => [{ include: [], exclude: [] }, vi.fn()],
  };
});

vi.mock('../lib/listSort', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/listSort')>();
  return {
    ...actual,
    useListSort: () => ['default', vi.fn()],
  };
});

vi.mock('../lib/stats', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/stats')>();
  return {
    ...actual,
    usePlayCounts: () => ({}),
  };
});

vi.mock('../lib/tags', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/tags')>();
  return {
    ...actual,
    useTags: () => ({ map: {}, byId: new Map() }),
  };
});

vi.mock('../lib/dislikes', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/dislikes')>();
  return {
    ...actual,
    useDisliked: () => false,
  };
});

vi.mock('../lib/stars', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/stars')>();
  return {
    ...actual,
    useLiked: () => false,
  };
});

vi.mock('../lib/tasteExclusions', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/tasteExclusions')>();
  return {
    ...actual,
    useTasteExclusions: () => ({ data: undefined }),
  };
});

vi.mock('../lib/tidyMarks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/tidyMarks')>();
  return {
    ...actual,
    useTidyMarks: () => [],
  };
});

vi.mock('../lib/equalizer', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/equalizer')>();
  return {
    ...actual,
    useEqualizer: () => ({ enabled: false }),
  };
});

vi.mock('../lib/shareTrack', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/shareTrack')>();
  return {
    ...actual,
    prefetchTrackLinks: vi.fn(),
  };
});

vi.mock('../lib/wave', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/wave')>();
  return {
    ...actual,
    artistSeed: () => null,
    trackSeed: () => null,
  };
});

vi.mock('../components/ListSearch', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../components/ListSearch')>();
  return {
    ...actual,
    useListSearch: () => ({
      q: '',
      open: false,
      alone: false,
      found: null,
      dismiss: vi.fn(),
    }),
  };
});

vi.mock('../pages/MediaLibrary', () => ({
  SongList: () => null,
  useShown: () => null,
}));

vi.mock('../components/MenuDestination', () => ({
  useMenuDestination: () => ({}),
}));

vi.mock('../components/ContextMenu', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../components/ContextMenu')>();
  const collectLabels = (entries: readonly MenuEntry[]): string[] => {
    const labels: string[] = [];
    for (const entry of entries) {
      if (!entry || entry === 'sep') continue;
      const item: MenuItemSpec = entry;
      labels.push(item.label);
      if (item.children) {
        labels.push(...collectLabels(item.children));
      }
    }
    return labels;
  };
  return {
    ...actual,
    ContextMenu: ({ entries }: { entries: MenuEntry[] }) =>
      createElement(
        'div',
        { 'data-testid': 'context-menu' },
        collectLabels(entries).map((label, index) => createElement('span', { key: `${index}:${label}` }, label)),
      ),
  };
});

function makeTrack(ref: string, title: string): TrackOut {
  const [prefix, id = ref] = ref.split(':');
  const source: TrackOut['source'] =
    prefix === 'sp' || prefix === 'am' || prefix === 'ym' || prefix === 'mb' || prefix === 'dz' || prefix === 'nd' || prefix === 'file'
      ? prefix
      : 'file';
  return {
    ref,
    source,
    id,
    title,
    alternate_titles: [],
    artist: 'Исполнитель',
    artists: ['Исполнитель'],
    artist_refs: [`${prefix}:artist-1`],
    credits_complete: false,
    artist_ref: `${prefix}:artist-1`,
    album_ref: null,
    album_title: 'Альбом',
    album_artist: null,
    duration_s: 180,
    track_no: 1,
    disc_no: 1,
    isrc: null,
    explicit: false,
    release_date: null,
    cover_url: null,
    cover_small_url: null,
    preview_url: null,
    rank: null,
    spotify_id: null,
    spotify_plays: null,
    corrections: [],
    verified_audio_ref: null,
    album_bonus: false,
    owned: false,
    versions: 0,
    file: null,
    library_track_id: null,
    release_id: null,
    hub_artist_id: null,
    hub_artist_ids: [],
    nd_song_id: null,
    downloading: false,
    unknown: false,
    unavailable: false,
    added_at: null,
  };
}

function makeArtist(ref: string): CatalogArtist {
  const [prefix, id = ref] = ref.split(':');
  const source: CatalogArtist['source'] =
    prefix === 'sp' || prefix === 'am' || prefix === 'ym' || prefix === 'mb' || prefix === 'dz' || prefix === 'nd' || prefix === 'file'
      ? prefix
      : 'file';
  return {
    ref,
    source,
    id,
    name: 'Тестовый артист',
    hub_artist_id: null,
    picture_url: null,
    picture_small_url: null,
    nb_albums: null,
    nb_fans: null,
    monthly_listeners: null,
    banner_url: null,
  };
}

const sampleUpload: UploadOut = {
  id: 1,
  orig_name: 'track.flac',
  size: 1024,
  status: 'ready',
  tags: {
    title: 'Трек',
    artist: 'Артист',
    artists: ['Артист'],
    album: null,
    album_artist: null,
    track_no: null,
    disc_no: null,
    year: null,
    genre: null,
    duration_s: 180,
    has_cover: false,
    cover_info: null,
  },
  error: null,
  created_at: '2026-01-01T00:00:00Z',
  artists: ['Артист'],
  codec: 'flac',
  bitrate_kbps: 1000,
  twin: null,
  match: null,
  weak: false,
  title: 'Трек',
  artist: 'Артист',
  single: false,
  duration_s: 180,
};

describe('Multi-catalog UI ref support and «Открытия недели» copy', () => {
  beforeEach(() => {
    mockedQueryData.tracks = [];
    mockedQueryData.forYou = null;
  });

  it('renders the updated playlist-similarity copy on the empty «Открытия недели» page', async () => {
    const { ForYouPage } = await import('../pages/ForYou');
    mockedQueryData.forYou = {
      kind: 'weekly',
      title: 'Открытия недели',
      context: 'weekly',
      tracks: [],
      note: null,
      refresh_s: null,
      plays: null,
      plays_label: null,
      mix: null,
      weekly: { building: false, issue: null, week: null, issues: [], latest: true },
    };

    const html = renderToStaticMarkup(createElement(ForYouPage, { kind: 'weekly' }));
    expect(html).toContain(
      'Каждый понедельник здесь появляется 30 треков незнакомых вам исполнителей — из кураторских и пользовательских плейлистов, близких по звучанию к тому, что вы слушаете и добавляете в «Любимое».',
    );
    expect(html).not.toContain('чем менее известен исполнитель, тем выше трек');
  });

  it('shows sp/am/ym/mb/dz catalog tracks in FindRecord while excluding local refs', async () => {
    const { FindRecord } = await import('../pages/UploadModals');
    mockedQueryData.tracks = [
      makeTrack('sp:1', 'Spotify Track'),
      makeTrack('am:2', 'Apple Music Track'),
      makeTrack('ym:3', 'Yandex Track'),
      makeTrack('mb:4', 'MusicBrainz Track'),
      makeTrack('dz:5', 'Deezer Track'),
      makeTrack('nd:6', 'Navidrome Local'),
      makeTrack('lib:7', 'Library Local'),
      makeTrack('file:8', 'File Local'),
    ];

    const html = renderToStaticMarkup(
      createElement(FindRecord, { u: sampleUpload, onClose: vi.fn(), onPick: vi.fn() }),
    );
    expect(html).toContain('Spotify Track');
    expect(html).toContain('Apple Music Track');
    expect(html).toContain('Yandex Track');
    expect(html).toContain('MusicBrainz Track');
    expect(html).toContain('Deezer Track');
    expect(html).not.toContain('Navidrome Local');
    expect(html).not.toContain('Library Local');
    expect(html).not.toContain('File Local');
  });

  it('enables «Карта похожих» in ArtistMenu for sp/am/ym/mb/dz artist refs only', async () => {
    const { ArtistMenu } = await import('../components/EntityMenus');

    for (const ref of ['sp:a1', 'am:a2', 'ym:a3', 'mb:a4', 'dz:a5']) {
      const html = renderToStaticMarkup(
        createElement(ArtistMenu, { artist: makeArtist(ref), at: { x: 0, y: 0 }, onClose: vi.fn() }),
      );
      expect(html, ref).toContain('Карта похожих');
    }

    for (const ref of ['nd:a6', 'lib:7', 'file:8']) {
      const html = renderToStaticMarkup(
        createElement(ArtistMenu, { artist: makeArtist(ref), at: { x: 0, y: 0 }, onClose: vi.fn() }),
      );
      expect(html, ref).not.toContain('Карта похожих');
    }
  });

  it('enables «Карта похожих» for sp/am/ym/mb/dz artist_ref and «Сменить обложку» for sp/am/ym/dz track ref in TrackMenu', async () => {
    const { TrackMenuHost } = await import('../components/TrackMenu');
    const { closeTrackMenu, openTrackMenu } = await import('../lib/trackMenu');

    for (const ref of ['sp:t1', 'am:t2', 'ym:t3', 'dz:t4']) {
      openTrackMenu({
        track: { title: 'Track', artist: 'Artist', ref, artist_ref: `${ref.split(':')[0]}:artist` },
        at: { x: 0, y: 0 },
      });
      const html = renderToStaticMarkup(createElement(TrackMenuHost));
      expect(html, ref).toContain('Карта похожих');
      expect(html, ref).toContain('Сменить обложку');
    }

    openTrackMenu({
      track: { title: 'Track', artist: 'Artist', ref: 'mb:t5', artist_ref: 'mb:artist' },
      at: { x: 0, y: 0 },
    });
    const mbHtml = renderToStaticMarkup(createElement(TrackMenuHost));
    expect(mbHtml).toContain('Карта похожих');
    expect(mbHtml).not.toContain('Сменить обложку');

    for (const ref of ['nd:t6', 'lib:7', 'file:8']) {
      openTrackMenu({
        track: { title: 'Track', artist: 'Artist', ref, artist_ref: ref },
        at: { x: 0, y: 0 },
      });
      const html = renderToStaticMarkup(createElement(TrackMenuHost));
      expect(html, ref).not.toContain('Карта похожих');
      expect(html, ref).not.toContain('Сменить обложку');
    }

    closeTrackMenu();
  });
});
