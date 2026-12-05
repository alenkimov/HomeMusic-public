import { useEffect, useSyncExternalStore } from 'react';
import { api, apiSessionSignal } from '../api/client';

/** Tags of the library's tracks (hub `app/tags.py`): «Язык» and «Жанр» the Hub sets by itself, «Теги» are the
 * user's own. The whole of it — the tags and which song has which — is loaded once and kept here, so a list filters
 * itself without asking the Hub (`passes`), and a change shows everywhere at once. Where each genre of a track comes
 * from is the larger part and loaded apart, only once something shows it (`useGenreSources`). */

export interface Tag {
  id: number;
  group: 'lang' | 'genre' | 'own';
  name: string;
  code?: string | null;
  /** library tracks that have it */
  count: number;
}

export interface TagGroup {
  id: 'lang' | 'genre' | 'own';
  title: string;
  tags: Tag[];
}

export interface TagsData {
  groups: TagGroup[];
  /** Hub track id -> the ids of its tags */
  map: Record<string, number[]>;
}

/** Hub track id -> its genre tags -> the sources that tell each */
export type GenreSourcesData = Record<string, TrackGenreSources>;

export type GenreSource = 'spotify' | 'file' | 'deezer' | 'yandex' | 'hitmoz' | 'lastfm' | 'manual' | 'unknown';
export type TrackGenreSources = Record<number, GenreSource[]>;
export const GENRE_SOURCES: readonly GenreSource[] = ['file', 'spotify', 'deezer', 'yandex', 'hitmoz', 'lastfm', 'manual', 'unknown'];

export function genreSourcesFor(data: GenreSourcesData, songIds?: readonly (string | null | undefined)[]) {
  const byGenre = new Map<number, Set<GenreSource>>();
  const rows = songIds ? songIds.flatMap((id) => id && data[id] ? [data[id]] : []) : Object.values(data);
  for (const row of rows) {
    for (const [id, sources] of Object.entries(row)) {
      const key = Number(id);
      const existing = byGenre.get(key) ?? new Set<GenreSource>();
      for (const source of sources) existing.add(source);
      byGenre.set(key, existing);
    }
  }
  return byGenre;
}

interface State extends TagsData {
  loaded: boolean;
  byId: Map<number, Tag>;
}

const emptyState = (): State => ({ groups: [], map: {}, loaded: false, byId: new Map() });
let state: State = emptyState();
let loading: Promise<void> | null = null;
const subs = new Set<() => void>();
const subscribe = (cb: () => void) => {
  subs.add(cb);
  return () => void subs.delete(cb);
};

export function setTagsData(data: TagsData) {
  state = { groups: data.groups, map: data.map, loaded: true, byId: new Map(data.groups.flatMap((g) => g.tags.map((t) => [t.id, t] as const))) };
  subs.forEach((f) => f());
  if (sources.loaded) void refreshSources(); // a tag put on or taken off by hand says where it comes from too
}

export function refreshTags(): Promise<void> {
  const session = apiSessionSignal();
  loading ??= api
    .tags()
    .then((data) => { if (!session.aborted) setTagsData(data); }, () => undefined)
    .finally(() => {
      if (!session.aborted) loading = null;
    });
  return loading;
}

export function resetTags() {
  state = emptyState();
  loading = null;
  sources = { data: {}, loaded: false };
  sourcesLoading = null;
  subs.forEach((f) => f());
}

export function refreshLoadedTags() {
  if (state.loaded) void refreshTags();
  else if (sources.loaded) void refreshSources();
}

// --- where the genres come from: loaded only once something shows it -------------------------------------------

let sources: { data: GenreSourcesData; loaded: boolean } = { data: {}, loaded: false };
let sourcesLoading: Promise<void> | null = null;

function refreshSources(): Promise<void> {
  const session = apiSessionSignal();
  sourcesLoading ??= api
    .tagGenreSources()
    .then((data) => {
      if (session.aborted) return;
      sources = { data, loaded: true };
      subs.forEach((f) => f());
    }, () => undefined)
    .finally(() => {
      if (!session.aborted) sourcesLoading = null;
    });
  return sourcesLoading;
}

/** Hub track id -> its genres -> their sources; empty until loaded (asked the first time it is used). */
export function useGenreSources(): GenreSourcesData {
  useEffect(() => {
    if (!sources.loaded) void refreshSources();
  }, []);
  return useSyncExternalStore(subscribe, () => sources.data, () => sources.data);
}

export function useTags(): State {
  useEffect(() => {
    if (!state.loaded) void refreshTags();
  }, []);
  return useSyncExternalStore(subscribe, () => state, () => state);
}

