import type { TrackOut } from '../api/types';
import type { ListSort } from '../components/catalog';
import type { Found } from '../components/ListSearch';
import { parseTime } from './format';

/** The rows of a list by «Дата добавления» / column sort (`sort`: null — the list's own order); each keeps its place
 * in the list. Tracks of one moment (an import) keep the list's order, undated ones go last. */
export function byAdded<T extends { t: TrackOut; i: number }>(
  list: T[],
  sort: ListSort,
  counts?: Record<string, number>,
): T[] {
  if (!sort) return list;
  const playsOf = (id?: string | null) => (id && counts ? (counts[id] ?? 0) : 0);
  if (sort === 'most' || sort === 'least') {
    return list.toSorted(
      (a, b) => (playsOf(b.t.nd_song_id) - playsOf(a.t.nd_song_id)) * (sort === 'most' ? 1 : -1) || a.i - b.i,
    );
  }
  if (sort !== 'new' && sort !== 'old') {
    const field = sort.replace(/^-/, '').replace(/^album$/, 'album_title') as
      | 'duration'
      | 'title'
      | 'artist'
      | 'album_title';
    const direction = sort.startsWith('-') ? -1 : 1;
    const collator = new Intl.Collator('ru', { numeric: true, sensitivity: 'base' });
    return list.toSorted(({ t: a }, { t: b }) =>
      direction *
      (field === 'duration'
        ? (a.duration_s ?? 0) - (b.duration_s ?? 0)
        : collator.compare(a[field] ?? '', b[field] ?? '')),
    );
  }
  const at = (t: TrackOut) => (t.added_at ? parseTime(t.added_at).getTime() : NaN);
  return list.toSorted((a, b) => {
    const x = at(a.t);
    const y = at(b.t);
    if (Number.isNaN(x) || Number.isNaN(y)) return Number.isNaN(x) === Number.isNaN(y) ? a.i - b.i : Number.isNaN(x) ? 1 : -1;
    return (sort === 'new' ? y - x : x - y) || a.i - b.i;
  });
}

export function splitDisplayedRows<T extends TrackOut>(
  tracks: readonly T[],
  found: Found[] | null | undefined,
  sort: ListSort,
  sortCounts?: Record<string, number>,
) {
  const ranked = Boolean(found?.some((f) => f.ranked));
  if (!found) {
    return {
      ranked: false,
      primary: byAdded(tracks.map((t, i) => ({ t, i, line: undefined as string | undefined })), sort, sortCounts),
      lyrics: [] as Array<{ t: T; i: number; line: string }>,
    };
  }
  const meta: Array<{ t: T; i: number; line: undefined }> = [];
  const text: Array<{ t: T; i: number; line: string }> = [];
  for (const f of found) {
    const t = tracks[f.index];
    if (!t) continue;
    if (f.line !== undefined) text.push({ t, i: f.index, line: f.line });
    else meta.push({ t, i: f.index, line: undefined });
  }
  return {
    ranked,
    primary: ranked ? meta : byAdded(meta, sort, sortCounts),
    lyrics: text,
  };
}

/** Canonical displayed order shared by `SongList` rows and the page ▶ button (`ListBar`/`PlaylistHero`). */
export function orderedDisplayedTracks<T extends TrackOut>(
  tracks: readonly T[],
  found: Found[] | null | undefined,
  sort: ListSort,
  sortCounts?: Record<string, number>,
): readonly T[] {
  if (!found && !sort) return tracks;
  const { primary, lyrics } = splitDisplayedRows(tracks, found, sort, sortCounts);
  return lyrics.length ? [...primary, ...lyrics].map(({ t }) => t) : primary.map(({ t }) => t);
}
