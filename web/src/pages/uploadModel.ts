import { uploadCoverUrl } from '../api/client';
import type { CoverInfo, UploadAlbumIn, UploadOut, UploadTrackIn } from '../api/types';
import { toIntOrNull } from '../lib/format';
import { imageUrl } from '../lib/img';
import type { ListenTrack } from '../lib/listenTrack';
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
  gridTemplateColumns: ['3.75rem', '2.5rem', 'minmax(0,1.6fr)', c.file ? 'minmax(0,1.1fr)' : null, c.size ? '4.5rem' : null, c.quality ? '7.25rem' : null, '3rem', '2.5rem']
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

export const fileWords = (codec?: string | null, kbps?: number | null) => [codec ? codec.toUpperCase() : null, kbps ? `${Math.round(kbps)} кбит/с` : null].filter(Boolean).join(' ');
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

const ROW_BOOL_KEYS = ['include', 'replace', 'catalog', 'also', 'version', 'skip'] as const;
const ROW_STR_KEYS = ['cover', 'title', 'artist', 'album', 'year', 'group'] as const;

export function rowDiffForStorage(u: UploadOut, r: RowState): Partial<RowState> {
  const own = rowFromUpload(u);
  const diff: Partial<RowState> = {};
  for (const k of ROW_BOOL_KEYS) {
    if (r[k] !== own[k]) diff[k] = r[k];
  }
  for (const k of ROW_STR_KEYS) {
    if (r[k] !== own[k]) {
      if (k === 'cover') diff.cover = r.cover;
      else diff[k] = r[k];
    }
  }
  return diff;
}

export function buildUploadGroups(
  uploads: UploadOut[],
  rows: Record<number, RowState>,
): { keys: Map<number, string | null>; groups: Map<string, Group> } {
  const row = (u: UploadOut) => rows[u.id] ?? rowFromUpload(u);
  const releases = new Map<string, string>();
  const keys = new Map<number, string | null>();
  const ownAlbum = (u: UploadOut) =>
    u.single || !str(u.tags.album).trim() ? null : `${low(str(u.tags.album))}|${low(str(u.tags.album_artist) || u.artists?.[0])}`;

  for (const u of uploads) {
    const a = usesCatalog(u, row(u)) ? catAlbum(u) : null;
    if (!a) continue;
    const k = `c|${low(a)}|${low(u.match?.album_artist ?? u.match?.artist)}`;
    keys.set(u.id, k);
    releases.set(`${low(a)}|${low(u.match?.album_artist ?? u.match?.artist)}`, k);
    const own = ownAlbum(u);
    if (own && same(str(u.tags.album), a) && !releases.has(own)) releases.set(own, k);
  }
  for (const u of uploads) {
    if (keys.has(u.id)) continue;
    const r = row(u);
    const a = r.album.trim();
    if (!a || same(a, r.title) || usesCatalog(u, r)) {
      keys.set(u.id, `s|${u.id}`);
      continue;
    }
    const by = str(u.tags.album_artist) || u.artists?.[0] || r.artist;
    keys.set(u.id, releases.get(`${low(a)}|${low(by)}`) ?? (same(a, str(u.tags.album)) ? releases.get(ownAlbum(u) ?? '') : undefined) ?? `o|${low(a)}|${low(by)}`);
  }
  const natural = new Map(keys);
  for (const u of uploads) {
    const said = row(u).group;
    if (said !== undefined) keys.set(u.id, said);
  }
  const groups = new Map<string, Group>();
  for (const u of uploads) {
    const k = keys.get(u.id);
    if (!k) continue;
    const g = groups.get(k) ?? groups.set(k, {
      key: k, single: k.startsWith('s|'), files: [], release: null, titles: [], artists: [], years: [],
      cat: { title: null, artist: null, year: null }, agree: { title: false, artist: false, year: false },
      pictures: [], title: '', artist: '', year: '', cover: null,
    }).get(k)!;
    g.files.push(u);
  }
  for (const g of groups.values()) {
    const taken = g.files.filter((u) => usesCatalog(u, row(u)) && (g.single || !!catAlbum(u)) && natural.get(u.id) === g.key);
    g.release = taken[0] ?? null;
    const m = g.release?.match;
    const own = g.single ? g.files : g.files.filter((u) => !u.single);
    g.titles = byCount([m ? catAlbum(g.release!) : null, ...own.map((u) => str(u.tags.album))]);
    g.artists = byCount([
      m?.album_artist ?? (g.single ? m?.artist : null) ?? null,
      (m?.album_artists?.length ?? 0) > 1 ? m!.album_artists!.join(', ') : null,
      ...own.map((u) => str(u.tags.album_artist) || u.artists?.[0]),
    ]);
    g.years = byCount([m?.year ? String(m.year) : null, ...own.map((u) => str(u.tags.year).slice(0, 4))]);
    g.title = (m ? catAlbum(g.release!) : null) ?? g.titles[0] ?? '';
    g.artist = m?.album_artist ?? (g.single ? m?.artist : null) ?? g.artists[0] ?? '';
    g.year = m?.year ? String(m.year) : (g.years[0] ?? '');
    g.cat = {
      title: m ? catAlbum(g.release!) : null,
      artist: m ? (m.album_artist ?? (g.single ? (m.artist ?? null) : null)) : null,
      year: m?.year ? String(m.year) : null,
    };
    g.agree = {
      title: own.some((u) => same(str(u.tags.album), g.cat.title)),
      artist: own.some((u) => same(str(u.tags.album_artist) || u.artists?.[0], g.cat.artist)),
      year: own.some((u) => str(u.tags.year).slice(0, 4) === g.cat.year),
    };
    const pics = new Map<string, Picture>();
    const withCat = taken.find((u) => u.match?.cover_url);
    if (withCat) pics.set('catalog', { key: 'catalog', url: imageUrl(withCat.match!.cover_url!) as string, from: 'catalog', upload: withCat.id, count: 0 });
    for (const u of g.files) {
      const info = u.tags.cover_info;
      if (!u.tags.has_cover) continue;
      const key = `f:${info?.hash ?? u.id}`;
      const p = pics.get(key);
      if (p) p.count++;
      else pics.set(key, { key, url: uploadCoverUrl(u.id), from: 'file', upload: u.id, count: 1, info });
    }
    g.pictures = [...pics.values()].sort((a, b) => Number(b.from === 'catalog') - Number(a.from === 'catalog') || b.count - a.count);
    g.cover = g.pictures[0]?.key ?? null;
  }
  return { keys, groups };
}

