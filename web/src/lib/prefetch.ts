import { api } from '../api/client';
import { queryClient, rememberSnapshot } from './queryClient';
import { qk } from './queryKeys';

function routeData(to: string) {
  if (to === '/liked') return { keep: 'liked', queryKey: qk.library.liked(), load: (s: AbortSignal) => api.ndLiked(s) };
  if (to === '/playlists') return { keep: 'playlists', queryKey: qk.library.playlists(), load: api.playlists };
  const match = /^\/(playlist|album|artist|lib\/artist|lib\/album)\/([^/?#]+)$/.exec(to);
  if (!match) return;
  let id: string;
  try { id = decodeURIComponent(match[2]); } catch { return; }
  switch (match[1]) {
    case 'playlist': return { keep: 'playlist:' + id, queryKey: qk.library.playlist(id), load: (s: AbortSignal) => api.playlist(id, s) };
    case 'lib/album': return { keep: 'nd-album:' + id, queryKey: qk.library.ndAlbum(id), load: (s: AbortSignal) => api.ndAlbum(id, s) };
    case 'lib/artist': return { keep: 'nd-artist:' + id, queryKey: qk.library.ndArtist(id), load: (s: AbortSignal) => api.ndArtist(id, s) };
    case 'artist': return { keep: 'artist:' + id, queryKey: qk.source('artist:' + id, 0), load: (s: AbortSignal) => api.artist(id, s) };
    case 'album': return { keep: 'album:' + id, queryKey: qk.source('album:' + id, 0), load: (s: AbortSignal) => api.album(id, s) };
  }
}

const ignore = () => {};

function warmChunk(to: string) {
  if (import.meta.env.MODE === 'test') return;
  if (to === '/home') return void import('../pages/Home').catch(ignore);
  if (to === '/search' || to.startsWith('/search?')) return void import('../pages/Search').catch(ignore);
  if (to === '/player') return void import('../pages/Player').catch(ignore);
  if (to === '/library' || to === '/liked/albums' || to === '/library/search') return void import('../pages/Library').catch(ignore);
  if (to === '/playlists') return void import('../pages/Playlists').catch(ignore);
  if (to === '/more') return void import('../pages/More').catch(ignore);
  if (to === '/liked' || to.startsWith('/playlist/') || to.startsWith('/lib/') || to.startsWith('/selection/') || to === '/artists') {
    return void import('../pages/MediaLibrary').catch(ignore);
  }
  if (to.startsWith('/album/')) return void import('../pages/Album').catch(ignore);
  if (to.startsWith('/artist/') || to.startsWith('/artist-named/')) return void import('../pages/Artist').catch(ignore);
}

export function warmRoute(to: string) {
  const net = (navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string } }).connection;
  if (!navigator.onLine || net?.saveData || net?.effectiveType?.includes('2g')) return;
  warmChunk(to);
  const route = routeData(to);
  if (!route) return;
  return queryClient.prefetchQuery({
    queryKey: route.queryKey,
    queryFn: async ({ signal }) => {
      const data = await route.load(signal);
      if (!signal.aborted) rememberSnapshot(route.keep, data);
      return data;
    },
  });
}
