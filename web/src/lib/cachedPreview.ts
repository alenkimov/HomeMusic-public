import type {
  AlbumOut,
  ArtistPageOut,
  CatalogArtist,
  CatalogPlaylist,
  MeOut,
  NdAlbumOut,
  NdArtistOut,
  NdLikedOut,
  PlaylistOut,
  PlaylistPageOut,
  RecentPlaceOut,
  ReleasesOut,
  SearchOut,
  SearchSnapshot,
  TasteOnboardingOut,
  TrackOut,
  UserCardOut,
  UserProfileOut,
  UserRole,
} from '../api/types';
import { getListenState } from './listenState';
import { effectiveRole } from './permissions';
import { getSnapshot, queryClient } from './queryClient';
import { qk } from './queryKeys';
import { enc } from './router';
import type { TagSelection } from './tags';

export interface CachedPlaylistPreview {
  id: string;
  name: string;
  cover_url: string | null;
  banner_url?: string | null;
  song_count: number;
  pending_count?: number;
  kind?: string;
  owners?: PlaylistOut['owners'];
  editable?: boolean;
  owner_name?: string | null;
}

export interface CachedAlbumPreview {
  title: string;
  artist?: string;
  cover_url?: string | null;
  year?: number | null;
  record_type?: string | null;
  artist_ref?: string | null;
  hub_artist_id?: number | null;
  nd_album_id?: string | null;
}

export interface CachedArtistPreview {
  name: string;
  picture_url?: string | null;
  banner_url?: string | null;
}

export interface CachedSpotifyPlaylistPreview {
  title: string;
  cover_url?: string | null;
  owner?: string | null;
  total_tracks?: number | null;
}

export interface CachedUserPreview {
  id: number;
  username: string;
  avatar_url?: string | null;
  banner_url?: string | null;
  role?: UserRole;
  online?: boolean;
  bio?: string | null;
}

function isObjectRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function isArtistPageOut(value: unknown): value is ArtistPageOut {
  return (
    isObjectRecord(value) &&
    isObjectRecord(value.artist) &&
    Array.isArray(value.top_tracks) &&
    Array.isArray(value.albums) &&
    Array.isArray(value.singles) &&
    Array.isArray(value.compilations)
  );
}

function isSearchSnapshot(value: unknown): value is SearchSnapshot {
  return isObjectRecord(value) && Array.isArray(value.sources);
}

function isSearchOut(value: unknown): value is SearchOut {
  return (
    isObjectRecord(value) &&
    Array.isArray(value.artists) &&
    Array.isArray(value.albums) &&
    Array.isArray(value.tracks)
  );
}

export type CachedScope = 'catalog' | 'nd';

function matchesAlbumTrack(
  t: TrackOut & { nd_album_id?: string | null },
  refOrId: string,
  scope: CachedScope,
): boolean {
  if (scope === 'nd') return t.nd_album_id === refOrId;
  return t.album_ref === refOrId || (t.release_id != null && String(t.release_id) === refOrId);
}

function albumFromTrack(t: TrackOut & { nd_album_id?: string | null }): CachedAlbumPreview | null {
  if (!t.album_title) return null;
  return {
    title: t.album_title,
    artist: t.artist,
    cover_url: t.cover_url ?? t.cover_small_url,
    artist_ref: t.artist_ref ?? null,
    hub_artist_id: t.hub_artist_id ?? null,
    nd_album_id: t.nd_album_id ?? null,
  };
}

function albumFromAlbumOut(a: AlbumOut): CachedAlbumPreview {
  const year = a.year ?? (a.release_date ? Number(a.release_date.slice(0, 4)) : null);
  return {
    title: a.title,
    artist: a.artist,
    cover_url: a.cover_url ?? a.cover_small_url,
    year: Number.isFinite(year) ? year : null,
    record_type: a.record_type,
    artist_ref: a.artist_ref ?? null,
    hub_artist_id: a.hub_artist_id ?? null,
  };
}

function matchesAlbumOut(a: AlbumOut, refOrId: string): boolean {
  return a.ref === refOrId || (a.release_id != null && String(a.release_id) === refOrId);
}

function matchesArtist(a: CatalogArtist, refOrId: string): boolean {
  return a.ref === refOrId || (a.hub_artist_id != null && String(a.hub_artist_id) === refOrId);
}

