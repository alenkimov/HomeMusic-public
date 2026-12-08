import type { AlbumOut } from '../api/types';
import { catalogService } from '../components/CatalogSourceMarks';

const CYRILLIC = /[\u0400-\u04FF]/;

export type ClutterAlbum = Pick<AlbumOut, 'ref' | 'source' | 'id' | 'title'> & {
  found_in?: readonly string[] | null;
  owned_count?: number | null;
};

const servicesOf = (a: ClutterAlbum): string[] => {
  const raw = a.found_in?.length ? a.found_in : (catalogService(a.source) ? [catalogService(a.source)!] : []);
  return [...new Set(raw.filter((s) => s !== 'library'))];
};

const isOwned = (a: ClutterAlbum): boolean =>
  (a.owned_count ?? 0) > 0 || a.source === 'nd';

export interface NamesakePartition<T extends ClutterAlbum = AlbumOut> {
  main: T[];
  suspect: T[];
  /** Catalog services whose unconfirmed solo releases were folded into `suspect` (e.g. ['deezer']). */
  noisyServices: string[];
}

/** Separates obvious single-catalog namesake clutter (e.g. Deezer dumping 90 unrelated artists' releases under «TAK»
 * when Spotify/Apple Music/Yandex agree on ~15 real releases) into a collapsible `suspect` bucket.
 *
 * Conservative safeguards:
 * - Requires at least 2 distinct catalog services AND at least 2 multi-source confirmed releases.
 * - Flags a catalog `svc` only when it has >= 5 unowned solo releases, >= 67% of its total releases are unconfirmed by
 *   any other catalog, AND its total is at least 2× another catalog (with >= 3 releases) of the same artist.
 * - Never collapses Yandex for Cyrillic artists (many Russian releases exist only on Yandex).
 * - Never hides owned/library or multi-catalog releases. */
export function partitionNamesakeClutter<T extends ClutterAlbum>(releases: readonly T[], artistName = ''): NamesakePartition<T> {
  if (releases.length < 8) return { main: [...releases], suspect: [], noisyServices: [] };

  const totals = new Map<string, number>();
  const solo = new Map<string, number>();
  let confirmed = 0;
  let cyrConfirmed = 0;

  for (const album of releases) {
    const svcs = servicesOf(album);
    for (const s of svcs) totals.set(s, (totals.get(s) ?? 0) + 1);
    if (svcs.length >= 2) {
      confirmed++;
      if (CYRILLIC.test(album.title)) cyrConfirmed++;
    } else if (svcs.length === 1 && !isOwned(album)) {
      solo.set(svcs[0], (solo.get(svcs[0]) ?? 0) + 1);
    }
  }

  if (totals.size < 2 || confirmed < 2) {
    return { main: [...releases], suspect: [], noisyServices: [] };
  }

  const cyrillicArtist = CYRILLIC.test(artistName) || cyrConfirmed * 2 >= confirmed;
  const otherSizes = [...totals.entries()].filter(([, n]) => n >= 3);
  const noisy = new Set<string>();

  for (const [svc, total] of totals) {
    if (svc === 'yandex' && cyrillicArtist) continue;
    const alone = solo.get(svc) ?? 0;
    if (alone < 5 || alone * 3 < total * 2) continue;
    if (otherSizes.some(([other, n]) => other !== svc && total >= n * 2)) {
      noisy.add(svc);
    }
  }

  if (!noisy.size) return { main: [...releases], suspect: [], noisyServices: [] };

  const main: T[] = [];
  const suspect: T[] = [];
  for (const album of releases) {
    const svcs = servicesOf(album);
    if (!isOwned(album) && svcs.length === 1 && noisy.has(svcs[0])) suspect.push(album);
    else main.push(album);
  }
  return { main, suspect, noisyServices: [...noisy] };
}