/** A library track's tags (none: the Hub does not have the track), and whether it is «Без слов». */
export function useTrackTags(libraryId: number | null | undefined): { tags: Tag[]; noWords: boolean } {
  const state = useTags();
  const tags = (libraryId != null ? state.map[String(libraryId)] ?? [] : []).map((id) => state.byId.get(id)).filter((t): t is Tag => !!t);
  return { tags, noWords: tags.some((t) => t.group === 'lang' && t.code === 'instrumental') };
}

// --- the filter of a list --------------------------------------------------------------------------------

/** What a list is narrowed to: a tag's id (or `untagged` — no tags of one's own) -> wanted or left out. */
export type TagFilter = Record<string, 'yes' | 'no'>;
export const UNTAGGED = 'untagged';

export const filterActive = (f: TagFilter): boolean => Object.keys(f).length > 0;

/** A track with these tags passes: it has none of the tags left out; and of every group that has wanted tags, at
 * least one of them (so «японский» + «chill» is both, «Rock» + «Jazz» is either). */
export function passes(tagIds: readonly number[] | undefined, filter: TagFilter, byId: ReadonlyMap<number, Tag>): boolean {
  const have = new Set(tagIds ?? []);
  const noOwn = ![...have].some((id) => byId.get(id)?.group === 'own');
  const has = (key: string) => (key === UNTAGGED ? noOwn : have.has(Number(key)));
  const wanted: Record<string, boolean> = {};
  for (const [key, mode] of Object.entries(filter)) {
    if (mode === 'no') {
      if (has(key)) return false;
      continue;
    }
    const group = key === UNTAGGED ? 'own' : (byId.get(Number(key))?.group ?? 'own');
    wanted[group] = wanted[group] || has(key);
  }
  return Object.values(wanted).every(Boolean);
}

// --- the window that puts tags on tracks -------------------------------------------------------------------

interface SheetState {
  songIds: string[];
  title: string;
  /** only pick tags, for tracks the library has not got yet (an upload): these are ticked, «Готово» gives the choice back */
  pick?: { ids: number[]; onDone: (ids: number[]) => void };
}

let sheet: SheetState | null = null;
const sheetSubs = new Set<() => void>();

export const useTagsSheet = (): SheetState | null =>
  useSyncExternalStore(
    (cb) => {
      sheetSubs.add(cb);
      return () => void sheetSubs.delete(cb);
    },
    () => sheet,
    () => null,
  );

const setSheet = (next: SheetState | null) => {
  sheet = next;
  sheetSubs.forEach((f) => f());
};

/** «Теги» of one track or of several picked ones. */
/** What a page calls a track to the Hub's tags and playlists: the Hub's own id of the track (a string here: it is
 * a key of maps and sets) — the same whether the track has a file or not. Null: the Hub does not know the track (a
 * catalog track nobody kept). */
export const tagKey = (t: { key?: string | null; library_track_id?: number | null }): string | null =>
  t.key ?? (t.library_track_id != null ? String(t.library_track_id) : null);

export const openTagsSheet = (songIds: string[], title: string) => songIds.length && setSheet({ songIds, title });
/** The same window, to choose the tags files will get once they are imported. */
export const openTagsPick = (title: string, ids: number[], onDone: (ids: number[]) => void) => setSheet({ songIds: [], title, pick: { ids, onDone } });
export const closeTagsSheet = () => setSheet(null);

// --- «Подборки по тегам»: saved filters -------------------------------------------------------------------

/** A saved filter: where to look and which tags are wanted or left out. It holds no tracks — the list is made
 * anew every time it is opened, so a track tagged a minute ago is already in it. */
export interface TagSelection {
  id: number;
  name: string;
  /** liked / library / playlist:<id> */
  scope: string;
  filter: TagFilter;
}

export const SELECTIONS_EVENT = 'hm:selections-changed';
export const selectionsChanged = () => window.dispatchEvent(new Event(SELECTIONS_EVENT));

/** A filter from the query of an address (`/selection/library?yes=3,untagged&no=7`). */
export function filterOfQuery(q: URLSearchParams): TagFilter {
  const out: TagFilter = {};
  for (const k of (q.get('yes') ?? '').split(',').filter(Boolean)) out[k] = 'yes';
  for (const k of (q.get('no') ?? '').split(',').filter(Boolean)) out[k] = 'no';
  return out;
}

/** In words: «японский, chill · без: Rock». */
export function filterWords(f: TagFilter, byId: ReadonlyMap<number, Tag>): string {
  const name = (k: string) => (k === UNTAGGED ? 'без своих тегов' : (byId.get(Number(k))?.name ?? '?'));
  const yes = Object.keys(f).filter((k) => f[k] === 'yes').map(name);
  const no = Object.keys(f).filter((k) => f[k] === 'no').map(name);
  return [yes.join(', '), no.length ? `без: ${no.join(', ')}` : ''].filter(Boolean).join(' · ');
}