export function findCachedPlaylist(id: string): CachedPlaylistPreview | null {
  const list =
    queryClient.getQueryData<PlaylistOut[]>(qk.library.playlists()) ??
    getSnapshot<PlaylistOut[]>('playlists');
  const direct = list?.find((p) => p.id === id);
  if (direct) return direct;

  for (const [, profile] of queryClient.getQueriesData<UserProfileOut>({ queryKey: ['social', 'profile'] })) {
    const match = profile?.playlists?.find((p) => p.id === id);
    if (match) return match;
  }

  const recent =
    queryClient.getQueryData<RecentPlaceOut[]>(qk.library.recent()) ??
    getSnapshot<RecentPlaceOut[]>('home-recent');
  const encodedPath = `/playlist/${enc(id)}`;
  const rawPath = `/playlist/${id}`;
  const recentHit = recent?.find((item) => item.to === encodedPath || item.to === rawPath);
  if (recentHit) {
    return {
      id,
      name: recentHit.title,
      cover_url: recentHit.cover_url ?? null,
      song_count: 0,
    };
  }
  return null;
}

export function findCachedSelection(id: string): TagSelection | null {
  const list =
    queryClient.getQueryData<TagSelection[]>(qk.library.selections()) ??
    getSnapshot<TagSelection[]>('selections');
  return list?.find((s) => String(s.id) === id) ?? null;
}

export function findCachedAlbum(refOrId: string, scope: CachedScope): CachedAlbumPreview | null {
  const listenTrack = getListenState().track;
  const listenMatch =
    listenTrack?.album &&
    (scope === 'nd'
      ? listenTrack.nd_album_id === refOrId
      : listenTrack.album_ref === refOrId ||
        (listenTrack.release_id != null && String(listenTrack.release_id) === refOrId));
  if (listenMatch && listenTrack?.album) {
    return {
      title: listenTrack.album,
      artist: listenTrack.artist,
      cover_url: listenTrack.cover_url ?? listenTrack.cover_small_url,
      year: listenTrack.year ?? null,
      artist_ref: listenTrack.artist_ref ?? null,
      hub_artist_id: listenTrack.hub_artist_id ?? null,
      nd_album_id: listenTrack.nd_album_id ?? null,
    };
  }

  if (scope === 'nd') {
    const ndAlbums = queryClient.getQueryData<NdAlbumOut[]>(qk.library.ndAlbums());
    const ndHit = ndAlbums?.find((a) => a.id === refOrId);
    if (ndHit) {
      return {
        title: ndHit.title,
        artist: ndHit.artist,
        cover_url: ndHit.cover_url ?? null,
        year: ndHit.year ?? null,
        nd_album_id: ndHit.id,
      };
    }
  } else {
    const releases =
      queryClient.getQueryData<ReleasesOut>(qk.library.releases()) ??
      getSnapshot<ReleasesOut>('releases');
    const releaseHit = releases?.items.find((r) => r.album_ref === refOrId);
    if (releaseHit) {
      const year = releaseHit.release_date ? Number(releaseHit.release_date.slice(0, 4)) : null;
      return {
        title: releaseHit.title,
        artist: releaseHit.artist,
        cover_url: releaseHit.cover_url ?? null,
        year: Number.isFinite(year) ? year : null,
        record_type: releaseHit.record_type,
        artist_ref: releaseHit.artist_ref,
      };
    }

    for (const [, data] of queryClient.getQueriesData<unknown>({ queryKey: ['source'] })) {
      if (!isArtistPageOut(data)) continue;
      const albumHit = [...data.albums, ...data.singles, ...data.compilations].find((a) => matchesAlbumOut(a, refOrId));
      if (albumHit) return albumFromAlbumOut(albumHit);
      const trackHit = data.top_tracks.find((t) => matchesAlbumTrack(t, refOrId, scope));
      if (trackHit) {
        const preview = albumFromTrack(trackHit);
        if (preview) return preview;
      }
    }

    for (const [, snap] of queryClient.getQueriesData<unknown>({ queryKey: ['http'] })) {
      if (!isSearchSnapshot(snap) || !isSearchOut(snap.data)) continue;
      const albumHit = snap.data.albums.find((a) => matchesAlbumOut(a, refOrId));
      if (albumHit) return albumFromAlbumOut(albumHit);
      const trackHit = snap.data.tracks.find((t) => matchesAlbumTrack(t, refOrId, scope));
      if (trackHit) {
        const preview = albumFromTrack(trackHit);
        if (preview) return preview;
      }
    }
  }

  const liked =
    queryClient.getQueryData<NdLikedOut>(qk.library.liked()) ??
    getSnapshot<NdLikedOut>('liked');
  const likedTrack = liked?.songs.find((t) => matchesAlbumTrack(t, refOrId, scope));
  if (likedTrack) {
    const preview = albumFromTrack(likedTrack);
    if (preview) return preview;
  }

  for (const [, pl] of queryClient.getQueriesData<PlaylistPageOut>({ queryKey: ['library', 'playlist'] })) {
    const plTrack = pl?.tracks.find((t) => matchesAlbumTrack(t, refOrId, scope));
    if (plTrack) {
      const preview = albumFromTrack(plTrack);
      if (preview) return preview;
    }
  }

  const recent =
    queryClient.getQueryData<RecentPlaceOut[]>(qk.library.recent()) ??
    getSnapshot<RecentPlaceOut[]>('home-recent');
  const recentPrefix = scope === 'nd' ? '/lib/album' : '/album';
  const recentHit = recent?.find(
    (item) => item.to === `${recentPrefix}/${enc(refOrId)}` || item.to === `${recentPrefix}/${refOrId}`,
  );
  if (recentHit) {
    return { title: recentHit.title, cover_url: recentHit.cover_url ?? null };
  }

  return null;
}

