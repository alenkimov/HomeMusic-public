import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { EnrichmentBatchItemIn, EnrichmentBatchOut } from '../api/clientExtras';
import type { ListenOut, MusicVideoOut, SongFactsOut, TrackOut } from '../api/types';
import type { HeardLyricsRecord, HeardTrack } from '../lib/heardStore';
import type { KeptTrack } from '../lib/offlineDb';
import type { LyricsOut, LyricsTranslation } from '../lib/lyrics';
import type { ListenTrack } from '../lib/listenTrack';

const mem = vi.hoisted(() => ({
  reachable: true,
  nativeIos: false,
  nativeApp: true,
  opfs: new Map<string, Blob>(),
  keptImages: new Map<string, string>(),
  heardTracks: new Map<string, HeardTrack>(),
  heardLyrics: new Map<string, HeardLyricsRecord>(),
  offlineTracks: new Map<string, KeptTrack>(),
  enrichmentRecords: new Map<string, unknown>(),
  deferEnrichmentGetAll: false,
  releaseEnrichmentGetAll: null as null | (() => void),
  storage: new Map<string, string>(),
  queryCalls: [] as Array<{ key: string; enabled: boolean }>,
  songFactsCalls: 0,
  videoInfoCalls: 0,
  spotifyCalls: 0,
  batchCalls: [] as Array<{ items: EnrichmentBatchItemIn[]; warm?: boolean }>,
  translationCalls: [] as Array<{ trackId: number; lang: string; variantId?: number | null; cachedOnly?: boolean }>,
  pendingEffects: [] as Array<() => void | (() => void)>,
  translateOn: true,
}));

function flushEffects() {
  const queue = mem.pendingEffects.splice(0, mem.pendingEffects.length);
  for (const fn of queue) fn();
}

vi.hoisted(() => {
  const stubStorage = {
    getItem: (k: string) => mem.storage.get(k) ?? null,
    setItem: (k: string, v: string) => {
      mem.storage.set(k, String(v));
    },
    removeItem: (k: string) => {
      mem.storage.delete(k);
    },
    clear: () => {
      mem.storage.clear();
    },
  };
  vi.stubGlobal('localStorage', stubStorage);
  vi.stubGlobal('sessionStorage', stubStorage);
  vi.stubGlobal('document', {
    hidden: false,
    visibilityState: 'visible',
    activeElement: null,
    body: { dataset: {} },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    querySelector: vi.fn(() => null),
    querySelectorAll: vi.fn(() => []),
    createElement: () => ({ canPlayType: () => 'probably' }),
    documentElement: {
      dataset: {},
      style: { setProperty: vi.fn(), removeProperty: vi.fn(), getPropertyValue: vi.fn(() => '') },
    },
  });
  vi.stubGlobal('window', {
    isSecureContext: true,
    location: { hash: '#/', origin: 'https://music.example.test', pathname: '/' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    setInterval: vi.fn(() => 1),
    clearInterval: vi.fn(),
  });
  vi.stubGlobal('indexedDB', {});
});

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useEffect: (fn: () => void | (() => void)) => {
      mem.pendingEffects.push(fn);
    },
    useSyncExternalStore: <T,>(_sub: (cb: () => void) => () => void, getSnapshot: () => T) => getSnapshot(),
  };
});

vi.mock('../lib/reach', () => ({
  hubReachable: () => mem.reachable,
  useHubReachable: () => mem.reachable,
  useHubReachEpoch: () => 0,
  onHubReach: () => () => {},
  onHubBack: () => () => {},
  hubFetch: async (url: string) => {
    if (url.startsWith('/api/video/thumb/')) {
      return new Response(new Blob(['jpeg-12kb-thumb'], { type: 'image/jpeg' }), {
        status: 200,
        headers: { 'content-type': 'image/jpeg' },
      });
    }
    return new Response(null, { status: 404 });
  },
}));

vi.mock('../lib/nativeIos', () => ({
  isNativeIos: () => mem.nativeIos,
  postIosCommand: () => false,
}));

vi.mock('../lib/nativeAndroid', () => ({
  isNativeApp: () => mem.nativeApp,
}));

vi.mock('../lib/nativeIosFs', () => ({
  iosFileStat: async (dir: string, key: string) => (mem.opfs.has(`${dir}/${key}`) ? { size: mem.opfs.get(`${dir}/${key}`)!.size } : null),
  iosFileDownload: async (dir: string, key: string) => {
    const blob = new Blob(['ios-thumb'], { type: 'image/jpeg' });
    mem.opfs.set(`${dir}/${key}`, blob);
    return { size: blob.size, contentType: 'image/jpeg', audioRef: null };
  },
  iosOfflineFileUrl: (dir: string, key: string) => `hmfile://offline/file?f=${encodeURIComponent(dir)}&k=${encodeURIComponent(key)}`,
}));

