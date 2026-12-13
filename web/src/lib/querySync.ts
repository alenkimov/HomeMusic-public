import { listChanged } from './cards';
import { hubEvents } from './events';
import { coalesceInvalidate, queryClient } from './queryClient';
import { qk } from './queryKeys';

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
    if (e.kind === 'playlist') refreshMarks();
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
  const offReconnect = hubEvents.on('reconnect', () => {
    void queryClient.invalidateQueries({ type: 'active' });
  });
  return () => {
    offMarks();
    offLibrary();
    offImport();
    offTidy();
    offSearchHistory();
    offReconnect();
  };
}
