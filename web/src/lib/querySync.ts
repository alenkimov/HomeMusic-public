import { listChanged } from './cards';
import { retryPendingEnrichment } from './enrichmentStore';
import { hubEvents } from './events';
import { coalesceInvalidate, queryClient } from './queryClient';
import { qk } from './queryKeys';

// Mark a changed list stale even when it is off-screen. Only active pages need a background refresh.
export function refreshPlaylist(id?: string | null) {
  const key = id ? qk.library.playlist(id) : ['library', 'playlist'];
  void queryClient.invalidateQueries({ queryKey: key, type: 'inactive', refetchType: 'none' });
  coalesceInvalidate('playlist:' + (id ?? '*'), key, 400);
}

/** Central SSE → TanStack Query invalidation bridge (`docs/adr/0004-web-query-cache.md`).
 * Coalesces burst events during bulk imports/transfers so pages refetch once per burst instead of per track. */
export function startQuerySync(): () => void {
  const refreshMarks = () => coalesceInvalidate('library:marks', qk.library.marks);
  const offMarks = hubEvents.on('library_marks', refreshMarks);
  const offLibrary = hubEvents.on('library', (e) => {
    if (e.kind === 'releases') {
      coalesceInvalidate('library:releases', qk.library.releases(), 400);
      return;
    }
    if (e.kind === 'playlist') {
      refreshMarks();
      refreshPlaylist(e.playlist_id);
    }
    coalesceInvalidate('library:playlists', qk.library.playlists());
    if (listChanged(e)) coalesceInvalidate('library:selections', qk.library.selections());
    coalesceInvalidate('library:home', qk.library.home());
    coalesceInvalidate('library:files', qk.library.files());
    coalesceInvalidate('library:nd-artists', qk.library.ndArtists());
    coalesceInvalidate('library:nd-albums', qk.library.ndAlbums());
    coalesceInvalidate('library:nd-artist', ['library', 'nd-artist']);
    coalesceInvalidate('library:nd-album', ['library', 'nd-album']);
    if (listChanged(e)) {
      coalesceInvalidate('library:liked', qk.library.likedRoot);
    }
  });
  const offImport = hubEvents.on('import', () => {
    refreshPlaylist();
    coalesceInvalidate('imports', qk.imports.all);
    coalesceInvalidate('library:playlists', qk.library.playlists());
    coalesceInvalidate('library:liked', qk.library.likedRoot);
  });
  const offTidy = hubEvents.on('tidy', (e) => {
    if (e.kind === 'checked') coalesceInvalidate('tidy', qk.tidy.all);
    else if (e.kind === 'answered') void queryClient.invalidateQueries({ queryKey: qk.tidy.all });
  });
  const offSearchHistory = hubEvents.on('search_history', () => {
    void queryClient.invalidateQueries({ queryKey: qk.search.history() });
  });
  const offAppearance = hubEvents.on('appearance', () => {
    void queryClient.invalidateQueries({ queryKey: ['appearance'] });
  });
  const offTaste = hubEvents.on('taste', () => {
    void queryClient.invalidateQueries({ queryKey: qk.system.tasteExclusions() });
    coalesceInvalidate('forYou', qk.forYou.all);
    coalesceInvalidate('stats', qk.stats.all);
    coalesceInvalidate('insights', qk.insights.all);
    coalesceInvalidate('social', qk.social.all);
  });
  const pendingTrackIds = new Set<number>();
  let retryAll = false;
  let enrichmentTimer: ReturnType<typeof setTimeout> | undefined;
  const flushEnrichmentRetry = () => {
    enrichmentTimer = undefined;
    const full = retryAll;
    const snapshot = new Set(pendingTrackIds);
    pendingTrackIds.clear();
    retryAll = false;
    void retryPendingEnrichment(full ? undefined : snapshot);
  };
  const scheduleEnrichmentRetry = (trackId?: number) => {
    if (typeof trackId === 'number') pendingTrackIds.add(trackId);
    else retryAll = true;
    if (enrichmentTimer !== undefined) return;
    enrichmentTimer = setTimeout(flushEnrichmentRetry, 500);
  };
  const offReconnect = hubEvents.on('reconnect', () => {
    void queryClient.invalidateQueries({ queryKey: ['library'], type: 'inactive', refetchType: 'none' });
    void queryClient.invalidateQueries({ type: 'active' });
    scheduleEnrichmentRetry();
  });
  const offEnrichment = hubEvents.on('enrichment', (ev) => {
    scheduleEnrichmentRetry(ev.track_id);
  });
  return () => {
    offMarks();
    offLibrary();
    offImport();
    offTidy();
    offSearchHistory();
    offAppearance();
    offTaste();
    offReconnect();
    offEnrichment();
    pendingTrackIds.clear();
    retryAll = false;
    if (enrichmentTimer !== undefined) clearTimeout(enrichmentTimer);
  };
}