vi.mock('../lib/deviceFiles', () => ({
  filesSupported: () => true,
  readFile: async (dir: string, key: string) => mem.opfs.get(`${dir}/${key}`) ?? null,
  writeFile: async (dir: string, key: string, blob: Blob) => {
    mem.opfs.set(`${dir}/${key}`, blob);
  },
  removeFile: async (dir: string, key: string) => {
    mem.opfs.delete(`${dir}/${key}`);
  },
  removeFolder: async (dir: string) => {
    for (const k of Array.from(mem.opfs.keys())) {
      if (k.startsWith(`${dir}/`)) mem.opfs.delete(k);
    }
  },
  registerCoverAlias: () => {},
  noteCoverKept: (url: string) => {
    if (!mem.keptImages.has(url)) mem.keptImages.set(url, `blob:kept:${url}`);
  },
  useKeptImage: (src: string | null | undefined) => (src ? (mem.keptImages.get(src) ?? src) : src),
  clearKeptImages: () => {
    mem.keptImages.clear();
  },
  roomRanOut: () => false,
}));

vi.mock('../lib/idb', () => ({
  createCachedDb: (name: string) => ({
    open: async () => ({}),
    reset: () => {},
    run: async <R,>(
      fn: (db: {
        getAll: (store: string) => Promise<unknown[]>;
        get: (store: string, key: string) => Promise<unknown>;
        put: (store: string, val: { id?: string; ref?: string }) => Promise<void>;
        delete: (store: string, key: string) => Promise<void>;
        clear: (store: string) => Promise<void>;
        getFromIndex: (store: string, idx: string, key: string) => Promise<unknown>;
        getAllFromIndex: (store: string, idx: string, key: number) => Promise<unknown[]>;
      }) => R | Promise<R>,
    ): Promise<R> =>
      await fn({
        getAll: async () => {
          if (name === 'homemusic-enrichment') {
            const snapshot = Array.from(mem.enrichmentRecords.values());
            if (mem.deferEnrichmentGetAll) {
              await new Promise<void>((resolve) => {
                mem.releaseEnrichmentGetAll = resolve;
              });
            }
            return snapshot;
          }
          if (name === 'homemusic-offline') return Array.from(mem.offlineTracks.values());
          return Array.from(mem.heardTracks.values());
        },
        get: async (_store, key) => {
          if (name === 'homemusic-enrichment') return mem.enrichmentRecords.get(key);
          if (name === 'homemusic-offline') return mem.offlineTracks.get(key);
          return mem.heardLyrics.get(key);
        },
        put: async (store, val) => {
          if (name === 'homemusic-enrichment' && val.id) {
            mem.enrichmentRecords.set(val.id, val);
          } else if (name === 'homemusic-offline' && val.ref) {
            mem.offlineTracks.set(val.ref, val as KeptTrack);
          } else if (store === 'tracks' && val.ref) {
            mem.heardTracks.set(val.ref, val as HeardTrack);
          } else if (val.ref) {
            mem.heardLyrics.set(val.ref, val as HeardLyricsRecord);
          }
        },
        delete: async (store, key) => {
          if (name === 'homemusic-enrichment') mem.enrichmentRecords.delete(key);
          else if (name === 'homemusic-offline') mem.offlineTracks.delete(key);
          else if (store === 'tracks') mem.heardTracks.delete(key);
          else mem.heardLyrics.delete(key);
        },
        clear: async (store) => {
          if (name === 'homemusic-enrichment') mem.enrichmentRecords.clear();
          else if (name === 'homemusic-offline') mem.offlineTracks.clear();
          else if (store === 'tracks') mem.heardTracks.clear();
          else mem.heardLyrics.clear();
        },
        getFromIndex: async (_store, _idx, songId) =>
          Array.from(mem.heardLyrics.values()).find((r) => r.songId === songId),
        getAllFromIndex: async (_store, _idx, trackId) =>
          Array.from(mem.heardLyrics.values()).filter((r) => r.trackId === trackId),
      }),
  }),
}));

vi.mock('../lib/query', () => ({
  useHubQuery: ({
    queryKey,
    enabled = true,
  }: {
    queryKey: readonly unknown[];
    enabled?: boolean;
  }) => {
    mem.queryCalls.push({ key: queryKey.join(':'), enabled });
    return {
      data: undefined,
      error: undefined,
      loading: false,
      reload: () => {},
      setData: () => {},
    };
  },
}));

vi.mock('../components/EntityMenus', () => ({
  AlbumMenu: () => null,
  CreditedArtistMenu: () => null,
  NdAlbumMenu: () => null,
}));
vi.mock('../components/Versions', () => ({ OtherVersions: () => null }));
vi.mock('../components/LikeButton', () => ({ LikeButton: () => null }));
vi.mock('../components/FileInfo', () => ({ FileRow: () => null }));
vi.mock('../components/Artist', () => ({ ArtistRow: () => null }));
vi.mock('../components/ContextMenu', () => ({
  ContextMenu: () => null,
  menuPressProps: () => ({}),
  useContextMenu: () => ({ shown: false, at: null, openAt: () => {}, close: () => {} }),
}));
vi.mock('../lib/tags', () => ({
  openTagsSheet: () => {},
  tagKey: () => null,
  tagLabel: () => '',
  useTrackTags: () => ({ tags: [], noWords: false }),
}));
vi.mock('../lib/findFile', () => ({
  filePickerTarget: () => null,
  openFindFile: () => {},
}));
vi.mock('../lib/lyrics', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/lyrics')>();
  return {
    ...actual,
    translatePrefs: () => ({ on: mem.translateOn, lang: 'ru', mode: 'below' as const, skip: [] }),
  };
});

