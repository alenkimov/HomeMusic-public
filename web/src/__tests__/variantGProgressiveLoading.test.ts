import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { MeOut } from '../api/types';

describe('Variant G progressive loading: cachedPreview, skeletons & cascade caps', () => {
  beforeEach(() => {
    const store = new Map<string, string>();
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v); },
      removeItem: (k: string) => { store.delete(k); },
    });
    vi.stubGlobal('document', {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      hidden: true,
      visibilityState: 'hidden',
      documentElement: { style: { setProperty: vi.fn() } },
    });
    vi.stubGlobal('window', {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout,
      clearTimeout,
      setInterval: vi.fn(() => 1),
      clearInterval: vi.fn(),
      matchMedia: vi.fn(() => ({
        matches: false,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
      location: { hash: '#/home', origin: 'https://music.example.test' },
    });
  });

  afterEach(async () => {
    const { queryClient } = await import('../lib/queryClient');
    queryClient.clear();
    vi.unstubAllGlobals();
  });

  it('caps cascade indices at 0..11 and respects prefers-reduced-motion in CSS', async () => {
    const { CASCADE_CAP, cascadeProps, cascadeStyle } = await import('../components/Skeletons');
    expect(CASCADE_CAP).toBe(11);
    expect(cascadeStyle(-5)).toEqual({ '--i': 0 });
    expect(cascadeStyle(0)).toEqual({ '--i': 0 });
    expect(cascadeStyle(7)).toEqual({ '--i': 7 });
    expect(cascadeStyle(11)).toEqual({ '--i': 11 });
    expect(cascadeStyle(42)).toEqual({ '--i': 11 });

    expect(cascadeProps(0)).toEqual({ className: 'hm-cascade-item', style: { '--i': 0 } });
    expect(cascadeProps(11)).toEqual({ className: 'hm-cascade-item', style: { '--i': 11 } });
    expect(cascadeProps(12)).toEqual({});
    expect(cascadeProps(3, false)).toEqual({});
  });

  it('renders layout-matched accessible skeletons for every non-track surface', async () => {
    const {
      AlbumGridSkeleton,
      ArtistGridSkeleton,
      CanvasStageSkeleton,
      LyricsLinesSkeleton,
      MobilePlayerSheetSkeleton,
      PlayerStageSkeleton,
      ProfileSkeleton,
      ProseSkeleton,
      RoutePageSkeleton,
      SettingsCardsSkeleton,
    } = await import('../components/Skeletons');
    const { HeroSkeleton } = await import('../components/ui');

    const lyricsHtml = renderToStaticMarkup(createElement(LyricsLinesSkeleton));
    expect(lyricsHtml).toContain('aria-busy="true"');
    expect(lyricsHtml).toContain('hm-delayed-skeleton');

    const albumGridHtml = renderToStaticMarkup(createElement(AlbumGridSkeleton));
    expect(albumGridHtml).toContain('aria-busy="true"');
    expect(albumGridHtml).toContain('aspect-square');
    expect(albumGridHtml).toContain('grid-cols-2');

    const artistGridHtml = renderToStaticMarkup(createElement(ArtistGridSkeleton));
    expect(artistGridHtml).toContain('aria-busy="true"');
    expect(artistGridHtml).toContain('rounded-full');

    const settingsHtml = renderToStaticMarkup(createElement(SettingsCardsSkeleton, { cols: 2, cards: 2 }));
    expect(settingsHtml).toContain('aria-busy="true"');
    expect(settingsHtml).toContain('md:grid-cols-2');

    const profileHtml = renderToStaticMarkup(createElement(ProfileSkeleton));
    expect(profileHtml).toContain('aria-busy="true"');
    expect(profileHtml).toContain('h-24 w-24');

    const canvasHtml = renderToStaticMarkup(createElement(CanvasStageSkeleton));
    expect(canvasHtml).toContain('aria-busy="true"');
    expect(canvasHtml).toContain('hm-canvas-pulse');

    const proseHtml = renderToStaticMarkup(createElement(ProseSkeleton, { variant: 'kv', rows: 4 }));
    expect(proseHtml).toContain('aria-busy="true"');

    const playerHtml = renderToStaticMarkup(
      createElement(PlayerStageSkeleton, { track: { title: 'Test Song', artist: 'Test Artist' } }),
    );
    expect(playerHtml).toContain('aria-busy="true"');
    expect(playerHtml).toContain('Test Song');
    expect(playerHtml).toContain('Test Artist');
    expect(playerHtml).toContain('lg:grid-cols-[minmax(0,24rem)_minmax(0,1fr)]');

    const mobileSheetHtml = renderToStaticMarkup(createElement(MobilePlayerSheetSkeleton));
    expect(mobileSheetHtml).toContain('role="dialog"');
    expect(mobileSheetHtml).toContain('fixed inset-0');

    const roundArtistHero = renderToStaticMarkup(createElement(HeroSkeleton, { round: true }));
    expect(roundArtistHero).toContain('hm-portrait');
    expect(roundArtistHero).not.toContain('hm-artist-placeholder');

    const routeMapHtml = renderToStaticMarkup(createElement(RoutePageSkeleton, { path: '/community/map' }));
    expect(routeMapHtml).toContain('hm-canvas-pulse');
  });

  it('hydrates playlist, selection, album, artist, spotify playlist, and user previews from queryClient', async () => {
    const { queryClient } = await import('../lib/queryClient');
    const { qk } = await import('../lib/queryKeys');
    const {
      findCachedAlbum,
      findCachedArtist,
      findCachedArtistByName,
      findCachedPlaylist,
      findCachedSelection,
      findCachedSpotifyPlaylist,
      findCachedUser,
    } = await import('../lib/cachedPreview');

    queryClient.setQueryData(qk.library.playlists(), [
      { id: 'pl-1', name: 'Night Drive', cover_url: '/api/img/pl1', song_count: 14, banner_url: '/api/img/b1' },
    ]);
    expect(findCachedPlaylist('pl-1')?.name).toBe('Night Drive');
    expect(findCachedPlaylist('pl-1')?.banner_url).toBe('/api/img/b1');

    queryClient.setQueryData(qk.library.selections(), [
      { id: 7, name: 'Ambient Focus', scope: 'liked', filter: { '3': 'yes' } },
    ]);
    expect(findCachedSelection('7')?.name).toBe('Ambient Focus');

    queryClient.setQueryData(qk.library.ndAlbums(), [
      { id: 'nd-alb-9', title: 'Kyogen', artist: 'Ado', artist_id: 'nd-art-1', year: 2022, song_count: 14, duration_s: 2800, cover_url: '/api/img/kyogen' },
      { id: '42', title: 'ND Album 42', artist: 'ND Artist', artist_id: '42', year: 2021, song_count: 10, duration_s: 2000, cover_url: '/api/img/nd42' },
    ]);
    queryClient.setQueryData(qk.library.ndArtists(), [
      { id: '42', name: 'ND Artist 42', album_count: 2, cover_url: '/api/img/nd-art42.jpg', starred: false },
    ]);
    expect(findCachedAlbum('nd-alb-9', 'nd')).toMatchObject({ title: 'Kyogen', artist: 'Ado', year: 2022 });
    expect(findCachedAlbum('nd-alb-9', 'catalog')).toBeNull();

    queryClient.setQueryData(qk.source('artist:dz:42', 0), {
      artist: {
        ref: 'dz:42',
        source: 'dz',
        id: '42',
        name: 'Ado',
        hub_artist_id: 42,
        picture_url: '/api/img/ado.jpg',
        picture_small_url: null,
        nb_albums: 5,
        nb_fans: null,
        found_in: ['dz'],
      },
      banner_url: '/api/img/ado-banner.jpg',
      top_tracks: [],
      albums: [
        {
          ref: 'dz:alb:555',
          release_id: 555,
          source: 'dz',
          title: 'Zanmu',
          artist: 'Ado',
          artist_ref: 'dz:42',
          hub_artist_id: 42,
          record_type: 'album',
          release_date: '2024-07-10',
          year: 2024,
          cover_url: '/api/img/zanmu.jpg',
          cover_small_url: null,
        },
        {
          ref: 'dz:alb:42',
          release_id: 42,
          source: 'dz',
          title: 'Catalog Album 42',
          artist: 'Ado',
          artist_ref: 'dz:42',
          hub_artist_id: 42,
          record_type: 'album',
          release_date: '2023-05-01',
          year: 2023,
          cover_url: '/api/img/cat42.jpg',
          cover_small_url: null,
        },
      ],
      singles: [],
      compilations: [],
      sources: [],
    });
    expect(findCachedArtist('dz:42', 'catalog')).toMatchObject({
      name: 'Ado',
      picture_url: '/api/img/ado.jpg',
      banner_url: '/api/img/ado-banner.jpg',
    });
    expect(findCachedArtist('42', 'catalog')?.name).toBe('Ado');
    expect(findCachedArtist('42', 'nd')?.name).toBe('ND Artist 42');
    expect(findCachedArtistByName('ado')?.banner_url).toBe('/api/img/ado-banner.jpg');
    expect(findCachedArtistByName('Unknown Artist')).toBeNull();
    expect(findCachedAlbum('555', 'catalog')).toMatchObject({ title: 'Zanmu', artist: 'Ado', year: 2024 });
    expect(findCachedAlbum('42', 'catalog')?.title).toBe('Catalog Album 42');
    expect(findCachedAlbum('42', 'nd')?.title).toBe('ND Album 42');

    queryClient.setQueryData(qk.library.recent(), [
      { kind: 'playlist', to: '/spotify/playlist/123456', title: 'Other Playlist', cover_url: null },
    ]);
    expect(findCachedSpotifyPlaylist('123')).toBeNull();

    queryClient.setQueryData(qk.http('/api/search?q=synth&scope=catalog'), {
      sources: [],
      data: {
        library: [],
        artists: [],
        albums: [],
        tracks: [],
        playlists: [{ id: 'sp-pl-1', title: 'Synthwave Essentials', owner: 'Spotify', cover_url: '/api/img/sp1', total_tracks: 50 }],
        errors: [],
      },
    });
    expect(findCachedSpotifyPlaylist('sp-pl-1')).toMatchObject({
      title: 'Synthwave Essentials',
      owner: 'Spotify',
      total_tracks: 50,
    });

    const me: MeOut = {
      id: 1,
      username: 'fleda',
      is_admin: true,
      role: 'admin',
      permissions: [],
      avatar_url: '/api/img/me.png',
      banner_url: '/api/img/me-banner.png',
      public_music_url: '',
      public_hub_url: '',
      email: null,
      artist_map: true,
    };
    queryClient.setQueryData(qk.social.users(), [
      {
        id: 2,
        username: 'alex',
        role: 'user',
        is_admin: false,
        avatar_url: '/api/img/alex.png',
        bio: 'Hi there',
        online: true,
        last_seen_at: null,
        last_seen_label: 'в сети',
        public_playlists_count: 2,
        liked_count: 10,
        plays_count: 50,
        match_pct: 82,
        top_genres: ['rock'],
      },
    ]);
    expect(findCachedUser('me', me)).toMatchObject({ id: 1, username: 'fleda', banner_url: '/api/img/me-banner.png' });
    expect(findCachedUser(2, me)).toMatchObject({ id: 2, username: 'alex', online: true, bio: 'Hi there' });
  });
});
