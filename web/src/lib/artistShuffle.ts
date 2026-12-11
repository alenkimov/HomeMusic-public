import { api } from '../api/client';
import type { ArtistTracksOut, TrackOut } from '../api/types';
import { hubEvents } from './events';
import { getListenState, mergeUpcomingShuffled, registerArtistShuffleExpand } from './listen';
import { listenTrack, playAll } from './playList';
import { getListShuffle } from './playbackModes';
import { queryClient } from './queryClient';
import { qk } from './queryKeys';
import { hubReachable } from './reach';

/** Artist playback coordinator:
 * - Shuffle OFF -> plays the artist's popular tracks (`topTracks`) in popularity order.
 * - Shuffle ON -> draws from every playable deduplicated track across the artist's albums, singles, and EPs
 *   (`GET /api/catalog/artist/{ref}/tracks`), while keeping `topTracks` as the unshuffled base so toggling shuffle
 *   OFF returns cleanly to the popularity list.
 * - On first-ever visits where the Hub's background `catalog_discography` job is still fetching album tracklists
 *   (`complete: false`), playback starts immediately with what is already known and seamlessly merges the rest into
 *   the shuffled upcoming queue as soon as the `artist` SSE event arrives. */

const TRACKS_STALE_MS = 10 * 60 * 1000;
const FAST_WAIT_MS = 1200;

let activeWatcher: (() => void) | null = null;

function stopWatcher() {
  activeWatcher?.();
  activeWatcher = null;
}

function fetchArtistTracks(ref: string, force = false): Promise<ArtistTracksOut> {
  if (force) {
    return queryClient.fetchQuery({
      queryKey: qk.catalog.artistTracks(ref),
      queryFn: ({ signal }) => api.artistTracks(ref, signal),
      staleTime: 0,
    });
  }
  return queryClient.fetchQuery({
    queryKey: qk.catalog.artistTracks(ref),
    queryFn: ({ signal }) => api.artistTracks(ref, signal),
    staleTime: TRACKS_STALE_MS,
  });
}

/** Quietly warm the artist's deduplicated discography track cache while viewing their page. */
export function prefetchArtistTracks(ref: string) {
  if (!ref || !hubReachable()) return;
  void queryClient.prefetchQuery({
    queryKey: qk.catalog.artistTracks(ref),
    queryFn: ({ signal }) => api.artistTracks(ref, signal),
    staleTime: TRACKS_STALE_MS,
  });
}

function watchDiscographyCompletion(ref: string, listId: string, artistId: number | null) {
  stopWatcher();
  const off = hubEvents.on('artist', (e) => {
    const st = getListenState();
    if (st.listId !== listId || !st.shuffle) return stopWatcher();
    if (artistId != null && e.id !== artistId && !e.refs.includes(ref)) return;
    void fetchArtistTracks(ref, true).then((res) => {
      if (res.tracks.length) mergeUpcomingShuffled(res.tracks.map(listenTrack), listId);
      if (res.complete) stopWatcher();
    }, () => undefined);
  });
  activeWatcher = off;
}

/** Expand an active artist queue with the full discography (called when toggling shuffle ON mid-playback or tapping
 * a specific track while artist shuffle is already enabled). */
export function expandActiveArtistShuffle(ref: string, listId: string) {
  if (!ref || !hubReachable()) return;
  void fetchArtistTracks(ref).then((res) => {
    const st = getListenState();
    if (st.listId !== listId || !st.shuffle) return;
    if (res.tracks.length) mergeUpcomingShuffled(res.tracks.map(listenTrack), listId);
    if (!res.complete) watchDiscographyCompletion(ref, listId, res.artist_id ?? null);
  }, () => undefined);
}

/** Play an artist from ▶ (Hero or ListBar): popular order when shuffle is OFF, full discography when shuffle is ON. */
export async function playArtist(ref: string, listId: string, topTracks: readonly TrackOut[], page?: string) {
  const mode = getListShuffle(listId, 'artist');
  if (mode === 'off') {
    stopWatcher();
    playAll(topTracks, { context: 'artist', listId, page, shuffleMode: 'off' });
    return;
  }

  if (!hubReachable()) {
    playAll(topTracks, { context: 'artist', listId, page, shuffleMode: 'on', unshuffledOrder: topTracks, skipArtistExpand: true });
    return;
  }

  const cached = queryClient.getQueryData<ArtistTracksOut>(qk.catalog.artistTracks(ref));
  if (cached?.tracks.length) {
    playAll(cached.tracks, { context: 'artist', listId, page, shuffleMode: 'on', unshuffledOrder: topTracks, skipArtistExpand: true });
    if (!cached.complete) watchDiscographyCompletion(ref, listId, cached.artist_id ?? null);
    return;
  }

  // Wait briefly for the fast DB query (~50–150ms when discography is cached); if slow, start immediately and merge.
  const req = fetchArtistTracks(ref).catch((e) => {
    console.debug('artist tracks fetch failed', e);
    return null;
  });
  const fast = await Promise.race([
    req,
    new Promise<null>((resolve) => window.setTimeout(() => resolve(null), FAST_WAIT_MS)),
  ]);
  if (fast?.tracks.length) {
    playAll(fast.tracks, { context: 'artist', listId, page, shuffleMode: 'on', unshuffledOrder: topTracks, skipArtistExpand: true });
    if (!fast.complete) watchDiscographyCompletion(ref, listId, fast.artist_id ?? null);
    return;
  }

  // Fallback: start immediately with top tracks and merge full discography once the request resolves.
  playAll(topTracks, { context: 'artist', listId, page, shuffleMode: 'on', unshuffledOrder: topTracks, skipArtistExpand: true });
  void req.then((res) => {
    if (!res) return;
    const st = getListenState();
    if (st.listId !== listId || !st.shuffle) return;
    if (res.tracks.length) mergeUpcomingShuffled(res.tracks.map(listenTrack), listId);
    if (!res.complete) watchDiscographyCompletion(ref, listId, res.artist_id ?? null);
  });
}

registerArtistShuffleExpand(expandActiveArtistShuffle);
