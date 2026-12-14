import { useMutation, useMutationState } from '@tanstack/react-query';
import { queryClient } from '../lib/queryClient';
import { refreshPlaylist } from '../lib/querySync';
import { withoutTracks } from '../lib/playlistRemoval';
import { useDesktop } from '../lib/desktop';
import { withAlbumCover } from '../lib/albumTracks';
import { PinButton } from '../components/LibraryMarks';
import { LikeButton } from '../components/LikeButton';
import { OrderEditor, PlaylistOrder, useOrderMode } from '../components/PlaylistOrder';
import { request } from '../api/http';
import { Children, useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { ArtistBanner, ArtistPage } from './Artist';
import { api } from '../api/client';
import type { LikedArtistOut, NdAlbumOut, NdArtistOut, NdLikedOut, NdSongOut, PlaylistPageOut, TrackOut } from '../api/types';
import { LibraryAlbumMenu } from '../components/AlbumEdit';
import { TrackRow, TrackTableHeader, type ListSort } from '../components/catalog';
import { TrackTable } from '../components/TrackTable';
import { Icon } from '../components/Icon';
import { InlineTagsPanel, ListBar } from '../components/ListBar';
import { useListSearch, type Found } from '../components/ListSearch';
import { CoverView, ownCover } from '../components/PlaylistMenu';
import { ContextMenu, menuPressProps, menuAtButton, useContextMenu, type MenuAt } from '../components/ContextMenu';
import { NdAlbumMenu, NdArtistMenu } from '../components/EntityMenus';
import { AlbumCard, AlbumHero } from '../components/Album';
import { ArtistRow, artistLine } from '../components/Artist';
import { LIKED_MARK, PlaylistHero, playlistLook } from '../components/Playlist';
import { useSession } from '../lib/session';
import { listChanged, patch, useCardUpdates } from '../lib/cards';
import { SaveSelection, TagFilterChips } from '../components/Tags';
import { ArtistLooksWindow } from '../components/ArtistLooks';
import { ArtistProjects, ArtistWindow, artistHint, useArtistCard } from '../components/ArtistNames';
import { Button, Empty, ErrorState, HeroSkeleton, IconButton, PageHeader, SkeletonRows, cx, SectionTitle } from '../components/ui';
import { fmtLength, tracksWord, parseTime } from '../lib/format';
import { playCount, usePlayCounts } from '../lib/stats';
import { openAlbumArtwork } from '../lib/coverPicker';
import { useHubEvent } from '../lib/events';
import { needsTrackFile, withRecordingAvailability } from '../lib/findFile';
import { useListSort } from '../lib/listSort';
import { useRememberScrollX, useCoalesced } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, enc, navigate, useCanonicalPath, useRoute } from '../lib/router';
import { filterActive, filterOfQuery, filterWords, passes, selectionsChanged, tagKey, useTags, type TagFilter } from '../lib/tags';
import { useSavedTagFilter } from '../lib/tagFilterStore';
import { attempt, confirmDialog, toast, toastError } from '../lib/ui';
import { openPlaylistMenu, playlistMenuProps } from '../lib/playlistMenu';
import { useSmartPage } from '../lib/smartShuffle';
import { likedListId, ndAlbumListId, ndArtistListId, playlistListId, selectionListId } from '../lib/playbackModes';
import { titleWithVersion } from '../lib/versionLabels';
import { linkAlbumAlias, toggleLike, useLiked } from '../lib/stars';
import { seedKey, startWave, useWave } from '../lib/wave';
import { VirtualRows } from '../components/VirtualRows';

/** The Navidrome library as a player shows it. Songs are `NdSongOut` (owned catalog-like tracks), so `TrackRow` plays them. */

// --- pieces ------------------------------------------------------------------------------------------------

function NdAlbumCard({ album, showArtist = true }: { album: NdAlbumOut; showArtist?: boolean }) {
  return (
    <AlbumCard
      album={{ title: album.title, to: `/lib/album/${enc(album.id)}`, cover: album.cover_url, artist: album.artist, year: album.year }}
      showArtist={showArtist}
      menu={(at, onClose) => <NdAlbumMenu album={album} at={at} onClose={onClose} />}
    />
  );
}


export { Hero, PlayPair } from '../components/PageHero';

/** What else can be done with a list, in a row under its head (nothing: no row). */
function ListActions({ children }: { children?: ReactNode }) {
  if (!Children.toArray(children).length) return null;
  return <div className="flex flex-wrap items-center gap-2 px-4 pb-3 lg:px-6">{children}</div>;
}

/** `found`: the rows a search of the list left (`useListSearch`) — they keep their places in the whole list: the
 * number shown, and what `extra` gets (a playlist removes a track by its place). */
/** The rows of a list by «Дата добавления» (`sort`: null — the list's own order); each keeps its place in the list.
 * Tracks of one moment (an import) keep the list's order, undated ones go last. */
