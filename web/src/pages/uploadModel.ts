import type { CoverInfo, UploadOut } from '../api/types';
import { titleWithVersion } from '../lib/versionLabels';

export const AUDIO_ACCEPT = 'audio/*,.mp3,.m4a,.flac,.ogg,.opus,.wav';
export const MAX_SIZE = 500 * 1024 * 1024;
const AUDIO_EXT = /\.(mp3|m4a|aac|flac|ogg|oga|opus|wav)$/i;
export const CHUNK = 20; // files brought in by one request: the page says how far it has got

export const isAudioFile = (f: File) => f.type.startsWith('audio/') || AUDIO_EXT.test(f.name);

export interface Transfer {
  key: string;
  file: File;
  progress: number;
  error?: string;
}

export interface RowState {
  include: boolean;
  /** the library has this recording (`UploadOut.twin`) and this file takes the place of its file — else, included,
   * it is added as a track of its own */
  replace: boolean;
  /** filed as the song of the catalog it was told to be; else under the names below */
  catalog: boolean;
  /** a single's picture: the catalog's or the file's (an album's is chosen in its head) */
  cover: 'catalog' | 'file';
  title: string;
  artist: string;
  album: string;
  year: string;
  /** put into an album by hand: that album's key (not said: the album the file is of by itself) */
  group?: string;
  /** the name the file had, where the catalog's is taken instead, is kept as a second name of the song */
  also?: boolean;
  /** another recording of the song the catalog took the file for: filed under its own names, tied to it as a version */
  version?: boolean;
  /** a record only like the file: not to be weighed against it by the sound on the second step */
  skip?: boolean;
}

/** The columns of the table that say what the file itself is: they can be hidden (the choice stays on the device). */
export interface Columns {
  file: boolean;
  size: boolean;
  quality: boolean;
}
export const COLUMNS: [keyof Columns, string][] = [['file', 'Файл'], ['size', 'Размер'], ['quality', 'Качество']];
export const COLS_KEY = 'hm-upload-cols';
export const grid = (c: Columns) => ({
  gridTemplateColumns: ['3.75rem', '2.5rem', 'minmax(0,1.6fr)', c.file ? 'minmax(0,1.1fr)' : null, c.size ? '4.5rem' : null, c.quality ? '5.5rem' : null, '3rem', '2.5rem']
    .filter(Boolean)
    .join(' '),
});

/** What was chosen in an album's head (nothing said: the page's own pick — `Group.title` and the rest). */
export interface AlbumChoice {
  confirmed?: boolean;
  title?: string;
  artist?: string;
  year?: string;
  cover?: string; // a `Picture.key`
}

/** A picture an album may take: the catalog's of an upload's record, or the one inside an uploaded file. */
export interface Picture {
  key: string;
  url: string;
  from: 'catalog' | 'file';
  upload: number;
  /** in how many of the album's files it is */
  count: number;
  info?: CoverInfo | null;
}

/** The files of one album, with everything the album may be called. */
export interface Group {
  key: string;
  /** a single: one file that is of no album — its head has no name to choose */
  single: boolean;
  files: UploadOut[];
  /** an upload whose catalog record stands on this release (none: the catalog does not know the album) */
  release: UploadOut | null;
  titles: string[];
  artists: string[];
  years: string[];
  /** what the catalog says of the release (none: it does not know it) — shown in a pill where the files say otherwise */
  cat: { title: string | null; artist: string | null; year: string | null };
  /** a file of the album says the same as the catalog: the value is no news, and stands plain */
  agree: { title: boolean; artist: boolean; year: boolean };
  pictures: Picture[];
  /** the page's pick, where the listener said nothing */
  title: string;
  artist: string;
  year: string;
  cover: string | null;
}

export type Only = 'all' | 'fill' | 'doubt' | 'changes' | 'none' | 'twin';

export const str = (v: unknown) => (typeof v === 'string' ? v : typeof v === 'number' ? String(v) : '');
export const low = (s?: string | null) => (s ?? '').trim().replace(/\s+/g, ' ').toLocaleLowerCase('ru');
export const same = (a?: string | null, b?: string | null) => low(a) === low(b);

/** The values of a list, each once, the most frequent first. */
export function byCount(list: (string | null | undefined)[]): string[] {
  const n = new Map<string, number>();
  for (const v of list) if (v && v.trim()) n.set(v.trim(), (n.get(v.trim()) ?? 0) + 1);
  return [...n.entries()].sort((a, b) => b[1] - a[1]).map(([v]) => v);
}