const SAMPLE_FACTS: SongFactsOut = {
  found: true,
  genius_url: 'https://genius.com/test-song-lyrics',
  title: 'Test Song',
  artist: 'Test Artist',
  about: 'История создания трека.',
  annotations: [
    { fragment: 'Первая строка', body: 'Смысл строки', verified: true, author: 'Артист', votes: 12 },
  ],
  relations: [{ kind: 'samples', title: 'Sample Source', artist: 'Origin', url: null }],
  sampled_in_count: 2,
  producers: ['Producer'],
  writers: ['Writer'],
  recording_location: 'Москва',
  release_date: '2024',
  language: 'ru',
  translated: false,
};

const EMPTY_FACTS: SongFactsOut = {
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
};

const SAMPLE_VIDEO: MusicVideoOut = {
  found: true,
  youtube_id: 'dQw4w9WgXcQ',
  title: 'Official Video Title',
  channel: 'ArtistVEVO',
  duration_s: 213,
  thumbnail_url: '/api/video/thumb/dQw4w9WgXcQ',
  direct_thumbnail_url: 'https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg',
  youtube_url: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
  embed_url: 'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ',
  app_url: 'youtube://www.youtube.com/watch?v=dQw4w9WgXcQ',
  source: 'yt',
};

const EMPTY_VIDEO: MusicVideoOut = {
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
};

const SAMPLE_LYRICS: LyricsOut = {
  track_id: 77,
  variant_id: 5,
  kind: 'synced',
  source: 'genius',
  source_title: 'Genius',
  text_sources: [],
  lines: [{ t: 0, end: 2000, text: 'Original line', words: null, opposite: false, bg: null }],
  plain: null,
  offset_ms: 0,
  pinned: false,
  text_pinned: false,
  auto_v2: false,
  reading: null,
};

const makeTr = (
  lines: string[],
  provider: string | null = 'llm',
  model: string | null = 'helium',
): LyricsTranslation => ({
  status: 'ready',
  lang: 'ru',
  detected: 'en',
  provider,
  provider_title: provider,
  model,
  lines,
  edited: [],
});

let batchResponder: (body: { items: EnrichmentBatchItemIn[]; warm?: boolean }) => EnrichmentBatchOut = () => ({ items: {} });
let translationResponder: () => Promise<LyricsTranslation> = async () => makeTr(['Переведённая строка']);

vi.mock('../api/client', () => ({
  api: {
    songFacts: async () => {
      mem.songFactsCalls += 1;
      return SAMPLE_FACTS;
    },
    musicVideoInfo: async () => {
      mem.videoInfoCalls += 1;
      return SAMPLE_VIDEO;
    },
    spotifyTrack: async () => {
      mem.spotifyCalls += 1;
      return { spotify_plays: 987654, spotify_id: 'sp-987' };
    },
    enrichmentBatch: async (body: { items: EnrichmentBatchItemIn[]; warm?: boolean }) => {
      mem.batchCalls.push(body);
      return batchResponder(body);
    },
    lyrics: async () => SAMPLE_LYRICS,
    lyricsTranslation: async (
      trackId: number,
      lang: string,
      _skip: readonly string[] = [],
      _force = false,
      variantId?: number | null,
      cachedOnly = false,
    ) => {
      mem.translationCalls.push({ trackId, lang, variantId, cachedOnly });
      return translationResponder();
    },
  },
  listenStreamUrl: (ref: string) => `/api/listen/stream?ref=${encodeURIComponent(ref)}`,
}));

import { GeniusSongFactsCard } from '../components/GeniusSongFactsCard';
import { MusicVideoCard, PlayerDetails } from '../components/PlayerDetails';
import {
  clearUnpinnedOrAllEnrichment,
  hydrateEnrichmentStore,
  queuePinnedEnrichmentSync,
  rememberMusicVideo,
  rememberSongFacts,
  rememberSpotifyPlays,
  retryPendingEnrichment,
  syncTracksEnrichment,
  type StoredTrackEnrichment,
} from '../lib/enrichmentStore';
import { videoThumbnailCandidates } from '../lib/musicVideo';
import { heardToListenTrack, saveHeardLyrics, syncFreshHeardTranslation, toHeardMeta, wireHeardDeviceLyrics } from '../lib/heardStore';
import { loadLyricsTranslationWithFallback, putTranslation } from '../lib/trackLyrics';
import { translationKey } from '../lib/offlineDb';

const makeListenInfo = (id: number): ListenOut => ({
  ref: `lib:${id}`,
  kind: 'library',
  artist: 'Test Artist',
  title: 'Test Song',
  duration_s: 213,
  provider: 'nd',
  bitrate_kbps: 320,
  source: 'nd',
  codec: 'flac',
  sounds_like_kbps: null,
  file_uid: `uid-${id}`,
  audio_ref: null,
  page_url: null,
  nd_song_id: `nd-${id}`,
  track_id: id,
  loudness_lufs: null,
  sample_peak: null,
  music_start_ms: null,
  music_end_ms: null,
  bpm: null,
  musical_key: null,
  stream_url: `/api/listen/stream?ref=lib%3A${id}`,
});