function byAdded<T extends { t: TrackOut; i: number }>(list: T[], sort: ListSort, counts?: Record<string, number>): T[] {
  if (!sort) return list;
  const playsOf = (id?: string | null) => (id ? (counts ? (counts[id] ?? 0) : playCount(id)) : 0);
  if (sort === 'most' || sort === 'least') return list.toSorted((a, b) => (playsOf(b.t.nd_song_id) - playsOf(a.t.nd_song_id)) * (sort === 'most' ? 1 : -1) || a.i - b.i);
  if (sort !== 'new' && sort !== 'old') {
    const field = sort.replace(/^-/, '').replace(/^album$/, 'album_title') as 'duration' | 'title' | 'artist' | 'album_title';
    const direction = sort.startsWith('-') ? -1 : 1;
    const collator = new Intl.Collator('ru', { numeric: true, sensitivity: 'base' });
    return list.toSorted(({ t: a }, { t: b }) => direction * (field === 'duration'
      ? (a.duration_s ?? 0) - (b.duration_s ?? 0)
      : collator.compare(a[field] ?? '', b[field] ?? '')));
  }
  const at = (t: TrackOut) => (t.added_at ? parseTime(t.added_at).getTime() : NaN);
  return list.toSorted((a, b) => {
    const x = at(a.t);
    const y = at(b.t);
    if (Number.isNaN(x) || Number.isNaN(y)) return Number.isNaN(x) === Number.isNaN(y) ? a.i - b.i : Number.isNaN(x) ? 1 : -1;
    return (sort === 'new' ? y - x : x - y) || a.i - b.i;
  });
}

/** The rows of a list that the search and the tag filter leave (null: neither is on — the whole list). */
export function useShown(tracks: readonly TrackOut[], found: Found[] | null, filter: TagFilter): Found[] | null {
  const tags = useTags();
  return useMemo(() => {
    if (!filterActive(filter)) return found;
    const base: Found[] = found ?? tracks.map((_, index) => ({ index }));
    return base.filter((f) => {
      const id = tracks[f.index] ? tagKey(tracks[f.index]) : null;
      return passes(id ? tags.map[id] : undefined, filter, tags.byId);
    });
  }, [tracks, found, filter, tags.map, tags.byId]);
}

/** The tracks as the page shows them: what ▶ of the page plays. */
export const inOrder = <T extends TrackOut>(tracks: readonly T[], sort: ListSort): readonly T[] => (sort ? byAdded(tracks.map((t, i) => ({ t, i })), sort).map((r) => r.t) : tracks);

const songRowKey = (row: { t: TrackOut; i: number }) => `${row.t.ref}:${row.i}`;

