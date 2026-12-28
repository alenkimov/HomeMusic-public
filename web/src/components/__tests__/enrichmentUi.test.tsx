import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { MusicVideoOut, SongFactsOut, TasteExclusionsOut } from '../../api/types';
import type { ListenTrack } from '../../lib/listenTrack';

const state = vi.hoisted(() => ({
  online: true,
  songFacts: undefined as SongFactsOut | undefined,
  musicVideo: undefined as MusicVideoOut | undefined,
  setTrackExcluded: vi.fn(),
  setPlaylistExcluded: vi.fn(),
  toast: vi.fn(),
  toastError: vi.fn(),
  setQueryData: vi.fn(),
  invalidateQueries: vi.fn(),
  pause: vi.fn(),
}));

vi.mock('../../api/client', () => ({
  api: {
    songFacts: vi.fn(),
    musicVideoInfo: vi.fn(),
    prepareMusicVideo: vi.fn(),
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
  hubFetch: vi.fn(),
  noteAnswer: vi.fn(),
  noteReached: vi.fn(),
  onHubBack: () => () => {},
  suspect: vi.fn(),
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
      return { data: state.musicVideo, error: undefined, loading: false, reload: vi.fn(), setData: vi.fn() };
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
import { closeMusicVideo, isSafeHttpUrl, openMusicVideo } from '../../lib/musicVideo';
import {
  isPlaylistExcludedFromTaste,
  isTrackExcludedFromTaste,
  togglePlaylistTasteExclusion,
  toggleTrackTasteExclusion,
} from '../../lib/tasteExclusions';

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
    stream_url: null,
    ready: false,
    source: null,
    ...overrides,
  };
}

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

describe('MusicVideoCard & MusicVideoModal', () => {
  beforeEach(() => {
    state.online = true;
    state.musicVideo = undefined;
    closeMusicVideo();
  });

  it('renders MusicVideoCard only when an official clip is found', () => {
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
      stream_url: '/api/video/stream/MV_3Dpw-BRY',
      ready: true,
    });

    const html = renderToStaticMarkup(
      <MusicVideoCard track={SAMPLE_TRACK} libraryId={42} songId="nd-42" cardStyle="solid" unified={true} />,
    );
    expect(html).toContain('Официальный клип');
    expect(html).toContain('Kavinsky - Nightcall (Official Video)');
    expect(html).toContain('KavinskyVEVO');
    expect(html).toContain('4:14');
    expect(html).toContain('/api/video/thumb/MV_3Dpw-BRY');
  });

  it('renders ready, preparing, and not-found states in native dialog modal', () => {
    expect(renderToStaticMarkup(<MusicVideoModal />)).toBe('');

    openMusicVideo({
      track_id: 42,
      title: 'Nightcall',
      artist: 'Kavinsky',
      duration_s: 258,
      preloaded: makeMusicVideo({
        found: true,
        youtube_id: 'MV_3Dpw-BRY',
        youtube_url: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
        title: 'Kavinsky - Nightcall',
        channel: 'Kavinsky',
        duration_s: 254,
        thumbnail_url: '/api/video/thumb/MV_3Dpw-BRY',
        stream_url: '/api/video/stream/MV_3Dpw-BRY',
        ready: true,
      }),
    });
    const readyHtml = renderToStaticMarkup(<MusicVideoModal />);
    expect(readyHtml).toContain('<dialog');
    expect(readyHtml).toContain('closedby="any"');
    expect(readyHtml).toContain('<video');
    expect(readyHtml).toContain('/api/video/stream/MV_3Dpw-BRY');
    expect(readyHtml).toContain('Открыть на YouTube');
    expect(readyHtml).toContain('Закрыть клип');
    expect(readyHtml).toContain('Официальный клип · HD 720p');

    openMusicVideo({
      track_id: 42,
      title: 'Nightcall',
      artist: 'Kavinsky',
      preloaded: makeMusicVideo({
        found: true,
        youtube_id: 'MV_3Dpw-BRY',
        youtube_url: 'https://www.youtube.com/watch?v=MV_3Dpw-BRY',
        title: 'Kavinsky - Nightcall',
        channel: 'Kavinsky',
        thumbnail_url: '/api/video/thumb/MV_3Dpw-BRY',
        ready: false,
      }),
    });
    const preparingHtml = renderToStaticMarkup(<MusicVideoModal />);
    expect(preparingHtml).toContain('Подготавливаем HD-клип 720p…');
    expect(preparingHtml).not.toContain('<video');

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

  it('detects backdrop clicks outside dialog rect and builds YouTube search URL', () => {
    const rect = { left: 100, right: 500, top: 80, bottom: 400 };
    expect(isPointerOutsideRect(250, 200, rect)).toBe(false);
    expect(isPointerOutsideRect(99, 200, rect)).toBe(true);
    expect(isPointerOutsideRect(501, 200, rect)).toBe(true);
    expect(isPointerOutsideRect(250, 79, rect)).toBe(true);
    expect(isPointerOutsideRect(250, 401, rect)).toBe(true);

    expect(youtubeSearchUrl('Kavinsky', 'Nightcall')).toBe(
      'https://www.youtube.com/results?search_query=Kavinsky%20Nightcall%20official%20music%20video',
    );
  });

  it('validates safe HTTP(S) URLs and rejects unsafe schemes or malformed strings', () => {
    expect(isSafeHttpUrl('https://www.youtube.com/watch?v=MV_3Dpw-BRY')).toBe(true);
    expect(isSafeHttpUrl('http://genius.com/song')).toBe(true);
    expect(isSafeHttpUrl('javascript:alert(1)')).toBe(false);
    expect(isSafeHttpUrl('file:///etc/passwd')).toBe(false);
    expect(isSafeHttpUrl('data:text/html,<script>alert(1)</script>')).toBe(false);
    expect(isSafeHttpUrl('not a valid url')).toBe(false);
    expect(isSafeHttpUrl('')).toBe(false);
    expect(isSafeHttpUrl(null)).toBe(false);
    expect(isSafeHttpUrl(undefined)).toBe(false);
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

describe('translation provider badges', () => {
  it('exposes Amalgama-Lab and Литературный перевод labels', () => {
    expect(serviceName('amalgama')).toBe('Amalgama-Lab');
    expect(serviceName('llm_human')).toBe('Литературный перевод');
    expect(renderToStaticMarkup(<ServiceBadge service="amalgama" />)).toContain('Amalgama-Lab');
    expect(renderToStaticMarkup(<ServiceBadge service="llm_human" />)).toContain('Литературный перевод');
  });
});