const makeTrackOut = (id: number): TrackOut => ({
  ref: `lib:${id}`,
  source: 'nd',
  id: `nd-${id}`,
  title: 'Test Song',
  alternate_titles: [],
  artist: 'Test Artist',
  artists: ['Test Artist'],
  artist_refs: [null],
  credits_complete: true,
  artist_ref: null,
  album_ref: null,
  album_title: null,
  album_artist: null,
  duration_s: 213,
  track_no: null,
  disc_no: null,
  isrc: null,
  explicit: null,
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
  owned: true,
  versions: 1,
  file: null,
  library_track_id: id,
  release_id: null,
  hub_artist_id: null,
  hub_artist_ids: [],
  nd_song_id: `nd-${id}`,
  downloading: false,
  unknown: false,
  unavailable: false,
  added_at: null,
});

const SAMPLE_TRACK: ListenTrack = {
  ref: 'ym:555',
  library_track_id: 55,
  nd_song_id: 'nd-55',
  title: 'Test Song',
  artist: 'Test Artist',
  duration_s: 213,
};

describe('offline enrichment cache & heard gaps', () => {
  beforeEach(async () => {
    vi.useFakeTimers();
    mem.reachable = true;
    mem.nativeIos = false;
    mem.nativeApp = true;
    mem.deferEnrichmentGetAll = false;
    mem.releaseEnrichmentGetAll = null;
    mem.opfs.clear();
    mem.keptImages.clear();
    mem.heardTracks.clear();
    mem.heardLyrics.clear();
    mem.offlineTracks.clear();
    mem.enrichmentRecords.clear();
    mem.storage.clear();
    mem.queryCalls.length = 0;
    mem.songFactsCalls = 0;
    mem.videoInfoCalls = 0;
    mem.spotifyCalls = 0;
    mem.batchCalls.length = 0;
    mem.translationCalls.length = 0;
    mem.pendingEffects.length = 0;
    mem.translateOn = true;
    await clearUnpinnedOrAllEnrichment('all');
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('renders Genius, Spotify plays, and MusicVideoCard (with kept thumbnail and no offline warning) in 0 ms both online and offline', async () => {
    const target = {
      trackId: 55,
      songId: 'nd-55',
      ref: 'ym:555',
      artist: 'Test Artist',
      title: 'Test Song',
    };
    rememberSongFacts(target, SAMPLE_FACTS);
    rememberSpotifyPlays(target, 1_234_567, 'sp-55');
    rememberMusicVideo(target, SAMPLE_VIDEO, { cacheThumb: true });
    await vi.waitFor(() => expect(mem.opfs.has('covers//api/video/thumb/dQw4w9WgXcQ')).toBe(true));

    // Online cold start: fresh local cache suppresses all 3 Hub queries!
    mem.reachable = true;
    mem.queryCalls.length = 0;
    const onlineHtml = renderToStaticMarkup(
      createElement('div', null, [
        createElement(PlayerDetails, { key: 'pd', track: SAMPLE_TRACK, info: null, phase: 'playing', error: null, waiting: false, local: false }),
      ]),
    );
    flushEffects();
    expect(onlineHtml).toContain('О треке · Genius');
    expect(onlineHtml).toContain('История создания трека.');
    expect(onlineHtml).toContain('прослушиваний в Spotify');
    expect(onlineHtml).toContain('Официальный клип');
    expect(onlineHtml).toContain('Official Video Title');
    expect(onlineHtml).toContain('blob:kept:/api/video/thumb/dQw4w9WgXcQ');
    const enabledEnrichmentOnline = mem.queryCalls.filter(
      (q) => q.enabled && (q.key.includes('song-facts') || q.key.includes('music-video') || q.key.includes('spotify-track')),
    );
    expect(enabledEnrichmentOnline).toEqual([]);

    // Offline mode: MusicVideoCard stays visible, clickable, keeps its local thumbnail, and shows zero offline warnings
    mem.reachable = false;
    mem.queryCalls.length = 0;
    const offlineHtml = renderToStaticMarkup(
      createElement('div', null, [
        createElement(GeniusSongFactsCard, {
          key: 'g',
          track: SAMPLE_TRACK,
          libraryId: 55,
          songId: 'nd-55',
          cardStyle: 'solid',
          unified: false,
        }),
        createElement(MusicVideoCard, {
          key: 'v',
          track: SAMPLE_TRACK,
          libraryId: 55,
          songId: 'nd-55',
          cardStyle: 'solid',
          unified: false,
        }),
      ]),
    );
    expect(offlineHtml).toContain('История создания трека.');
    expect(offlineHtml).toContain('Official Video Title');
    expect(offlineHtml).toContain('ArtistVEVO');
    expect(offlineHtml).toContain('blob:kept:/api/video/thumb/dQw4w9WgXcQ');
    expect(offlineHtml).not.toContain('Откроется при появлении сети');
    expect(offlineHtml).not.toContain('Нужен интернет');
    expect(offlineHtml).not.toContain('disabled');
    expect(mem.queryCalls.filter((q) => q.enabled)).toEqual([]);
  });

  it('caches negative found:false results and suppresses repeat network queries while fresh', () => {
    const target = {
      trackId: 88,
      songId: 'nd-88',
      ref: 'ym:888',
      artist: 'Unknown',
      title: 'Instrumental',
    };
    const track: ListenTrack = { ref: 'ym:888', library_track_id: 88, nd_song_id: 'nd-88', artist: 'Unknown', title: 'Instrumental' };
    rememberSongFacts(target, EMPTY_FACTS);
    rememberMusicVideo(target, EMPTY_VIDEO);

    mem.queryCalls.length = 0;
    const html = renderToStaticMarkup(
      createElement('div', null, [
        createElement(GeniusSongFactsCard, { key: 'g', track, libraryId: 88, songId: 'nd-88', cardStyle: 'solid', unified: false }),
        createElement(MusicVideoCard, { key: 'v', track, libraryId: 88, songId: 'nd-88', cardStyle: 'solid', unified: false }),
      ]),
    );
    expect(html).toBe('<div></div>');
    expect(mem.queryCalls.filter((q) => q.enabled)).toEqual([]);
  });

  it('coalesces queued syncs into one /api/enrichment/batch call and retries only pending items', async () => {
    batchResponder = (body) => {
      const items: EnrichmentBatchOut['items'] = {};
      for (const item of body.items) {
        if (item.track_id === 1) {
          items[item.key] = {
            track_id: 1,
            facts: SAMPLE_FACTS,
            video: SAMPLE_VIDEO,
            spotify_plays: 42_000,
            spotify_id: 'sp-1',
            spotify_checked: true,
            pending: false,
          };
        } else if (body.warm) {
          items[item.key] = {
            track_id: 2,
            facts: null,
            video: null,
            spotify_plays: null,
            spotify_id: null,
            spotify_checked: false,
            pending: true,
          };
        } else {
          items[item.key] = {
            track_id: 2,
            facts: { ...SAMPLE_FACTS, about: 'Прогретый факт' },
            video: { ...SAMPLE_VIDEO, youtube_id: 'abcdefghijk', thumbnail_url: '/api/video/thumb/abcdefghijk', title: 'Warmed Clip' },
            spotify_plays: null,
            spotify_id: null,
            spotify_checked: false,
            pending: false,
          };
        }
      }
      return { items };
    };

    queuePinnedEnrichmentSync({ trackId: 1, songId: 's-1', ref: 'ym:1', artist: 'A1', title: 'T1' }, 'offline');
    queuePinnedEnrichmentSync({ trackId: 2, songId: 's-2', ref: 'ym:2', artist: 'A2', title: 'T2' }, 'offline');

    await vi.advanceTimersByTimeAsync(300);
    await vi.waitFor(() => expect(mem.batchCalls).toHaveLength(1));
    expect(mem.batchCalls[0].warm).toBe(true);
    expect(mem.batchCalls[0].items).toHaveLength(2);
    await vi.waitFor(() => expect(mem.opfs.has('covers//api/video/thumb/dQw4w9WgXcQ')).toBe(true));

    // Targeted retry for an unrelated trackId emits 0 network requests
    await retryPendingEnrichment(new Set([999]));
    expect(mem.batchCalls).toHaveLength(1);

    // SSE 'enrichment' with track_id=2 triggers retryPendingEnrichment(new Set([2])) -> queries ONLY track 2 (pending: true) with warm: false
    await retryPendingEnrichment(new Set([2]));
    expect(mem.batchCalls).toHaveLength(2);
    expect(mem.batchCalls[1].warm).toBe(false);
    expect(mem.batchCalls[1].items.map((x) => x.track_id)).toEqual([2]);

    // Subsequent syncTracksEnrichment with warm result needs 0 network calls
    await syncTracksEnrichment([
      { trackId: 1, songId: 's-1', ref: 'ym:1', artist: 'A1', title: 'T1' },
      { trackId: 2, songId: 's-2', ref: 'ym:2', artist: 'A2', title: 'T2', spotifyPlays: 100 },
    ]);
    expect(mem.batchCalls).toHaveLength(2);
  });

  it('preserves spotify_plays on HeardTrackMeta and falls back to heardDb translation offline', async () => {
    const meta = toHeardMeta({ ...SAMPLE_TRACK, spotify_plays: 555_000 });
    expect(meta.spotify_plays).toBe(555_000);
    const heardTrack: HeardTrack = {
      ref: 'lib:55',
      alias: 'ym:555',
      info: makeListenInfo(55),
      like: { targetType: 'track', trackId: 55, songId: 'nd-55', ref: 'ym:555' },
      songId: 'nd-55',
      size: 1024,
      at: Date.now(),
      committed: true,
      track: meta,
    };
    expect(heardToListenTrack(heardTrack).spotify_plays).toBe(555_000);

    // Existing heard lyrics record without translation gets backfilled by saveHeardLyrics
    const lyricsRec: HeardLyricsRecord = {
      ref: 'lib:77',
      songId: 'nd-77',
      trackId: 77,
      text: SAMPLE_LYRICS,
      translation: null,
    };
    mem.heardTracks.set('lib:77', { ...heardTrack, ref: 'lib:77' });
    mem.heardLyrics.set('lib:77', lyricsRec);

    await saveHeardLyrics({ ...heardTrack, ref: 'lib:77' }, (r) => mem.heardTracks.has(r));
    const tKey = translationKey(77, 'ru', [], 5);
    expect(mem.heardLyrics.get('lib:77')?.translation?.key).toBe(tKey);
    expect(mem.heardLyrics.get('lib:77')?.translation?.value.lines).toEqual(['Переведённая строка']);

    // Wire heard device lyrics and verify syncFreshHeardTranslation + offline fallback
    wireHeardDeviceLyrics(async () => {}, (r) => r);
    const edited = makeTr(['Исправленный перевод'], 'amalgama', null);
    await syncFreshHeardTranslation(77, tKey, edited);
    expect(mem.heardLyrics.get('lib:77')?.translation?.value.lines).toEqual(['Исправленный перевод']);

    // Putting a legacy/gemma translation into trackLyrics is rejected and leaves no stale translation
    putTranslation(tKey, makeTr(['Старый мусор'], 'google', null));
    mem.reachable = false;
    // Use a fresh variant key that is only in heardDb (not in memory cache)
    const tKey2 = translationKey(77, 'ru', [], 9);
    mem.heardLyrics.set('lib:77', { ...lyricsRec, translation: { key: tKey2, value: edited } });
    const res = await loadLyricsTranslationWithFallback(77, 'ru', [], 9, false);
    expect(res.error).toBeUndefined();
    expect(res.translation?.lines).toEqual(['Исправленный перевод']);
  });

  it('purges legacy google and gemma translations from offlineMedia, heardDb, and trackLyrics caches', async () => {
    const offlineMedia = await import('../lib/offlineMedia');
    const trackLyricsMod = await import('../lib/trackLyrics');
    const heardMod = await import('../lib/heardStore');

    const tKey = translationKey(88, 'ru', [], 5);
    const dirtyGemma = makeTr(['Кривой перевод'], 'llm', 'gemma4:12b');
    const dirtyGoogle = makeTr(['Машинный перевод'], 'google', null);
    const dirtyEmptyModel = makeTr(['Без модели'], 'llm', null);

    // 1. trackLyrics ignores & rejects dirty translations
    heardMod.wireHeardDeviceLyrics(async () => {}, (r) => r);
    trackLyricsMod.putTranslation(tKey, dirtyGemma);
    expect(trackLyricsMod.knownTranslation(88, tKey)).toBeUndefined();
    mem.heardLyrics.set('lib:88', {
      ref: 'lib:88',
      songId: 'nd-88',
      trackId: 88,
      text: { ...SAMPLE_LYRICS, track_id: 88, variant_id: 5 },
      translation: { key: tKey, value: dirtyGoogle },
    });
    mem.reachable = false;
    const offlineRes = await trackLyricsMod.loadLyricsTranslationWithFallback(88, 'ru', [], 5, false);
    expect(offlineRes.translation).toBeNull();
    expect(mem.heardLyrics.get('lib:88')?.translation).toBeNull();

    // 2. offlineMedia purges dirty translation on indexOfflineText without deleting lyrics text
    const kept: KeptTrack = {
      ref: 'lib:89',
      info: makeListenInfo(89),
      track: makeTrackOut(89),
      size: 1024,
      at: Date.now(),
      covered: true,
      texted: true,
      text: { ...SAMPLE_LYRICS, track_id: 89, variant_id: 5 },
      translation: { key: translationKey(89, 'ru', [], 5), value: dirtyEmptyModel },
    };
    mem.offlineTracks.set('lib:89', kept);
    offlineMedia.indexOfflineText(kept);
    expect(kept.text?.track_id).toBe(89);
    expect(kept.translation).toBeNull();

    offlineMedia.bindOfflineDeviceLyrics(() => kept);
    mem.reachable = true;
    translationResponder = async () => makeTr(['Чистый перевод Helium'], 'llm', 'helium');
    await offlineMedia.keepMissingOfflineTexts([kept], () => true);
    expect(kept.translation?.value.lines).toEqual(['Чистый перевод Helium']);

    // Check that clean translation stays readable offline via trackLyrics fallback
    mem.reachable = false;
    const cleanKey = translationKey(89, 'ru', [], 5);
    const loaded = await trackLyricsMod.loadLyricsTranslationWithFallback(89, 'ru', [], 5, false);
    expect(loaded.translation?.lines).toEqual(['Чистый перевод Helium']);
    expect(trackLyricsMod.knownTranslation(89, cleanKey)?.lines).toEqual(['Чистый перевод Helium']);

    // 3. Background syncs pass cached_only=true and back off for 15 minutes when Hub returns status='none'
    mem.reachable = true;
    mem.translationCalls.length = 0;
    offlineMedia.clearOfflineTextIndex();
    const keptNone: KeptTrack = {
      ...kept,
      ref: 'lib:90',
      info: makeListenInfo(90),
      track: makeTrackOut(90),
      text: { ...SAMPLE_LYRICS, track_id: 90, variant_id: 5 },
      translation: null,
    };
    translationResponder = async () => ({
      status: 'none',
      lang: 'ru',
      detected: null,
      provider: null,
      provider_title: null,
      model: null,
      lines: [],
      edited: [],
    });
    await offlineMedia.keepMissingOfflineTexts([keptNone], () => true);
    expect(mem.translationCalls).toHaveLength(1);
    expect(mem.translationCalls[0]?.cachedOnly).toBe(true);
    expect(keptNone.translation).toBeNull();

    // Immediate second sync within 15 minutes skips Hub request completely
    await offlineMedia.keepMissingOfflineTexts([keptNone], () => true);
    expect(mem.translationCalls).toHaveLength(1);

    // Same for heardDb saveHeardLyrics: passes cached_only=true, ignores 'none', and backs off
    const heardNone: HeardTrack = {
      ref: 'lib:91',
      alias: 'ym:91',
      info: makeListenInfo(91),
      like: { targetType: 'track', trackId: 91, songId: 'nd-91', ref: 'ym:91' },
      songId: 'nd-91',
      size: 1024,
      at: Date.now(),
      committed: true,
      track: toHeardMeta({ ...SAMPLE_TRACK, library_track_id: 91 }),
    };
    mem.heardTracks.set('lib:91', heardNone);
    mem.heardLyrics.set('lib:91', {
      ref: 'lib:91',
      songId: 'nd-91',
      trackId: 91,
      text: { ...SAMPLE_LYRICS, track_id: 91, variant_id: 5 },
      translation: null,
    });
    await saveHeardLyrics(heardNone, (r) => mem.heardTracks.has(r));
    expect(mem.translationCalls).toHaveLength(2);
    expect(mem.translationCalls[1]?.cachedOnly).toBe(true);
    expect(mem.heardLyrics.get('lib:91')?.translation).toBeNull();

    await saveHeardLyrics(heardNone, (r) => mem.heardTracks.has(r));
    expect(mem.translationCalls).toHaveLength(2);

    // Also advance past 15 minutes and verify cooldown expires cleanly
    vi.advanceTimersByTime(15 * 60_000 + 1);
    await offlineMedia.keepMissingOfflineTexts([keptNone], () => true);
    expect(mem.translationCalls).toHaveLength(3);
  });

  it('merges cold-start IDB records without overwriting partial memory writes and gates queries until hydrated', async () => {
    vi.resetModules();
    // Pre-seed IDB with an existing record containing Genius facts & video while Spotify plays were not cached yet
    const now = Date.now();
    const idbRow: StoredTrackEnrichment = {
      id: 't:101',
      trackId: 101,
      songId: 'nd-101',
      ref: 'ym:101',
      artist: 'Cold',
      title: 'Start',
      artistTitleKey: 'cold|start',
      facts: SAMPLE_FACTS,
      factsAt: now - 1000,
      video: SAMPLE_VIDEO,
      videoAt: now - 1000,
      thumbSaved: true,
      spotifyPlays: null,
      spotifyId: null,
      spotifyAt: null,
      pinnedOffline: true,
      pinnedHeard: false,
      pending: false,
      updatedAt: now - 1000,
    };
    mem.enrichmentRecords.set('t:101', idbRow);
    mem.enrichmentRecords.clear();
    mem.enrichmentRecords.set('t:101', idbRow);

    const storeMod = await import('../lib/enrichmentStore');
    const pdMod = await import('../components/PlayerDetails');
    const track101: ListenTrack = { ref: 'ym:101', library_track_id: 101, nd_song_id: 'nd-101', artist: 'Cold', title: 'Start' };

    // Start hydration while IDB getAll is paused; simulate an early in-memory partial write (Spotify plays)
    mem.deferEnrichmentGetAll = true;
    const hydratePromise = storeMod.hydrateEnrichmentStore();
    await vi.waitFor(() => expect(mem.releaseEnrichmentGetAll).not.toBeNull());

    // While hydration is still pending, rendering PlayerDetails must keep enrichment queries disabled (no cold-start request!)
    mem.queryCalls.length = 0;
    renderToStaticMarkup(
      createElement(pdMod.PlayerDetails, { track: track101, info: null, phase: 'playing', error: null, waiting: false, local: false }),
    );
    const earlyEnabled = mem.queryCalls.filter(
      (q) => q.enabled && (q.key.includes('song-facts') || q.key.includes('music-video') || q.key.includes('spotify-track')),
    );
    expect(earlyEnabled).toEqual([]);

    // Partial in-memory write arrives BEFORE IDB hydration completes
    storeMod.rememberSpotifyPlays(
      { trackId: 101, songId: 'nd-101', ref: 'ym:101', artist: 'Cold', title: 'Start' },
      777_000,
      'sp-101',
    );
    await Promise.resolve();
    mem.deferEnrichmentGetAll = false;
    mem.releaseEnrichmentGetAll?.();
    await hydratePromise;

    // Merged record must keep BOTH the IDB facts/video AND the newer in-memory Spotify plays!
    const merged = mem.enrichmentRecords.get('t:101') as StoredTrackEnrichment;
    expect(merged.facts?.about).toBe(SAMPLE_FACTS.about);
    expect(merged.video?.youtube_id).toBe(SAMPLE_VIDEO.youtube_id);
    expect(merged.spotifyPlays).toBe(777_000);
    expect(merged.pinnedOffline).toBe(true);
  });

  it('suppresses repeat spotifyTrack calls after spotify_checked / markChecked even without Spotify plays', async () => {
    const target = { trackId: 202, songId: 'nd-202', ref: 'ym:202', artist: 'Indie', title: 'Rare' };
    const track202: ListenTrack = { ref: 'ym:202', library_track_id: 202, nd_song_id: 'nd-202', artist: 'Indie', title: 'Rare' };

    // Empty response from /api/links/spotify-track persisted with markChecked: true
    rememberSpotifyPlays(target, null, null, { markChecked: true });
    mem.queryCalls.length = 0;
    renderToStaticMarkup(
      createElement(PlayerDetails, { track: track202, info: null, phase: 'playing', error: null, waiting: false, local: false }),
    );
    const spotifyEnabled = mem.queryCalls.filter((q) => q.enabled && q.key.includes('spotify-track'));
    expect(spotifyEnabled).toEqual([]);

    // Batch item with spotify_checked: true also sets spotifyAt so subsequent sync skips server
    batchResponder = (body) => ({
      items: Object.fromEntries(
        body.items.map((it) => [
          it.key,
          {
            track_id: it.track_id ?? 203,
            facts: SAMPLE_FACTS,
            video: EMPTY_VIDEO,
            spotify_plays: null,
            spotify_id: null,
            spotify_checked: true,
            pending: false,
          },
        ]),
      ),
    });
    await syncTracksEnrichment([{ trackId: 203, songId: 'nd-203', ref: 'ym:203', artist: 'NoSp', title: 'Track' }], {
      pinSource: 'heard',
    });
    expect(mem.batchCalls).toHaveLength(1);
    await syncTracksEnrichment([{ trackId: 203, songId: 'nd-203', ref: 'ym:203', artist: 'NoSp', title: 'Track' }], {
      pinSource: 'heard',
    });
    expect(mem.batchCalls).toHaveLength(1);
  });

  it('tracks separate pinnedOffline/pinnedHeard, cleans orphaned thumbs, wipes all on account_switch, and prioritizes SW thumb offline', async () => {
    expect(videoThumbnailCandidates(SAMPLE_VIDEO, false)).toEqual([
      '/api/video/thumb/dQw4w9WgXcQ',
      'https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg',
    ]);

    const tBoth = { trackId: 301, songId: 'nd-301', ref: 'ym:301', artist: 'Both', title: 'Track' };
    const tHeardOnly = { trackId: 302, songId: 'nd-302', ref: 'ym:302', artist: 'Heard', title: 'Only' };
    const heardOnlyVideo: MusicVideoOut = {
      ...SAMPLE_VIDEO,
      youtube_id: 'zzzzzzzzzzz',
      thumbnail_url: '/api/video/thumb/zzzzzzzzzzz',
    };

    rememberMusicVideo(tBoth, SAMPLE_VIDEO, { pinSource: 'offline', cacheThumb: true });
    rememberMusicVideo(tBoth, SAMPLE_VIDEO, { pinSource: 'heard', cacheThumb: true });
    rememberMusicVideo(tHeardOnly, heardOnlyVideo, { pinSource: 'heard', cacheThumb: true });
    await vi.waitFor(() => expect(mem.opfs.has('covers//api/video/thumb/dQw4w9WgXcQ')).toBe(true));
    await vi.waitFor(() => expect(mem.opfs.has('covers//api/video/thumb/zzzzzzzzzzz')).toBe(true));

    // Clearing offline keeps tBoth (still pinnedHeard) and tHeardOnly
    await clearUnpinnedOrAllEnrichment('offline');
    expect(mem.enrichmentRecords.has('t:301')).toBe(true);
    expect((mem.enrichmentRecords.get('t:301') as StoredTrackEnrichment).pinnedOffline).toBe(false);
    expect((mem.enrichmentRecords.get('t:301') as StoredTrackEnrichment).pinnedHeard).toBe(true);
    expect(mem.enrichmentRecords.has('t:302')).toBe(true);

    // Clearing heard drops tBoth and tHeardOnly and removes orphaned thumbnail for tHeardOnly
    await clearUnpinnedOrAllEnrichment('heard');
    expect(mem.enrichmentRecords.has('t:301')).toBe(false);
    expect(mem.enrichmentRecords.has('t:302')).toBe(false);
    expect(mem.opfs.has('covers//api/video/thumb/zzzzzzzzzzz')).toBe(false);

    // Browser logout/account_switch ('all') also removes OPFS covers/ folder
    mem.nativeApp = false;
    rememberMusicVideo(tBoth, SAMPLE_VIDEO, { cacheThumb: true });
    await vi.waitFor(() => expect(mem.opfs.has('covers//api/video/thumb/dQw4w9WgXcQ')).toBe(true));
    await hydrateEnrichmentStore();
    await clearUnpinnedOrAllEnrichment('all');
    expect(mem.enrichmentRecords.size).toBe(0);
    expect(mem.opfs.has('covers//api/video/thumb/dQw4w9WgXcQ')).toBe(false);
  });
});