export function SongList<T extends TrackOut>({ tracks, extra, found, sort, onSort, period }: { period?: { label: string; of: Record<string, number> }; tracks: readonly T[]; extra?: (t: T, i: number) => Parameters<typeof TrackRow>[0]['menuExtra']; found?: Found[] | null; sort: ListSort; onSort: (next: ListSort) => void }) {
  const setSort = onSort;
  const dated = useMemo(() => tracks.some((t) => t.added_at), [tracks]);
  const counts = usePlayCounts();
  const sortCounts = sort === 'most' || sort === 'least' ? counts : undefined;
  const ranked = useMemo(() => Boolean(found?.some((f) => f.ranked)), [found]);
  const { primary, lyrics } = useMemo(() => {
    if (!found) {
      return {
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
      primary: ranked ? meta : byAdded(meta, sort, sortCounts),
      lyrics: text,
    };
  }, [tracks, found, ranked, sort, sortCounts]);
  const allRows = useMemo(() => (lyrics.length ? [...primary, ...lyrics] : primary), [primary, lyrics]);
  const displayed = useMemo(() => allRows.map(({ t }) => t), [allRows]);
  const queue = useMemo(() => plays(found || sort ? displayed : tracks), [displayed, tracks, found, sort]);
  if (found && !allRows.length) return <p className="px-4 py-10 text-center text-sm text-muted">Ничего не подходит — ни под поиск, ни под выбранные теги.</p>;
  return (
    <>
      {primary.length > 0 && (
        <TrackTable tracks={displayed} numbered album tags plays added={dated} periodPlays={!!period}>
          <TrackTableHeader numbered album tags plays playsLabel={period?.label} added={dated} sort={ranked ? null : sort} onSort={setSort} />
          <VirtualRows
            items={primary}
            rowKey={songRowKey}
            render={({ t, i }, at) => (
              <TrackRow track={t} queue={queue} rows={displayed} showAlbum showTags showPlays playsOf={period ? (period.of[t.nd_song_id ?? ''] ?? 0) : undefined} showAdded={dated} menuExtra={extra?.(t, i)} index={sort || ranked ? at + 1 : i + 1} />
            )}
          />
        </TrackTable>
      )}
      {lyrics.length > 0 && (
        <section aria-label="По тексту песни" className={primary.length > 0 ? 'pt-4' : undefined}>
          <div className="flex items-center gap-2 px-4 pb-2 text-xs font-semibold uppercase tracking-wider text-muted lg:px-6">
            <Icon name="lyrics" size={14} className="shrink-0 text-accent" />
            <span>По тексту песни</span>
            <span className="tabular-nums text-dim">{lyrics.length}</span>
          </div>
          <TrackTable tracks={displayed} numbered album tags plays added={dated} periodPlays={!!period}>
            {primary.length === 0 && <TrackTableHeader numbered album tags plays playsLabel={period?.label} added={dated} sort={null} onSort={setSort} />}
            <VirtualRows
              items={lyrics}
              rowKey={songRowKey}
              render={({ t, i, line }, at) => (
                <>
                  <TrackRow track={t} queue={queue} rows={displayed} showAlbum showTags showPlays playsOf={period ? (period.of[t.nd_song_id ?? ''] ?? 0) : undefined} showAdded={dated} menuExtra={extra?.(t, i)} index={primary.length + at + 1} />
                  <div className="-mt-1 flex items-center gap-1.5 truncate pb-2 pl-16 pr-4 text-xs text-muted">
                    <Icon name="lyrics" size={13} className="shrink-0 text-accent" />
                    <span className="truncate">{line ? `«${line}»` : 'найдено в тексте'}</span>
                  </div>
                </>
              )}
            />
          </TrackTable>
        </section>
      )}
    </>
  );
}

const plays = <T extends TrackOut>(tracks: readonly T[]): T[] => tracks.filter((t) => !needsTrackFile(t));
const NO_SONGS: NdSongOut[] = [];

// --- pages -------------------------------------------------------------------------------------------------

export function LikedPage({ artistId }: { artistId?: number }) {
  const { me } = useSession();
  const scoped = artistId !== undefined;
  const res = useHubQuery<LikedArtistOut | NdLikedOut>({
    queryKey: qk.library.liked(artistId),
    queryFn: (s) => (scoped ? api.artistLiked(artistId, s) : api.ndLiked(s)),
    keep: scoped ? `liked:artist:${artistId}` : 'liked',
  });
  useSmartPage('liked', null);
  // what only changes cards comes as their own event (`lib/cards.ts`): the list is not read again for it
  // a transfer sends an event per track: the list of thousands is read again once for a burst of them
  const later = useCoalesced(() => res.reload(true));
  useHubEvent('library', (e) => scoped && !listChanged(e) && later());
  useCardUpdates(res.data?.songs, (cards) => res.setData((prev) => {
    if (!prev) return prev;
    const songs = patch(prev.songs, cards);
    return songs === prev.songs ? prev : { ...prev, songs: [...songs] };
  }));
  useHubEvent('recording', (event) => res.setData((prev) => {
    if (!prev) return prev;
    const songs = withRecordingAvailability(prev.songs, event);
    return songs === prev.songs ? prev : { ...prev, songs };
  }));
  const { reload } = res;
  useEffect(() => {
    const wake = () => { if (document.visibilityState === 'visible') reload(true); };
    document.addEventListener('visibilitychange', wake);
    return () => {
      document.removeEventListener('visibilitychange', wake);
    };
  }, [reload]);
  const songs = res.data?.songs ?? NO_SONGS;
  const by = res.data && 'artist_name' in res.data ? res.data : undefined;
  const length = useMemo(() => songs.reduce((sum, t) => sum + (t.duration_s ?? 0), 0), [songs]);
  const title = by ? `Вам нравится · ${by.artist_name}` : scoped ? 'Вам нравится' : 'Любимое';
  const back = scoped ? `/artist/${by?.artist_id ?? artistId}` : '/library';
  const desktop = useDesktop();
  const search = useListSearch(songs);
  const [sort, setSort] = useListSort('liked');
  const [filter, setFilter] = useSavedTagFilter(scoped ? `liked:artist:${artistId}` : 'liked');
  const [tagsOpen, setTagsOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const shown = useShown(songs, search.found, filter);
  const songIds = useMemo(() => songs.map(tagKey), [songs]);
  const playing = plays(inOrder(shown ? shown.map((f) => songs[f.index]) : songs, sort));

  const listId = likedListId(artistId);
  const tagsCfg = songs.length ? { songIds, filter, onChange: setFilter, onSave: () => setSaving(true), count: shown ? shown.length : songs.length } : undefined;
  const showInlineTags = desktop && tagsOpen && !!tagsCfg;

  return (
    <div>
      {saving && <SaveSelection scope="liked" filter={filter} onClose={() => setSaving(false)} onSaved={(r) => navigate(`/selection/${r.id}`)} />}
      <ListBar
        title={title}
        kind={by ? 'Из «Любимого»' : 'Плейлист'}
        back={back}
        tracks={playing}
        context="liked"
        listId={listId}
        offline={!scoped && res.data ? { key: 'liked', to: '/liked', tracks: plays(songs) } : undefined}
        search={songs.length ? search : undefined}
        tags={tagsCfg}
        tagsOpen={tagsOpen}
        onTagsToggle={() => setTagsOpen((v) => !v)}
      />
      {res.data && !search.alone && (
        <PlaylistHero
          playlist={{ title, kind: by ? 'Из «Любимого»' : 'Плейлист', owners: [me.username], mark: LIKED_MARK }}
          facts={[tracksWord(songs.length), length ? fmtLength(length) : null]}
          tracks={playing}
          context="liked"
          listId={listId}
          tagsPanel={showInlineTags ? <InlineTagsPanel tags={tagsCfg!} onClose={() => setTagsOpen(false)} /> : undefined}
        />
      )}
      {res.loading ? (
        res.data ? <SkeletonRows /> : <HeroSkeleton />
      ) : res.error ? (
        <ErrorState text={res.error} onRetry={() => res.reload()} />
      ) : !songs.length ? (
        <Empty icon="heart" title="Пока ничего" text="Нажмите «+» у трека — он окажется здесь." />
      ) : (
        <>
          {!showInlineTags && <TagFilterChips filter={filter} onChange={setFilter} count={shown ? shown.length : songs.length} />}
          <SongList tracks={songs} found={shown} sort={sort} onSort={setSort} />
        </>
      )}
    </div>
  );
}

/** «Подборка по тегам» (`/selection/<id>`): a saved filter over «Любимое», a playlist or the whole library — its
 * tracks are found anew each time. `/selection/library?yes=…&no=…` is the same over the whole library, not saved
 * yet (the page of tags opens it). The filter can be changed here and saved again. */
export function SelectionPage({ id }: { id: string }) {
  const { me } = useSession();
  const route = useRoute();
  const tags = useTags();
  const unsaved = id === 'library';
  const selections = useHubQuery({
    queryKey: qk.library.selections(),
    queryFn: (s) => api.tagSelections(s),
    enabled: !unsaved,
    keep: 'selections',
  });
  const sel = { ...selections, data: selections.data?.find((x) => String(x.id) === id) };
  const scope = unsaved ? 'library' : sel.data?.scope;
  const src = useHubQuery({
    queryKey: qk.library.selectionScope(scope ?? ''),
    queryFn: async (s) => {
      if (!scope) return null;
      if (scope === 'liked') return { title: 'Любимое', tracks: (await api.ndLiked(s)).songs };
      if (scope.startsWith('playlist:')) {
        const p = await api.playlist(scope.slice(9), s);
        return { title: p.name, tracks: p.tracks };
      }
      return { title: 'Вся библиотека', tracks: await api.ndSongs(s) };
    },
    enabled: !!scope,
  });
  useHubEvent('recording', (event) => src.setData((prev) => {
    if (!prev) return prev;
    const tracks = withRecordingAvailability(prev.tracks, event);
    return tracks === prev.tracks ? prev : { ...prev, tracks };
  }));
  const laterSrc = useCoalesced(() => src.reload(true));
  useHubEvent('library', laterSrc);
  useHubEvent('reconnect', () => src.reload(true));
  const desktop = useDesktop();
  const [filter, setFilter] = useState<TagFilter>({});
  const [tagsOpen, setTagsOpen] = useState(false);
  const [sort, setSort] = useListSort(`selection:${id}`);
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState(false);
  const saved = sel.data?.filter;
  const [prevFilterSrc, setPrevFilterSrc] = useState<{ id: string | undefined; saved: TagFilter | undefined }>({ id, saved });
  if (prevFilterSrc.id !== id || prevFilterSrc.saved !== saved) {
    setPrevFilterSrc({ id, saved });
    setFilter(unsaved ? filterOfQuery(route.query) : (saved ?? {}));
  }
  const tracks = useMemo(() => src.data?.tracks ?? [], [src.data]);
  const search = useListSearch(tracks);
  const shown = useShown(tracks, search.found, filter);
  const songIds = useMemo(() => tracks.map(tagKey), [tracks]);
  const changed = !unsaved && !!saved && JSON.stringify(Object.entries(saved).sort(([a], [b]) => a.localeCompare(b))) !== JSON.stringify(Object.entries(filter).sort(([a], [b]) => a.localeCompare(b)));
  const name = unsaved ? 'Вся библиотека' : (sel.data?.name ?? 'Подборка');

  const save = async () => {
    if (!sel.data) return;
    setBusy(true);
    const r = await attempt(() => api.tagSelectionSave(sel.data!.id, { name: sel.data!.name, scope: sel.data!.scope, filter }), 'Подборка обновлена');
    setBusy(false);
    if (r) {
      selections.setData((list) => list?.map((t) => t.id === r.id ? r : t));
      selectionsChanged();
    }
  };
  const drop = async () => {
    if (!sel.data || !(await confirmDialog({ title: `Удалить подборку «${sel.data.name}»?`, body: 'Треки и их теги останутся.', okLabel: 'Удалить', danger: true }))) return;
    if (await attempt(() => api.tagSelectionDelete(sel.data!.id), 'Подборка удалена')) {
      selectionsChanged();
      navigate('/tags', { replace: true });
    }
  };

  if (sel.loading || src.loading) return (<><PageHeader hero title="Подборка" back="/tags" /><HeroSkeleton /></>);
  if (!unsaved && !sel.data) return (<><PageHeader hero title="Подборка" back="/tags" /><ErrorState text={sel.error ?? 'Подборка не найдена'} onRetry={() => sel.reload()} /></>);
  if (!src.data) return (<><PageHeader hero title={name} back="/tags" /><ErrorState text={src.error ?? 'Не удалось получить треки'} onRetry={() => src.reload()} /></>);
  const list = shown ? shown.map((f) => tracks[f.index]) : tracks;
  const listId = selectionListId(id);
  const selTagsCfg = { songIds, filter, onChange: setFilter, onSave: unsaved ? () => setSaving(true) : undefined, count: list.length };
  const showInlineTags = desktop && tagsOpen;
  return (
    <div>
      {saving && <SaveSelection scope="library" filter={filter} onClose={() => setSaving(false)} onSaved={(r) => navigate(`/selection/${r.id}`, { replace: true })} />}
      <ListBar
        title={name}
        kind={unsaved ? 'Фильтр по тегам' : 'Подборка'}
        back="/tags"
        tracks={inOrder(list, sort)}
        context="selection"
        listId={listId}
        pin={!unsaved ? <PinButton target={{ kind: 'playlist', path: `/selection/${enc(id)}`, title: name }} /> : undefined}
        offline={!unsaved && list.length ? { key: `selection:${id}`, to: `/selection/${enc(id)}`, tracks: plays(list) } : undefined}
        search={search}
        tags={selTagsCfg}
        tagsOpen={tagsOpen}
        onTagsToggle={() => setTagsOpen((v) => !v)}
      />
      {!search.alone && <PlaylistHero
        playlist={{ title: name, kind: unsaved ? 'Фильтр по тегам' : 'Подборка по тегам', owners: [me.username], mark: { icon: 'filter' } }}
        facts={[unsaved ? null : src.data.title, filterActive(filter) ? filterWords(filter, tags.byId) : 'теги не выбраны', `${tracksWord(list.length)}${list.length ? ` · ${fmtLength(list.reduce((n, t) => n + (t.duration_s ?? 0), 0))}` : ''}`]}
        tracks={inOrder(list, sort)}
        context="selection"
        listId={listId}
        tagsPanel={showInlineTags ? <InlineTagsPanel tags={selTagsCfg} onClose={() => setTagsOpen(false)} /> : undefined}
      />}
      <ListActions>
        {!unsaved && changed && filterActive(filter) && (
          <Button small variant="primary" busy={busy} onClick={() => void save()}>
            Сохранить изменения
          </Button>
        )}
        {!unsaved && <IconButton icon="trash" size={24} label="Удалить подборку" onClick={() => void drop()} className="text-muted hover:text-danger" />}
      </ListActions>
      {!showInlineTags && <TagFilterChips filter={filter} onChange={setFilter} count={list.length} />}
      <SongList tracks={tracks} found={shown ?? (filterActive(filter) ? [] : null)} sort={sort} onSort={setSort} />
    </div>
  );
}

export function PlaylistPage({ id }: { id: string }) {
  const { editing, edit, close } = useOrderMode();
  const res = useHubQuery({
    queryKey: qk.library.playlist(id),
    queryFn: (s) => api.playlist(id, s),
    keep: `playlist:${id}`,
  });
  const mutationKey = ['remove-track', id];
  const pending = useMutationState<number>({
    filters: { mutationKey, status: 'pending' },
    select: (m) => (m.state.variables as { trackId: number }).trackId,
  });
  const p = useMemo(() => res.data && withoutTracks(res.data, new Set(pending)), [res.data, pending]);
  const { mutate } = useMutation({
    mutationKey,
    mutationFn: ({ playlistId, trackId }: { playlistId: string; trackId: number; title: string }) =>
      api.removeFromPlaylist(playlistId, [trackId]),
    onMutate: ({ playlistId }) => queryClient.getQueryCache().find({ queryKey: qk.library.playlist(playlistId) }),
    onSuccess: (_, { playlistId, trackId, title }, original) => {
      const key = qk.library.playlist(playlistId);
      if (!original || queryClient.getQueryCache().find({ queryKey: key }) !== original) return;
      queryClient.setQueryData<PlaylistPageOut>(key, (latest) => latest && withoutTracks(latest, new Set([trackId])));
      refreshPlaylist(playlistId);
      toast('«' + title + '» убран из плейлиста', 'success');
    },
    onError: (error, { playlistId }, original) => {
      if (original && queryClient.getQueryCache().find({ queryKey: qk.library.playlist(playlistId) }) === original) toastError(error);
    },
  });
  const desktop = useDesktop();
  const parent = desktop ? '/playlists' : '/library';
  useSmartPage(`playlist:${id}`, p?.name ?? null);
  // the playlist is the Hub's: every track stands in its place, whether the library has its file yet or not
  const all = useMemo(() => p?.tracks ?? [], [p]);
  const search = useListSearch(all);
  const [sort, setSort] = useListSort(`playlist:${id}`);
  const [viewing, setViewing] = useState(false);
  const [filter, setFilter] = useSavedTagFilter(`playlist:${id}`);
  const [tagsOpen, setTagsOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const shown = useShown(all, search.found, filter);
  const songIds = useMemo(() => all.map(tagKey), [all]);
  const closeCover = useCallback(() => setViewing(false), []);
  // The shared library listener handles playlist changes even while this page is unmounted.
  useCardUpdates(res.data?.tracks, (cards) => res.setData((prev) => {
    if (!prev) return prev;
    const tracks = patch(prev.tracks, cards);
    return tracks === prev.tracks ? prev : { ...prev, tracks: [...tracks] };
  }));
  useHubEvent('recording', (event) => res.setData((prev) => {
    if (!prev) return prev;
    const tracks = withRecordingAvailability(prev.tracks, event);
    return tracks === prev.tracks ? prev : { ...prev, tracks };
  }));
  const remove = (t: NdSongOut) => {
    const trackId = t.library_track_id;
    if (trackId != null && !pending.includes(trackId))
      mutate({ playlistId: id, trackId, title: titleWithVersion(t.title, t) });
  };

  if (res.loading && !p) return (<><PageHeader hero title="Плейлист" back={parent} /><HeroSkeleton /></>);
  if (!p) return (<><PageHeader hero title="Плейлист" back={parent} /><ErrorState text={res.error ?? 'Плейлист не найден'} onRetry={() => res.reload()} /></>);
  const cover = p.cover_url ? `${p.cover_url}&size=600` : p.tracks[0]?.cover_url;
  const playing = plays(inOrder(shown ? shown.map((f) => all[f.index]) : all, sort));
  const listId = playlistListId(id);
  const plTagsCfg = !editing && all.length ? { songIds, filter, onChange: setFilter, onSave: () => setSaving(true), count: shown ? shown.length : all.length } : undefined;
  const showInlineTags = desktop && tagsOpen && !!plTagsCfg;
  return (
    <div>
      <ListBar
        title={p.name}
        kind="Плейлист"
        back={parent}
        tracks={playing}
        context="playlist"
        listId={listId}
        menu={p.editable !== false ? <IconButton icon="more" label="Ещё" className="text-muted hover:text-fg" onClick={(e) => openPlaylistMenu({ id, name: p.name, cover_url: p.cover_url }, menuAtButton(e.currentTarget))} /> : undefined}
        pin={<PinButton target={{ kind: 'playlist', path: `/playlist/${enc(id)}`, title: p.name, cover: p.cover_url }} />}
        offline={{ key: `playlist:${id}`, to: `/playlist/${id}`, tracks: plays(all) }}
        search={!editing && all.length ? search : undefined}
        tags={plTagsCfg}
        tagsOpen={tagsOpen}
        onTagsToggle={() => setTagsOpen((v) => !v)}
      />
      {viewing && <CoverView src={cover} title={p.name} playlistId={id} own={ownCover(p.cover_url)} onClose={closeCover} />}
      {!search.alone && <div {...(p.editable !== false ? playlistMenuProps({ id, name: p.name, cover_url: p.cover_url }) : {})}><PlaylistHero
        playlist={{ ...playlistLook(p), cover }}
        onCover={() => setViewing(true)}
        facts={[tracksWord(all.length), p.duration_s ? fmtLength(p.duration_s) : null]}
        tracks={playing}
        listId={listId}
        tagsPanel={showInlineTags ? <InlineTagsPanel tags={plTagsCfg!} onClose={() => setTagsOpen(false)} /> : undefined}
      /></div>}
      {!editing && all.length > 1 && !search.alone && (
        <PlaylistOrder tracks={all} editable={p.editable !== false && !shown} pending={pending.length > 0} sort={sort} setSort={setSort}
          edit={edit} />
      )}
      {editing ? <OrderEditor rows={all} close={close}
        identify={(t) => String(t.library_track_id)}
        describe={(t) => ({ title: t.title, subtitle: t.artist, album: t.album_title, cover: t.cover_url })}
        save={async (tracks) => {
          const previous = all.map((t) => t.library_track_id);
          const track_ids = tracks.map((t) => t.library_track_id);
          res.setData({ ...p, tracks });
          try {
            await request('PUT', '/api/playlists/' + encodeURIComponent(id) + '/order', { json: { previous, track_ids } });
            setSort(null);
          } catch (e) {
            res.setData((latest) => latest && latest.tracks.length === track_ids.length
              && latest.tracks.every((t, i) => t.library_track_id === track_ids[i]) ? { ...latest, tracks: all } : latest);
            throw e;
          } finally { res.reload(true); }
        }} /> : all.length ? (
        <>
          {saving && <SaveSelection scope={`playlist:${id}`} filter={filter} onClose={() => setSaving(false)} onSaved={(r) => navigate(`/selection/${r.id}`)} />}
          {!showInlineTags && <TagFilterChips filter={filter} onChange={setFilter} count={shown ? shown.length : all.length} />}
          <SongList tracks={all} found={shown} sort={sort} onSort={setSort} extra={(t) => [{ icon: 'x', label: 'Убрать из плейлиста', shortcut: 'Del', onClick: () => void remove(t) }]} />
        </>
      ) : (
        <Empty icon="playlist" title="Плейлист пуст" text="Добавляйте треки через ⋯ → «Добавить в плейлист»." />
      )}
    </div>
  );
}

export function ArtistsPage() {
  const res = useHubQuery({
    queryKey: qk.library.ndArtists(),
    queryFn: (s) => api.ndArtists(s),
    keep: 'nd-artists',
  });
  const [q, setQ] = useState('');
  const shown = useMemo(() => {
    const needle = q.trim().toLocaleLowerCase('ru');
    return (res.data ?? []).filter((a) => !needle || a.name.toLocaleLowerCase('ru').includes(needle));
  }, [res.data, q]);
  return (
    <div>
      <PageHeader title="Исполнители" back="/more" sub={res.data ? `${res.data.length}` : undefined} toolbar={
        <div className="px-4 pb-2">
          <input className="input" type="search" placeholder="Найти исполнителя" aria-label="Найти исполнителя" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
      } />
      {res.loading ? (
        <SkeletonRows />
      ) : res.error ? (
        <ErrorState text={res.error} onRetry={() => res.reload()} />
      ) : !shown.length ? (
        <Empty icon="user" title={q ? 'Никого не нашлось' : 'В библиотеке пока нет исполнителей'} />
      ) : (
        <ul>
          {shown.map((a) => (
            <li key={a.id}>
              <LibArtistRow artist={a} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** An artist of the library in its list: their albums, the ♥ of one followed, their menu. */
function LibArtistRow({ artist }: { artist: NdArtistOut }) {
  const menu = useContextMenu();
  return (
    <>
      <ArtistRow
        artist={{ name: artist.name, to: `/lib/artist/${enc(artist.id)}`, photo: artist.cover_url }}
        sub={artistLine(albumsWord(artist.album_count))}
        actions={artist.starred && <Icon name="heart" filled size={16} className="shrink-0 text-accent" />}
        onMenu={menu.openAt}
        className="hover:bg-fg/5"
      />
      {menu.shown && <NdArtistMenu artist={artist} at={menu.at} onClose={menu.close} />}
    </>
  );
}

const albumsWord = (n: number) => {
  const m10 = n % 10, m100 = n % 100;
  const w = m10 === 1 && m100 !== 11 ? 'альбом' : m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14) ? 'альбома' : 'альбомов';
  return `${n} ${w}`;
};

/** A library artist (`/lib/artist/<id>`). The Hub says who they are in the catalog — by its own records of their
 * tracks, so a name spelt otherwise there («Mikhail Krug» for «Михаил Круг») is still the same person — and the page
 * is then the catalog's (`pages/Artist.tsx`). An artist the catalog does not know (a friend's band, a file with a
 * name of its own) has the same page drawn of the library: the round picture, «Подписаться», the wave, their tracks
 * the library has and their albums in a row. */
export function NdArtistPage({ id }: { id: string }) {
  const desktop = useDesktop();
  const artistMenu = useContextMenu();
  const res = useHubQuery({
    queryKey: qk.library.ndArtist(id),
    queryFn: (s) => api.ndArtist(id, s),
    keep: `nd-artist:${id}`,
  });
  const { starting } = useWave();
  const d = res.data;
  const target = { targetType: 'artist' as const, ndId: id, data: { name: d?.artist.name ?? '' } };
  const followed = useLiked(target);
  const [busy, setBusy] = useState(false);
  const row = useRememberScrollX(`nd-artist:${id}`);
  const names = useArtistCard(d && !d.catalog_ref ? d.artist.name : null);
  const [naming, setNaming] = useState<'names' | 'looks' | 'menu' | null>(null);
  const [namingAt, setNamingAt] = useState<MenuAt | null>(null);
  if (res.loading && !d) return (<><PageHeader hero title="Исполнитель" back="/artists" /><HeroSkeleton round /></>);
  if (!d) return (<><PageHeader hero title="Исполнитель" back="/artists" /><ErrorState text={res.error ?? 'Исполнитель не найден'} onRetry={() => res.reload()} /></>);
  if (d.hub_artist_id || d.catalog_ref) {
    return <ArtistPage refId={String(d.hub_artist_id ?? d.catalog_ref)} initialPath={`/lib/artist/${enc(id)}`} />;
  }
  const { artist, albums } = d;
  const tracks = d.tracks ?? [];
  const photo = artist.cover_url ?? albums[0]?.cover_url ?? tracks[0]?.cover_small_url;
  const follow = async () => {
    setBusy(true);
    try {
      await toggleLike(target);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div>
      <ListBar
        title={artist.name}
        kind="Артист"
        back="/artists"
        tracks={tracks}
        context="artist"
        listId={ndArtistListId(id)}
        menu={
          names.card ? (
            <button type="button" onClick={(e) => {
              setNamingAt(menuAtButton(e.currentTarget));
              setNaming('menu');
            }} aria-label="Ещё" title="Ещё" className="relative flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-muted transition hover:bg-fg/10 hover:text-fg active:scale-95">
              <Icon name="more" size={22} />
              {artistHint(names.card) && <span aria-hidden="true" className="absolute right-1.5 top-1.5 h-2 w-2 rounded-full bg-ai" />}
            </button>
          ) : undefined
        }
        like={
          <IconButton
            icon="heart"
            filled={followed}
            size={20}
            busy={busy}
            aria-pressed={followed}
            label={followed ? 'Вы подписаны на исполнителя' : 'Подписаться на исполнителя'}
            onClick={() => void follow()}
            className={followed ? '!text-accent' : 'text-muted hover:text-fg'}
          />
        }
      />
      {artistMenu.shown && <NdArtistMenu artist={artist} at={artistMenu.at} onClose={artistMenu.close} />}
      <div {...menuPressProps(artistMenu.openAt)}><ArtistBanner name={artist.name} photo={photo ?? null} sub={[tracks.length ? tracksWord(tracks.length) : null, albums.length ? albumsWord(albums.length) : null, 'только в медиатеке'].filter(Boolean).join(' · ')} /></div>
      {/* what goes up over the picture has the page's own colour under it */}
      <div className="relative z-[1] min-h-[60dvh] bg-bg">
      <div className="flex items-center px-4 pb-3 pt-2.5 lg:px-6">
        <div className="no-scrollbar -ml-2 flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto pr-5 [mask-image:linear-gradient(to_right,#000_calc(100%-1.25rem),transparent)] [&>*]:shrink-0">
        <button
          type="button"
          disabled={starting === seedKey({ nd_artist_id: artist.id })}
          onClick={() => void startWave({ nd_artist_id: artist.id }, 'radio')}
          className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg px-2 text-sm font-semibold text-fg transition hover:bg-fg/[0.08] active:scale-[0.98] disabled:opacity-60"
        >
          <Icon name="wave" size={16} className="text-accent" />
          Волна по исполнителю
        </button>
        {(names.card?.projects?.length ?? 0) > 0 && <span aria-hidden="true" className="mx-1.5 h-3.5 w-px shrink-0 bg-fg/[0.12]" />}
        <ArtistProjects card={names.card} collapse={desktop ? 2 : undefined} />
        </div>
      </div>
      {naming === 'menu' && (
        <ContextMenu
          at={namingAt}
          head={{ title: artist.name, sub: 'Исполнитель' }}
          onClose={() => setNaming(null)}
          entries={[
            { icon: 'user', label: 'Соцсети, проекты и псевдонимы', shortcut: 'F2', dot: !!artistHint(names.card), onSelect: () => setNaming('names') },
            { icon: 'image', label: 'Фото и обложка', onSelect: () => setNaming('looks') },
          ]}
        />
      )}
      <ArtistWindow open={naming === 'names'} card={names.card} onChange={(next) => { names.set(next); res.reload(true); }} onClose={() => setNaming(null)} />
      {naming === 'looks' && names.card && <ArtistLooksWindow artistId={names.card.id} onChanged={() => res.reload()} onClose={() => setNaming(null)} />}

      {tracks.length > 0 && (
        <section aria-label="Треки">
          <SectionTitle page note="в медиатеке">Треки</SectionTitle>
          <TrackTable tracks={tracks} numbered>
            <TrackTableHeader numbered />
            {tracks.map((t, i) => (
              <TrackRow key={t.ref} track={t} number={i + 1} queue={tracks} />
            ))}
          </TrackTable>
        </section>
      )}
      {albums.length > 0 && (
        <section aria-label="Альбомы" className="pb-4">
          <SectionTitle page>Альбомы</SectionTitle>
          <div ref={row} className="no-scrollbar flex gap-4 overflow-x-auto px-4 pb-1 lg:px-6">
            {albums.map((a) => (
              <div key={a.id} className="w-36 shrink-0 lg:w-44">
                <NdAlbumCard album={a} showArtist={false} />
              </div>
            ))}
          </div>
        </section>
      )}
      {!tracks.length && !albums.length && <Empty icon="user" title="Здесь пока пусто" text="В медиатеке нет треков этого исполнителя." />}
      </div>
    </div>
  );
}

export function NdAlbumPage({ id }: { id: string }) {
  const menu = useContextMenu();
  const res = useHubQuery({
    queryKey: qk.library.ndAlbum(id),
    queryFn: (s) => api.ndAlbum(id, s),
    keep: `nd-album:${id}`,
  });
  const tracks = useMemo(() => withAlbumCover(res.data?.tracks, res.data?.cover_url), [res.data]);
  const releaseId = res.data?.release_id;
  useEffect(() => {
    if (releaseId) linkAlbumAlias(id, releaseId);
  }, [id, releaseId]);
  useCanonicalPath(`/lib/album/${enc(id)}`, releaseId ? `/album/${releaseId}` : undefined);
  if (res.loading) return (<><PageHeader hero title="Альбом" back="/lib/albums" /><HeroSkeleton /></>);
  if (!res.data) return (<><PageHeader hero title="Альбом" back="/lib/albums" /><ErrorState text={res.error ?? 'Альбом не найден'} onRetry={() => res.reload()} /></>);
  const a = res.data;
  const artwork = { albumId: a.library_album_id, title: a.title, artist: a.artist,
    src: a.cover_url?.replace(/size=\d+/, 'size=1000'), tracks };
  const albumRoutePath = a.release_id ? '/album/' + a.release_id : '/lib/album/' + enc(id);
  return (
    <div>
      <ListBar
        title={a.title}
        kind="Альбом"
        back="/lib/albums"
        tracks={tracks}
        context="album"
        listId={ndAlbumListId(id)}
        menu={artwork.albumId != null ? (
          <LibraryAlbumMenu shared={menu} cover={a.cover_url} id={artwork.albumId} title={a.title}
            onCover={() => openAlbumArtwork(artwork, 'edit')}
            onSaved={(saved) => res.setData((prev) => prev && { ...prev, title: saved.title, artist: saved.album_artist })} />
        ) : (
          <IconButton icon="more" label="Ещё" onClick={menu.fromButton} className="text-muted hover:text-fg" />
        )}
        pin={
          <PinButton target={{ kind: 'album', path: albumRoutePath, title: a.title, artist: a.artist, cover: a.cover_url }} />
        }
        offline={tracks.length ? { key: `nd-album:${id}`, to: albumRoutePath, tracks } : undefined}
        like={
          <LikeButton targetType="album" ndId={id} refId={a.release_id ? String(a.release_id) : undefined}
            title={a.title} data={{ title: a.title, artist: a.artist, cover_url: a.cover_url }} />
        }
      />
      <div {...menuPressProps(menu.openAt)}><AlbumHero
        album={{ title: a.title, cover: a.cover_url?.replace(/size=\d+/, 'size=600') }}
        mark={a.library_album_id ? { album: a.library_album_id } : null}
        artists={[{ name: a.artist, to: a.artist_id ? `/lib/artist/${enc(a.artist_id)}` : null }]}
        facts={[a.year, tracksWord(a.song_count), a.duration_s ? fmtLength(a.duration_s) : null]}
        onCover={() => openAlbumArtwork(artwork)}
        tracks={tracks}
        listId={ndAlbumListId(id)}
      /></div>
      {menu.shown && artwork.albumId == null && <NdAlbumMenu album={a} at={menu.at} onClose={menu.close} />}
      <TrackTable tracks={tracks} numbered kind="album">
        <ul>
          {tracks.length > 0 && <li><TrackTableHeader numbered /></li>}
          {tracks.map((t, i) => (
            <li key={`${t.nd_song_id}:${i}`}>
              <TrackRow track={t} number={t.track_no ?? i + 1} queue={tracks} />
            </li>
          ))}
        </ul>
      </TrackTable>
    </div>
  );
}

/** «Все альбомы» of the library, by name, a page at a time. */
export function NdAlbumsPage() {
  const [pages, setPages] = useState<NdAlbumOut[][]>([]);
  const first = useHubQuery({
    queryKey: qk.library.ndAlbums(),
    queryFn: (s) => api.ndAlbums('alphabeticalByName', 0, 60, s),
  });
  const [busy, setBusy] = useState(false);
  const all = [...(first.data ?? []), ...pages.flat()];
  const done = (first.data?.length ?? 0) < 60 || (pages.length > 0 && pages[pages.length - 1].length < 60);
  const more = async () => {
    setBusy(true);
    const next = await attempt(() => api.ndAlbums('alphabeticalByName', all.length, 60));
    setBusy(false);
    if (next) setPages((p) => [...p, next]);
  };
  return (
    <div>
      <PageHeader title="Все альбомы" back="/more" />
      <Link to="/liked/albums" className="mx-4 mb-3 inline-flex min-h-11 items-center gap-2 text-sm hover:underline"><Icon name="heart" filled size={17} className="text-accent" />Любимые альбомы</Link>
      {first.loading ? (
        <SkeletonRows />
      ) : first.error ? (
        <ErrorState text={first.error} onRetry={() => first.reload()} />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-4 px-4 pb-4 sm:grid-cols-3">
            {all.map((a) => (
              <NdAlbumCard key={a.id} album={a} />
            ))}
          </div>
          {!done && (
            <div className={cx('px-4 pb-6')}>
              <Button block onClick={more} busy={busy}>
                Показать ещё
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