export function findCachedArtist(refOrId: string, scope: CachedScope): CachedArtistPreview | null {
  const listenTrack = getListenState().track;
  if (listenTrack) {
    if (scope === 'nd') {
      if (listenTrack.nd_artist_id === refOrId) return { name: listenTrack.artist };
      const credited = listenTrack.artists?.find((a) => a.nd === refOrId);
      if (credited?.name) return { name: credited.name };
    } else {
      if (
        listenTrack.artist_ref === refOrId ||
        (listenTrack.hub_artist_id != null && String(listenTrack.hub_artist_id) === refOrId)
      ) {
        return { name: listenTrack.artist };
      }
      const credited = listenTrack.artists?.find(
        (a) => a.ref === refOrId || (a.id != null && String(a.id) === refOrId),
      );
      if (credited?.name) return { name: credited.name };
    }
  }

  if (scope === 'nd') {
    const ndArtists =
      queryClient.getQueryData<NdArtistOut[]>(qk.library.ndArtists()) ??
      getSnapshot<NdArtistOut[]>('nd-artists');
    const ndHit = ndArtists?.find((a) => a.id === refOrId);
    if (ndHit) return { name: ndHit.name, picture_url: ndHit.cover_url ?? null };
  } else {
    for (const [, data] of queryClient.getQueriesData<unknown>({ queryKey: ['source'] })) {
      if (!isArtistPageOut(data)) continue;
      if (matchesArtist(data.artist, refOrId)) {
        return {
          name: data.artist.name,
          picture_url: data.artist.picture_url ?? data.artist.picture_small_url ?? null,
          banner_url: data.banner_url ?? null,
        };
      }
    }

    for (const [, similar] of queryClient.getQueriesData<CatalogArtist[]>({ queryKey: ['catalog', 'artist', 'similar'] })) {
      const hit = similar?.find((a) => matchesArtist(a, refOrId));
      if (hit) return { name: hit.name, picture_url: hit.picture_url ?? hit.picture_small_url ?? null };
    }

    for (const [, onboarding] of queryClient.getQueriesData<TasteOnboardingOut>({ queryKey: ['forYou', 'onboarding'] })) {
      const hit = onboarding?.suggestions?.find((a) => matchesArtist(a, refOrId));
      if (hit) return { name: hit.name, picture_url: hit.picture_url ?? hit.picture_small_url ?? null };
      const selectedHit = onboarding?.selected?.find((a) => a.ref === refOrId);
      if (selectedHit) return { name: selectedHit.name };
    }

    for (const [, snap] of queryClient.getQueriesData<unknown>({ queryKey: ['http'] })) {
      if (!isSearchSnapshot(snap) || !isSearchOut(snap.data)) continue;
      const hit = snap.data.artists.find((a) => matchesArtist(a, refOrId));
      if (hit) return { name: hit.name, picture_url: hit.picture_url ?? hit.picture_small_url ?? null };
    }

    const releases =
      queryClient.getQueryData<ReleasesOut>(qk.library.releases()) ??
      getSnapshot<ReleasesOut>('releases');
    const releaseHit = releases?.items.find((r) => r.artist_ref === refOrId);
    if (releaseHit) return { name: releaseHit.artist };
  }

  const recent =
    queryClient.getQueryData<RecentPlaceOut[]>(qk.library.recent()) ??
    getSnapshot<RecentPlaceOut[]>('home-recent');
  const recentPrefix = scope === 'nd' ? '/lib/artist' : '/artist';
  const recentHit = recent?.find(
    (item) => item.to === `${recentPrefix}/${enc(refOrId)}` || item.to === `${recentPrefix}/${refOrId}`,
  );
  if (recentHit) return { name: recentHit.title, picture_url: recentHit.cover_url ?? null };

  return null;
}

