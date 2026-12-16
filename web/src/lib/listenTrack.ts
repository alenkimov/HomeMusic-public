import type { FileOut } from '../api/types';

/** A track as the player plays it — of the library, of a catalog, of a wave, an upload — and who is credited on it. */

export interface ListenTrack {
  ref: string;
  /** the library song, when the track is one: the Hub knows a playlist's song by this id (`idOf`) */
  nd_song_id?: string | null;
  /** the Hub's track, if the Hub knows the song: what tags and playlists go by (`lib/tags.ts` `tagKey`) */
  library_track_id?: number | null;
  /** a recommendation of the smart shuffle (`lib/smartShuffle.ts`): ✨ in the player and the queue; `label` — «Рекомендация
   * на основе …», `session` — the Hub's session (its events carry the context `smart:<session>`) */
  rec?: { label: string; session: string; liked?: boolean } | null;
  /** Similar track appended automatically after a finite list ends (`lib/autoplay.ts`). */
  autoplay?: { session: string; label: string } | null;
  /** The current track came from the manual queue. Pending manual entries are kept separately. */
  queued?: boolean;
  /** an owned track: its file as the list knows it — which one (`FileOut.uid`: a kept copy of another file is not
   * played, `keptPlays`), where it came from, what it is (shown until the Hub says what plays) */
  file?: FileOut | null;
  verified_audio_ref?: string | null;
  title: string;
  artist: string;
  cover_url?: string | null;
  page_url?: string | null;
  /** the small cover for the mini player (the system notification keeps the big one) */
  cover_small_url?: string | null;
  album_ref?: string | null;
  release_id?: number | null;
  artist_ref?: string | null;
  /** the library's album and artist of the song (Navidrome's): where «Перейти к альбому» goes when the catalog has none */
  nd_album_id?: string | null;
  nd_artist_id?: string | null;
  hub_artist_id?: number | null;
  /** every credited artist, with the page each opens: the catalog's (`ref`) when the Hub knows it, else the library's
   * (`nd`: Navidrome's artist) — `artistTo` */
  artists?: { name: string; ref?: string | null; nd?: string | null; id?: number | null }[] | null;
  album?: string | null;
  isrc?: string | null;
  year?: number | null;
  duration_s?: number | null;
  spotify_plays?: number | null;
  /** The track has no file anywhere (`needsTrackFile`): skipped when stepping through the queue. */
  unavailable?: boolean;
}

/** A file on «Загрузить файлы» that is played before it is brought in (`up:<upload>`): it is no track of the library
 * or of the catalog yet, so nothing is done with it but listening — the players show none of a track's buttons (keep,
 * tags, share, the menu). */
export const isUpload = (t: { ref: string } | null | undefined): boolean => !!t?.ref.startsWith('up:');

/** The page of a credited artist of a playing track: the catalog's when the track says which (`ref`), the library's
 * (`nd`), else the one found by the name (`pages/Artist.tsx`, `ArtistNamedPage`) — a wave, a recommendation or a
 * line of the history names its artists and nothing more. Null: there is not even a name. */
export const artistTo = (a: { name?: string | null; ref?: string | null; nd?: string | null; id?: number | null }): string | null =>
  a.id || a.ref ? `/artist/${encodeURIComponent(a.id ?? a.ref ?? '')}` : a.nd ? `/lib/artist/${encodeURIComponent(a.nd)}` : a.name?.trim() ? `/artist-named/${encodeURIComponent(a.name.trim())}` : null;

/** Everyone credited on a playing track, each with what opens their page (`artistTo`). A track that names its
 * artists one by one says so itself; one that has only a line of them («Eliminate, fussy» — a wave's, a line of the
 * history) is read by its commas, the first being the one its `artist_ref` is of. */
export function creditedOf(t: Pick<ListenTrack, 'artist' | 'artist_ref' | 'artists' | 'hub_artist_id'>): NonNullable<ListenTrack['artists']> {
  if (t.artists?.length) return t.artists;
  const names = t.artist.split(',').map((x) => x.trim()).filter(Boolean);
  return (names.length ? names : [t.artist]).map((name, i) => ({ name, ...(i === 0 && t.artist_ref ? { ref: t.artist_ref } : {}),
    ...(i === 0 && t.hub_artist_id ? { id: t.hub_artist_id } : {}) }));
}