export function rowFromUpload(u: UploadOut): RowState {
  const found = u.match?.state === 'found';
  return {
    // a recording the library has is left out — unless this file is the better one: then it takes the old one's
    // place. One that only sounds like a track of the library (another version of the song) is a track of its own
    include: !u.twin || u.twin.better || !u.twin.sure,
    replace: !!u.twin?.better,
    catalog: found,
    cover: found && u.match?.cover_url ? 'catalog' : 'file',
    title: u.title,
    artist: u.artist,
    album: u.single ? '' : str(u.tags.album),
    year: str(u.tags.year).slice(0, 4),
  };
}

/** What the listener chose on the page — in the albums' heads and in the rows — is kept on the device while the
 * files wait: the page may be closed or reloaded before they are brought in. Of a row only what differs from the
 * page's own pick is kept, so a file looked for in the catalog again is not held to an old answer. */
export const FORM_KEY = 'hm-upload-form';
export interface SavedForm {
  rows: Record<string, Partial<RowState>>;
  chosen: Record<string, AlbumChoice>;
}
export function savedForm(): SavedForm {
  try {
    const v = JSON.parse(localStorage.getItem(FORM_KEY) ?? '{}') as Partial<SavedForm>;
    return { rows: v.rows ?? {}, chosen: v.chosen ?? {} };
  } catch {
    return { rows: {}, chosen: {} };
  }
}

export const fileWords = (codec?: string | null, kbps?: number | null) => [codec ? codec.toUpperCase() : null, kbps ? String(kbps) : null].filter(Boolean).join(' ');
/** The record's release as the file is filed by it: no album for a single. */
export const catAlbum = (u: UploadOut): string | null => (u.match?.record_type === 'single' || !u.match?.album ? null : u.match.album);
export const usesCatalog = (u: UploadOut, r: RowState) => r.catalog && !!u.match?.ref;
export const valid = (u: UploadOut, r: RowState) => usesCatalog(u, r) || (!!r.title.trim() && !!r.artist.trim());
/** A record only like the file, not taken by hand: the second step settles it by the sound. */
export const unsure = (u: UploadOut, r: RowState) => u.match?.state === 'doubt' && !usesCatalog(u, r) && !r.version && !r.skip;
/** Said to be another version of the song the catalog took it for (and so not filed by the catalog's record). */
export const isVersion = (u: UploadOut, r: RowState) => !!r.version && !!u.match?.ref && !usesCatalog(u, r);

/** What the catalog's record changes in the track itself — its name, who is credited, its place in the album — in
 * a few words each. A name in another case («утром» for «Утром») is no change: the file's spelling is kept. */
export function changesOf(u: UploadOut, inAlbum: boolean): string[] {
  const m = u.match;
  if (!m?.ref) return [];
  const out: string[] = [];
  if (!same(u.title, m.title)) out.push(`название → ${titleWithVersion(m.title ?? '', m)}`);
  const mine = u.artists ?? [];
  const theirs = m.artists?.length ? m.artists : [m.artist ?? ''];
  if (mine.map(low).join('|') !== theirs.map(low).join('|')) out.push(same(mine.join(', '), theirs.join(', ')) || (mine.length === theirs.length && mine.every((a, i) => same(a, theirs[i]))) ? 'исполнители по отдельности' : `исполнители → ${theirs.join(' · ')}`);
  else if (theirs.length > 1 && !(Array.isArray(u.tags.artists) && (u.tags.artists as unknown[]).length > 1)) out.push('исполнители по отдельности');
  if (inAlbum && m.track_no && String(m.track_no) !== str(u.tags.track_no)) out.push(`+ № ${m.track_no}`);
  return out;
}

/** The files of a drop: plain files and, through the entries API, everything inside dropped folders. */
export async function filesFromDrop(dt: DataTransfer): Promise<File[]> {
  type Entry = { isFile: boolean; isDirectory: boolean; file?: (ok: (f: File) => void, err: () => void) => void; createReader?: () => { readEntries: (ok: (e: Entry[]) => void, err: () => void) => void } };
  const entries = Array.from(dt.items ?? [])
    .map((i) => (i.kind === 'file' ? ((i as unknown as { webkitGetAsEntry?: () => Entry | null }).webkitGetAsEntry?.() ?? null) : null))
    .filter((e): e is Entry => !!e);
  if (!entries.some((e) => e.isDirectory)) return Array.from(dt.files ?? []);
  const out: File[] = [];
  const walk = async (e: Entry): Promise<void> => {
    if (e.isFile && e.file) {
      const f = await new Promise<File | null>((res) => e.file!(res, () => res(null)));
      if (f) out.push(f);
    } else if (e.isDirectory && e.createReader) {
      const reader = e.createReader();
      for (;;) {
        const batch = await new Promise<Entry[]>((res) => reader.readEntries(res, () => res([])));
        if (!batch.length) break;
        for (const child of batch) await walk(child);
      }
    }
  };
  for (const e of entries) await walk(e);
  return out.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
}