export function albumOfGroup(g: Group, chosen: Record<string, AlbumChoice>) {
  const c = chosen[g.key] ?? {};
  const cover = g.pictures.find((p) => p.key === (c.cover ?? g.cover)) ?? null;
  if (g.release) return { title: g.title, artist: g.artist, year: g.year, cover };
  return { title: c.title ?? g.title, artist: c.artist ?? g.artist, year: c.year ?? g.year, cover };
}

export function placeOfUpload(u: UploadOut, r: RowState): number | null {
  const disc = toIntOrNull(str(u.tags.disc_no)) ?? 1;
  const no = (usesCatalog(u, r) && u.match?.track_no) || toIntOrNull(str(u.tags.track_no));
  return no ? disc * 1000 + no : null;
}

export function pictureOfUpload(u: UploadOut, r: RowState, g: Group | null, chosen: Record<string, AlbumChoice>): string | null {
  if (g) return albumOfGroup(g, chosen).cover?.url ?? null;
  const theirs = usesCatalog(u, r) && u.match?.cover_url ? (imageUrl(u.match.cover_url) as string) : null;
  const mine = u.tags.has_cover ? uploadCoverUrl(u.id) : null;
  return r.cover === 'catalog' ? (theirs ?? mine) : (mine ?? theirs);
}

export function titleOfUpload(u: UploadOut, r: RowState): string {
  return (usesCatalog(u, r) ? (same(u.title, u.match?.title) ? u.title : (u.match?.title ?? u.title)) : r.title.trim() || u.title) || u.orig_name;
}

export function trackInOfUpload(u: UploadOut, r: RowState, g: Group | null, confirmed: boolean): UploadTrackIn {
  const by = usesCatalog(u, r);
  return {
    upload_id: u.id,
    catalog: by,
    also_title: r.also && by && !same(u.title, u.match?.title) ? u.title : null,
    version_of_match: isVersion(u, r),
    no_check: !!r.skip && !by,
    title: r.title.trim(),
    artist: r.artist.trim(),
    year: toIntOrNull(r.year),
    album_key: g && confirmed ? g.key : null,
    cover: r.cover,
    replace_track_id: r.replace && u.twin ? u.twin.track_id : null,
  };
}

export function albumInOfGroup(g: Group, chosen: Record<string, AlbumChoice>, rowOf: (u: UploadOut) => RowState): UploadAlbumIn {
  const a = albumOfGroup(g, chosen);
  return {
    key: g.key,
    single: g.single,
    title: g.single ? titleOfUpload(g.files[0], rowOf(g.files[0])) : a.title.trim() || g.title,
    album_artist: a.artist.trim() || g.artist || 'Various Artists',
    year: toIntOrNull(a.year),
    release_of: g.release?.id ?? null,
    cover_of_match: a.cover?.from === 'catalog' ? a.cover.upload : null,
    cover_of_file: a.cover?.from === 'file' ? a.cover.upload : null,
  };
}

export function asListenTrack(
  u: UploadOut,
  r: RowState,
  g: Group | null,
  chosen: Record<string, AlbumChoice>,
  confirmed: boolean,
): ListenTrack {
  const by = usesCatalog(u, r);
  const pic = pictureOfUpload(u, r, g, chosen);
  return {
    ref: `up:${u.id}`,
    title: by ? (same(u.title, u.match?.title) ? u.title : (u.match?.title ?? u.title)) : r.title || u.title,
    artist: by ? (u.match?.artists?.length ? u.match.artists.join(', ') : (u.match?.artist ?? '')) : r.artist,
    cover_url: pic,
    cover_small_url: pic,
    album: g && confirmed ? albumOfGroup(g, chosen).title : undefined,
    duration_s: u.duration_s ? Math.round(u.duration_s) : null,
  };
}