export function findCachedArtistByName(name: string): CachedArtistPreview | null {
  const needle = name.trim().toLocaleLowerCase('ru');
  if (!needle) return null;

  for (const [, data] of queryClient.getQueriesData<unknown>({ queryKey: ['source'] })) {
    if (!isArtistPageOut(data)) continue;
    if (data.artist.name.trim().toLocaleLowerCase('ru') === needle) {
      return {
        name: data.artist.name,
        picture_url: data.artist.picture_url ?? data.artist.picture_small_url ?? null,
        banner_url: data.banner_url ?? null,
      };
    }
  }

  const ndArtists =
    queryClient.getQueryData<NdArtistOut[]>(qk.library.ndArtists()) ??
    getSnapshot<NdArtistOut[]>('nd-artists');
  const ndHit = ndArtists?.find((a) => a.name.trim().toLocaleLowerCase('ru') === needle);
  if (ndHit) return { name: ndHit.name, picture_url: ndHit.cover_url ?? null };

  for (const [, snap] of queryClient.getQueriesData<unknown>({ queryKey: ['http'] })) {
    if (!isSearchSnapshot(snap) || !isSearchOut(snap.data)) continue;
    const hit = snap.data.artists.find((a) => a.name.trim().toLocaleLowerCase('ru') === needle);
    if (hit) return { name: hit.name, picture_url: hit.picture_url ?? hit.picture_small_url ?? null };
  }

  return null;
}

function matchesSpRoute(to: string, p: string): boolean {
  return to === p || to.startsWith(`${p}?`) || to.startsWith(`${p}/`);
}

export function findCachedSpotifyPlaylist(id: string): CachedSpotifyPlaylistPreview | null {
  for (const [, snap] of queryClient.getQueriesData<unknown>({ queryKey: ['http'] })) {
    if (!isSearchSnapshot(snap) || !isSearchOut(snap.data)) continue;
    const hit: CatalogPlaylist | undefined = snap.data.playlists?.find((p) => p.id === id);
    if (hit) {
      return {
        title: hit.title,
        cover_url: hit.cover_url ?? null,
        owner: hit.owner ?? null,
        total_tracks: hit.total_tracks ?? null,
      };
    }
  }

  const recent =
    queryClient.getQueryData<RecentPlaceOut[]>(qk.library.recent()) ??
    getSnapshot<RecentPlaceOut[]>('home-recent');
  const prefix = `/spotify/playlist/${enc(id)}`;
  const rawPrefix = `/spotify/playlist/${id}`;
  const recentHit = recent?.find((item) => matchesSpRoute(item.to, prefix) || matchesSpRoute(item.to, rawPrefix));
  if (recentHit) {
    return { title: recentHit.title, cover_url: recentHit.cover_url ?? null };
  }
  return null;
}

export function findCachedUser(id: number | 'me', me: MeOut): CachedUserPreview | null {
  if (id === 'me' || id === me.id) {
    return {
      id: me.id,
      username: me.username,
      avatar_url: me.avatar_url ?? null,
      banner_url: me.banner_url ?? null,
      role: effectiveRole(me),
      online: true,
    };
  }
  const users =
    queryClient.getQueryData<UserCardOut[]>(qk.social.users()) ??
    getSnapshot<UserCardOut[]>('social:users');
  const hit = users?.find((u) => u.id === id);
  if (!hit) return null;
  return {
    id: hit.id,
    username: hit.username,
    avatar_url: hit.avatar_url ?? null,
    role: hit.role,
    online: hit.online,
    bio: hit.bio ?? null,
  };
}
