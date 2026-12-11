import type { ShuffleMode, TrackOut } from '../api/types';
import { needsTrackFile } from './findFile';
import { listenAll } from './listen';
import type { ListenTrack } from './listenTrack';

/** What the page player needs to know about a catalog track. */
export function listenTrack(t: TrackOut & { nd_album_id?: string | null; nd_artist_id?: string | null; nd_artist_ids?: (string | null)[]; page_url?: string | null }): ListenTrack {
  // every credited artist with the page it opens, as a track's row has them: the catalog's, else the library's
  const credited = t.artists?.length ? t.artists : [t.artist];
  const artists = credited.map((name, i) => {
    const ref = t.artist_refs?.[i] ?? (name === t.artist ? t.artist_ref : null);
    const nd = t.nd_artist_ids?.[i] ?? (credited.length === 1 ? t.nd_artist_id : null);
    const id = t.hub_artist_ids?.[i] ?? (name === t.artist ? t.hub_artist_id : null);
    return { name, ...(ref ? { ref } : {}), ...(nd ? { nd } : {}), ...(id ? { id } : {}) };
  });
  return {
    ref: t.ref,
    nd_song_id: t.nd_song_id,
    library_track_id: t.library_track_id,
    file: t.file,
    verified_audio_ref: t.verified_audio_ref,
    title: t.title,
    artist: t.artists?.length ? t.artists.join(', ') : t.artist,
    cover_url: t.cover_url,
    cover_small_url: t.cover_small_url,
    page_url: t.page_url,
    album_ref: t.album_ref,
    release_id: t.release_id,
    nd_album_id: t.nd_album_id,
    nd_artist_id: t.nd_artist_id,
    artist_ref: t.artist_ref,
    hub_artist_id: t.hub_artist_id,
    artists,
    album: t.album_title ?? undefined,
    isrc: t.isrc ?? undefined,
    year: t.release_date ? Number(t.release_date.slice(0, 4)) || undefined : undefined,
    duration_s: t.duration_s,
    spotify_plays: t.spotify_plays,
    ...(needsTrackFile(t) ? { unavailable: true } : {}),
  };
}

/** «Слушать» / «Перемешать» of a whole list (an album, a playlist, «Любимое»). */
export function playAll(
  list: readonly TrackOut[],
  opts: {
    shuffle?: boolean;
    shuffleMode?: ShuffleMode;
    context?: string;
    listId?: string | null;
    page?: string;
    unshuffledOrder?: readonly TrackOut[] | null;
    skipArtistExpand?: boolean;
  } = {},
) {
  if (!list.length) return;
  listenAll(list.map(listenTrack), {
    ...opts,
    unshuffledOrder: opts.unshuffledOrder ? opts.unshuffledOrder.map(listenTrack) : opts.unshuffledOrder,
  });
}
