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

function canPrefetch(): boolean {
  if (typeof navigator === 'undefined' || !navigator.onLine) return false;
  const net = (navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string } }).connection;
  return !net?.saveData && !net?.effectiveType?.includes('2g');
}

export function warmChunk(rawTo: string) {
  if (import.meta.env.MODE === 'test' || !canPrefetch()) return;
  const to = rawTo.split('?')[0] || '/';
  if (to === '/home' || to === '/') return void import('../pages/Home').catch(ignore);
  if (to === '/search') return void import('../pages/Search').catch(ignore);
  if (to === '/player') return void import('../pages/Player').catch(ignore);
  if (to === '/library' || to === '/liked/albums' || to === '/library/search') return void import('../pages/Library').catch(ignore);
  if (to === '/playlists') return void import('../pages/Playlists').catch(ignore);
  if (to === '/more') return void import('../pages/More').catch(ignore);
  if (to === '/settings') return void import('../pages/Settings').catch(ignore);
  if (to === '/liked' || to.startsWith('/liked/') || to.startsWith('/playlist/') || to.startsWith('/lib/') || to.startsWith('/selection/') || to === '/artists') {
    return void import('../pages/MediaLibrary').catch(ignore);
  }
  if (to.startsWith('/album/')) return void import('../pages/Album').catch(ignore);
  if (to.endsWith('/discography')) return void import('../pages/Discography').catch(ignore);
  if (to.startsWith('/artist/') || to.startsWith('/artist-named/')) return void import('../pages/Artist').catch(ignore);
  if (to === '/subscriptions') return void import('../pages/Subscriptions').catch(ignore);
  if (to === '/discoveries' || to === '/mix' || to.startsWith('/mix/') || to.startsWith('/auto/')) return void import('../pages/ForYou').catch(ignore);
  if (to === '/taste') return void import('../pages/Mix').catch(ignore);
  if (to === '/stats') return void import('../pages/UserProfile').catch(ignore);
  if (to === '/history') return void import('../pages/History').catch(ignore);
  if (to === '/offline') return void import('../pages/Offline').catch(ignore);
  if (to === '/downloads') return void import('../pages/Downloads').catch(ignore);
  if (to.startsWith('/downloads/')) return void import('../pages/DownloadDetail').catch(ignore);
  if (to === '/tags') return void import('../pages/Tags').catch(ignore);
  if (to === '/hidden') return void import('../pages/Hidden').catch(ignore);
  if (to === '/files' || to === '/trash') return void import('../pages/Files').catch(ignore);
  if (to === '/tidy' || to === '/tidy/journal') return void import('../pages/Tidy').catch(ignore);
  if (to === '/tidy/trust') return void import('../pages/TidyTrust').catch(ignore);
  if (to === '/quality') return void import('../pages/Quality').catch(ignore);
  if (to === '/upload') return void import('../pages/Upload').catch(ignore);
  if (to === '/import' || to.startsWith('/import/')) return void import('../pages/Import').catch(ignore);
  if (to === '/integrations') return void import('../pages/Integrations').catch(ignore);
  if (to === '/whats-new' || to === '/admin/about') return void import('../pages/WhatsNew').catch(ignore);
  if (to === '/users') return void import('../pages/Users').catch(ignore);
  if (to.startsWith('/user/')) return void import('../pages/UserProfile').catch(ignore);
  if (to === '/community/map') return void import('../pages/CommunityMap').catch(ignore);
  if (to === '/map' || to.startsWith('/map/')) return void import('../pages/ArtistMapPage').catch(ignore);
  if (to === '/lyrics-sources') return void import('../pages/LyricsSettings').catch(ignore);
  if (to === '/lyrics-lab') return void import('../pages/LyricsLab').catch(ignore);
  if (to === '/admin') return void import('../pages/Admin').catch(ignore);
  if (to === '/admin/backup') return void import('../pages/Backup').catch(ignore);
  if (to === '/admin/outbound') return void import('../pages/Outbound').catch(ignore);
  if (to === '/admin/checks') return void import('../pages/ServiceChecks').catch(ignore);
  if (to === '/admin/insights') return void import('../pages/insights/Overview').catch(ignore);
  if (to === '/admin/taste') return void import('../pages/insights/Matrix').catch(ignore);
  if (to.startsWith('/admin/user/')) return void import('../pages/AdminUser').catch(ignore);
}

let warmedCore = false;

/** Quietly preload primary tab & menu chunks during idle time so first-tap navigations never flash a blank suspense state. */
export function warmCoreChunks() {
  if (warmedCore || import.meta.env.MODE === 'test' || !canPrefetch()) return;
  warmedCore = true;
  const routes = ['/player', '/home', '/search', '/library', '/settings', '/liked', '/playlists', '/subscriptions', '/offline', '/history'];
  let idx = 0;
  const step = () => {
    if (idx >= routes.length || !canPrefetch()) return;
    warmChunk(routes[idx++]);
    window.setTimeout(step, 140);
  };
  if (typeof window.requestIdleCallback === 'function') {
    window.requestIdleCallback(() => step(), { timeout: 2000 });
  } else {
    window.setTimeout(step, 900);
  }
}

export function warmRoute(to: string) {
  if (!canPrefetch()) return;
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
