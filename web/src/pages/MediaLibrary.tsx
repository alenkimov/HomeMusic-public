import { useMutation, useMutationState } from '@tanstack/react-query';
import { queryClient } from '../lib/queryClient';
import { refreshPlaylist } from '../lib/querySync';
import { withoutTracks } from '../lib/playlistRemoval';
import { useDesktop } from '../lib/desktop';
import { PinButton } from '../components/LibraryMarks';
import { OrderEditor, SortHeaderButton, useOrderMode } from '../components/PlaylistOrder';
import { request } from '../api/http';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../api/client';
import type { LikedArtistOut, NdLikedOut, NdSongOut, PlaylistPageOut, TrackOut } from '../api/types';
import { TrackRow, TrackTableHeader, type ListSort } from '../components/catalog';
import { TrackTable } from '../components/TrackTable';
import { Icon } from '../components/Icon';
import { ListBar } from '../components/ListBar';
import { useListSearch, type Found } from '../components/ListSearch';
import { CoverView, ownCover } from '../components/PlaylistMenu';
import { menuAtButton } from '../components/ContextMenu';
export { NdAlbumPage } from './NdAlbumPage';
export { NdAlbumsPage } from './NdAlbumsPage';
export { ArtistsPage, NdArtistPage } from './NdArtistsPage';
import { LIKED_MARK, PlaylistHero, playlistLook } from '../components/Playlist';
import { withCoverSize } from '../lib/img';
import { useSession } from '../lib/session';
import { listChanged, patch, useCardUpdates } from '../lib/cards';
import { useFilterBarStyle, useListRailStyle } from '../lib/appearance';
import { MixHeaderButton, PlaylistFilterBar, FilterSearchHeaderButton } from '../components/PlaylistControls';
import { SaveSelection } from '../components/Tags';
import { Button, Empty, ErrorState, HeroSkeleton, IconButton, PageHeader, SkeletonRows } from '../components/ui';
import { findCachedPlaylist, findCachedSelection } from '../lib/cachedPreview';
import { fmtLength, tracksWord } from '../lib/format';
import { usePlayCounts } from '../lib/stats';
import { useHubEvent } from '../lib/events';
import { needsTrackFile, withRecordingAvailability } from '../lib/findFile';
import { useListSort } from '../lib/listSort';
import { orderedDisplayedTracks, splitDisplayedRows } from '../lib/listOrder';
import { useCoalesced } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { enc, navigate, ROUTE_EVENT, useRoute } from '../lib/router';
import { filterActive, filterOfQuery, filterWords, passes, queryOfFilter, selectionsChanged, tagKey, useTags, type TagFilter } from '../lib/tags';
import { useSavedTagFilter } from '../lib/tagFilterStore';
import { attempt, confirmDialog, toast, toastError } from '../lib/ui';
import { openPlaylistMenu, playlistMenuProps, type MenuPlaylist } from '../lib/playlistMenu';
import { useSmartPage } from '../lib/smartShuffle';
import { filteredListId, likedListId, playlistListId, selectionListId } from '../lib/playbackModes';
import { titleWithVersion } from '../lib/versionLabels';
import { PlaylistRecs } from '../components/PlaylistRecs';
import {
  PlaylistTransitionSheet,
  TrackMixMetaBadge,
  TransitionConnectorRow,
} from '../components/PlaylistMixSheet';
import { ListIndexRail } from '../components/ListIndexRail';
import { VirtualRows, type VirtualRowsHandle } from '../components/VirtualRows';
import { buildTrackListIndex } from '../lib/listIndexRail';
import { IOS_BROWSER } from '../lib/listenState';
import { sortTracksHarmonically, toCamelot, normalizeMixTransition, syncPlaylistMixState, type MixTransitionConfig } from '../lib/playlistMix';

/** The Navidrome library as a player shows it. Songs are `NdSongOut` (owned catalog-like tracks), so `TrackRow` plays them. */

// --- pieces ------------------------------------------------------------------------------------------------

export { Hero, PlayPair } from '../components/PageHero';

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

const songRowKey = (row: { t: TrackOut; i: number }) => `${row.t.ref}:${row.i}`;

export interface SongListMixOptions<T extends TrackOut> {
  enabled: boolean;
  transitions?: Record<string, { preset?: string | null; bars?: number | null }> | null;
  onInspect: (outTrack: T, inTrack: T) => void;
}

export function SongList<T extends TrackOut>({ tracks, extra, found, sort, onSort, period, listId, mix, defaultDateIndex = false }: { period?: { label: string; of: Record<string, number> }; tracks: readonly T[]; extra?: (t: T, i: number) => Parameters<typeof TrackRow>[0]['menuExtra']; found?: Found[] | null; sort: ListSort; onSort: (next: ListSort) => void; listId?: string | null; mix?: SongListMixOptions<T>; defaultDateIndex?: boolean }) {
  const desktop = useDesktop();
  const railStyle = useListRailStyle();
  const listRef = useRef<VirtualRowsHandle>(null);
  const setSort = onSort;
  const dated = useMemo(() => tracks.some((t) => t.added_at), [tracks]);
  const counts = usePlayCounts();
  const sortCounts = sort === 'most' || sort === 'least' ? counts : undefined;
  const { ranked, primary, lyrics } = useMemo(
    () => splitDisplayedRows(tracks, found, sort, sortCounts),
    [tracks, found, sort, sortCounts],
  );
  const indexModel = useMemo(
    () => (railStyle === 'off'
      ? null
      : buildTrackListIndex(primary, (row) => row.t, { sort, ranked, defaultDateWhenUnsorted: defaultDateIndex, playCounts: counts })),
    [railStyle, primary, sort, ranked, defaultDateIndex, counts],
  );
  const allRows = useMemo(() => (lyrics.length ? [...primary, ...lyrics] : primary), [primary, lyrics]);
  const displayed = useMemo(() => allRows.map(({ t }) => t), [allRows]);
  const queue = useMemo(() => plays(found || sort ? displayed : tracks), [displayed, tracks, found, sort]);
  if (found && !allRows.length) return <p className="px-4 py-10 text-center text-sm text-muted">Ничего не подходит — ни под поиск, ни под выбранные теги.</p>;
  return (
    <>
      {primary.length > 0 && (
        <div className={indexModel && desktop ? 'pr-8' : undefined}>
          <TrackTable tracks={displayed} numbered album tags plays added={dated} periodPlays={!!period}>
            <TrackTableHeader numbered album tags plays playsLabel={period?.label} added={dated} sort={ranked ? null : sort} onSort={setSort} />
            <VirtualRows
              items={primary}
              rowKey={songRowKey}
              handleRef={listRef}
              render={({ t, i }, at) => {
                const mixActive = Boolean(mix?.enabled && !IOS_BROWSER);
                const mixConnectors = Boolean(mixActive && !found && !sort);
                const nextRow = mixConnectors && at + 1 < primary.length ? primary[at + 1] : null;
                const cfg: MixTransitionConfig = normalizeMixTransition(
                  t.library_track_id != null ? mix?.transitions?.[String(t.library_track_id)] : undefined,
                );
                return (
                  <>
                    <TrackRow
                      track={t}
                      queue={queue}
                      listId={listId}
                      rows={displayed}
                      showAlbum
                      showTags
                      showPlays
                      playsOf={period ? (period.of[t.nd_song_id ?? ''] ?? 0) : undefined}
                      showAdded={dated}
                      menuExtra={extra?.(t, i)}
                      note={mixActive ? <TrackMixMetaBadge track={t} /> : undefined}
                      index={sort || ranked ? at + 1 : i + 1}
                    />
                    {nextRow && mix && (
                      <TransitionConnectorRow
                        outTrack={t}
                        inTrack={nextRow.t}
                        config={cfg}
                        onOpen={() => mix.onInspect(t, nextRow.t)}
                      />
                    )}
                  </>
                );
              }}
            />
          </TrackTable>
        </div>
      )}
      {indexModel && <ListIndexRail model={indexModel} handleRef={listRef} />}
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
                  <TrackRow track={t} queue={queue} listId={listId} rows={displayed} showAlbum showTags showPlays playsOf={period ? (period.of[t.nd_song_id ?? ''] ?? 0) : undefined} showAdded={dated} menuExtra={extra?.(t, i)} index={primary.length + at + 1} />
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
  const search = useListSearch(songs, undefined, undefined, { keepQueryOnClose: true });
  const [sort, setSort] = useListSort(scoped ? `liked:artist:${artistId}` : 'liked');
  const [filter, setFilter] = useSavedTagFilter(scoped ? `liked:artist:${artistId}` : 'liked');
  const [saving, setSaving] = useState(false);
  const shown = useShown(songs, search.found, filter);
  const counts = usePlayCounts();
  const sortCounts = sort === 'most' || sort === 'least' ? counts : undefined;
  const songIds = useMemo(() => songs.map(tagKey), [songs]);
  const shownSongIds = useMemo(
    () => (shown ? shown.map((f) => songIds[f.index]) : songIds),
    [shown, songIds],
  );
  const playing = useMemo(
    () => plays(orderedDisplayedTracks(songs, shown, sort, sortCounts)),
    [songs, shown, sort, sortCounts],
  );

  const listId = likedListId(artistId);
  const effectiveListId = shown ? filteredListId(listId) : listId;
  const shownCount = shown ? shown.length : songs.length;
  const filterBarStyle = useFilterBarStyle();
  const hasMobileFilter = filterBarStyle === 'ribbon' || Boolean(search.q?.trim()) || filterActive(filter);
  const reserveMobileFilter = !desktop && songs.length > 0 && !search.open && hasMobileFilter;

  return (
    <div className={reserveMobileFilter ? 'pb-14' : undefined}>
      {saving && <SaveSelection scope="liked" filter={filter} onClose={() => setSaving(false)} onSaved={(r) => navigate(`/selection/${r.id}`)} />}
      <ListBar
        title={title}
        kind={by ? 'Из «Любимого»' : 'Плейлист'}
        back={back}
        tracks={playing}
        context="liked"
        listId={effectiveListId}
        offline={!scoped && res.data ? { key: 'liked', to: '/liked', tracks: plays(songs) } : undefined}
        searchAlone={search.alone}
        onSearchClose={search.dismiss}
        extra={
          songs.length > 0 ? (
            <>
              <FilterSearchHeaderButton search={search} filter={filter} />
              {songs.length > 1 && <SortHeaderButton sort={sort} setSort={setSort} allowCustomOrder={false} />}
            </>
          ) : undefined
        }
      />
      {res.data && !search.alone && (
        <PlaylistHero
          playlist={{ title, kind: by ? 'Из «Любимого»' : 'Плейлист', owners: [me.username], mark: LIKED_MARK }}
          facts={[shown ? `${tracksWord(shown.length)} из ${songs.length}` : tracksWord(songs.length), length ? fmtLength(length) : null]}
          tracks={playing}
          context="liked"
          listId={effectiveListId}
        />
      )}
      {res.loading && !res.data ? (
        <HeroSkeleton />
      ) : res.error && !res.data ? (
        <ErrorState text={res.error} onRetry={() => res.reload()} />
      ) : !songs.length ? (
        <Empty icon="heart" title="Пока ничего" text="Нажмите «+» у трека — он окажется здесь." />
      ) : (
        <>
          <PlaylistFilterBar
            search={search}
            songIds={songIds}
            shownSongIds={shownSongIds}
            filter={filter}
            onFilterChange={setFilter}
            shownCount={shownCount}
            onSaveSelection={() => setSaving(true)}
          />
          <SongList tracks={songs} found={shown} sort={sort} onSort={setSort} listId={effectiveListId} defaultDateIndex />
        </>
      )}
    </div>
  );
}

function PlaylistHeroLoading({
  title,
  kind,
  back,
  overBanner,
  playlist,
  facts,
}: {
  title: string;
  kind: string;
  back: string;
  overBanner?: boolean;
  playlist: Parameters<typeof PlaylistHero>[0]['playlist'];
  facts: (string | null | undefined)[];
}) {
  return (
    <div>
      <ListBar title={title} kind={kind} back={back} overBanner={overBanner} />
      <PlaylistHero playlist={playlist} facts={facts} />
      <SkeletonRows n={8} />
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
  const cachedSel = useMemo(() => (unsaved ? null : findCachedSelection(id)), [id, unsaved]);
  const selData = selections.data?.find((x) => String(x.id) === id) ?? cachedSel ?? undefined;
  const sel = { ...selections, data: selData };
  const scope = unsaved ? 'library' : selData?.scope;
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
    keep: scope ? `selection-scope:${scope}` : undefined,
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
  const filterBarStyle = useFilterBarStyle();
  const queryKey = unsaved ? route.query.toString() : '';
  const saved = sel.data?.filter;
  const [filter, setFilter] = useState<TagFilter>(() => (unsaved ? filterOfQuery(route.query) : (saved ?? {})));
  const [sort, setSort] = useListSort(`selection:${id}`);
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState(false);
  const [prevFilterSrc, setPrevFilterSrc] = useState<{ id: string | undefined; saved: TagFilter | undefined; queryKey: string }>({ id, saved, queryKey });
  if (prevFilterSrc.id !== id || prevFilterSrc.saved !== saved || prevFilterSrc.queryKey !== queryKey) {
    setPrevFilterSrc({ id, saved, queryKey });
    setFilter(unsaved ? filterOfQuery(route.query) : (saved ?? {}));
  }
  const updateFilter = (next: TagFilter) => {
    setFilter(next);
    if (unsaved && typeof window !== 'undefined') {
      const qs = queryOfFilter(next);
      const target = `#/selection/library${qs ? `?${qs}` : ''}`;
      setPrevFilterSrc({ id, saved, queryKey: qs });
      if (window.location.hash !== target) {
        window.history.replaceState(window.history.state, '', target);
        window.dispatchEvent(new Event(ROUTE_EVENT));
      }
    }
  };
  const tracks = useMemo(() => src.data?.tracks ?? [], [src.data]);
  const search = useListSearch(tracks, undefined, undefined, { keepQueryOnClose: true });
  const shown = useShown(tracks, search.found, filter);
  const counts = usePlayCounts();
  const sortCounts = sort === 'most' || sort === 'least' ? counts : undefined;
  const songIds = useMemo(() => tracks.map(tagKey), [tracks]);
  const shownSongIds = useMemo(
    () => (shown ? shown.map((f) => songIds[f.index]) : songIds),
    [shown, songIds],
  );
  const hasTags = filterActive(filter);
  const activeWords = hasTags ? (tags.loaded ? filterWords(filter, tags.byId) : 'Подборка по тегам') : '';
  const changed = !unsaved && !!saved && JSON.stringify(Object.entries(saved).sort(([a], [b]) => a.localeCompare(b))) !== JSON.stringify(Object.entries(filter).sort(([a], [b]) => a.localeCompare(b)));
  const name = unsaved ? (activeWords || 'Вся библиотека') : (sel.data?.name ?? 'Подборка');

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

  if (sel.loading && !sel.data && !unsaved) return (<><PageHeader hero title="Подборка" back="/tags" /><HeroSkeleton /></>);
  if (src.loading && !src.data && (unsaved || sel.data)) {
    const kind = unsaved ? 'Подборка по тегам' : 'Сохранённая подборка';
    return (
      <PlaylistHeroLoading
        title={name}
        kind={kind}
        back="/tags"
        playlist={{ title: name, kind, owners: [me.username], mark: { icon: 'filter' } }}
        facts={[unsaved ? activeWords || null : hasTags ? activeWords : null]}
      />
    );
  }
  if (src.loading && !src.data) return (<><PageHeader hero title="Подборка" back="/tags" /><HeroSkeleton /></>);
  if (!unsaved && !sel.data) return (<><PageHeader hero title="Подборка" back="/tags" /><ErrorState text={sel.error ?? 'Подборка не найдена'} onRetry={() => sel.reload()} /></>);
  if (!src.data) return (<><PageHeader hero title={name} back="/tags" /><ErrorState text={src.error ?? 'Не удалось получить треки'} onRetry={() => src.reload()} /></>);
  const displayedFound = shown ?? (hasTags ? [] : null);
  const playing = plays(orderedDisplayedTracks(tracks, displayedFound, sort, sortCounts));
  const list = shown ? shown.map((f) => tracks[f.index]) : tracks;
  const totalDuration = list.reduce((n, t) => n + (t.duration_s ?? 0), 0);
  const listId = selectionListId(id);
  const effectiveListId = shown ? (filteredListId(listId) ?? filteredListId('selection')) : listId;
  const hasMobileFilter = filterBarStyle === 'ribbon' || Boolean(search.q?.trim()) || filterActive(filter);
  const reserveMobileFilter = !desktop && tracks.length > 0 && !search.open && hasMobileFilter;
  return (
    <div className={reserveMobileFilter ? 'pb-14' : undefined}>
      {saving && <SaveSelection scope="library" filter={filter} onClose={() => setSaving(false)} onSaved={(r) => navigate(`/selection/${r.id}`, { replace: true })} />}
      <ListBar
        title={name}
        kind={unsaved ? 'Подборка по тегам' : 'Сохранённая подборка'}
        back="/tags"
        tracks={playing}
        context="selection"
        listId={effectiveListId}
        pin={!unsaved ? <PinButton target={{ kind: 'playlist', path: `/selection/${enc(id)}`, title: name }} /> : undefined}
        offline={!unsaved && list.length ? { key: `selection:${id}`, to: `/selection/${enc(id)}`, tracks: plays(list) } : undefined}
        searchAlone={search.alone}
        onSearchClose={search.dismiss}
        extra={
          !unsaved || tracks.length > 0 ? (
            <>
              {!unsaved && changed && hasTags && (
                <Button small variant="primary" busy={busy} onClick={() => void save()}>
                  Сохранить
                </Button>
              )}
              {!unsaved && (
                <IconButton
                  icon="trash"
                  size={20}
                  label="Удалить подборку"
                  onClick={() => void drop()}
                  className="text-muted hover:text-danger"
                />
              )}
              {tracks.length > 0 && <FilterSearchHeaderButton search={search} filter={filter} />}
              {tracks.length > 1 && <SortHeaderButton sort={sort} setSort={setSort} allowCustomOrder={false} />}
            </>
          ) : undefined
        }
      />
      {!search.alone && (
        <PlaylistHero
          playlist={{ title: name, kind: unsaved ? 'Подборка по тегам' : 'Сохранённая подборка', owners: [me.username], mark: { icon: 'filter' } }}
          facts={[
            unsaved ? (hasTags ? src.data.title : 'теги не выбраны') : src.data.title,
            !unsaved ? (hasTags ? activeWords : 'теги не выбраны') : null,
            shown ? `${tracksWord(list.length)} из ${tracks.length}` : tracksWord(list.length),
            totalDuration ? fmtLength(totalDuration) : null,
          ]}
          tracks={playing}
          context="selection"
          listId={effectiveListId}
        />
      )}
      {tracks.length > 0 ? (
        <>
          <PlaylistFilterBar
            search={search}
            songIds={songIds}
            shownSongIds={shownSongIds}
            filter={filter}
            onFilterChange={updateFilter}
            shownCount={list.length}
            onSaveSelection={unsaved ? () => setSaving(true) : undefined}
          />
          <SongList tracks={tracks} found={displayedFound} sort={sort} onSort={setSort} listId={effectiveListId} />
        </>
      ) : (
        <Empty icon="filter" title="Библиотека пуста" text="Пока нет треков для фильтрации." />
      )}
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
      toast(`«${title}» убран из плейлиста`, 'success', {
        label: 'Отменить',
        run: () => void api.addToPlaylist(playlistId, { track_ids: [trackId] }).then(() => refreshPlaylist(playlistId)),
      });
    },
    onError: (error, { playlistId }, original) => {
      if (original && queryClient.getQueryCache().find({ queryKey: qk.library.playlist(playlistId) }) === original) toastError(error);
    },
  });
  const desktop = useDesktop();
  const filterBarStyle = useFilterBarStyle();
  const online = useHubReachable();
  const parent = desktop ? '/playlists' : '/library';
  useSmartPage(`playlist:${id}`, p?.name ?? null);
  // the playlist is the Hub's: every track stands in its place, whether the library has its file yet or not
  const all = useMemo(() => p?.tracks ?? [], [p]);
  const search = useListSearch(all, undefined, undefined, { keepQueryOnClose: true });
  const [sort, setSort] = useListSort(`playlist:${id}`);
  const [viewing, setViewing] = useState(false);
  const [filter, setFilter] = useSavedTagFilter(`playlist:${id}`);
  const [saving, setSaving] = useState(false);
  const [savingPublic, setSavingPublic] = useState(false);
  const [inspectPair, setInspectPair] = useState<{ out: NdSongOut; in: NdSongOut } | null>(null);
  const shown = useShown(all, search.found, filter);
  const plListId = playlistListId(id);
  useEffect(() => {
    syncPlaylistMixState(plListId, Boolean(p?.mix_enabled), p?.transitions);
  }, [plListId, p?.mix_enabled, p?.transitions]);
  const counts = usePlayCounts();
  const sortCounts = sort === 'most' || sort === 'least' ? counts : undefined;
  const songIds = useMemo(() => all.map(tagKey), [all]);
  const shownSongIds = useMemo(
    () => (shown ? shown.map((f) => songIds[f.index]) : songIds),
    [shown, songIds],
  );
  const analyzedCount = useMemo(
    () => all.filter((t) => Boolean(t.file?.bpm || toCamelot(t.file?.musical_key))).length,
    [all],
  );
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

  const cachedPlaylist = useMemo(() => findCachedPlaylist(id), [id]);
  if (res.loading && !p) {
    if (!cachedPlaylist) return (<><PageHeader hero title="Плейлист" back={parent} /><HeroSkeleton /></>);
    const isForeign = cachedPlaylist.editable === false && cachedPlaylist.kind === 'user';
    const count = cachedPlaylist.song_count + (cachedPlaylist.pending_count ?? 0);
    return (
      <PlaylistHeroLoading
        title={cachedPlaylist.name}
        overBanner={Boolean(cachedPlaylist.banner_url)}
        kind={isForeign && cachedPlaylist.owner_name ? `Плейлист · ${cachedPlaylist.owner_name}` : 'Плейлист'}
        back={parent}
        playlist={{ ...playlistLook(cachedPlaylist, 600), cover: withCoverSize(cachedPlaylist.cover_url, 600) }}
        facts={[count > 0 ? tracksWord(count) : null]}
      />
    );
  }
  if (!p) return (<><PageHeader hero title="Плейлист" back={parent} /><ErrorState text={res.error ?? 'Плейлист не найден'} onRetry={() => res.reload()} /></>);
  const cover = withCoverSize(p.cover_url, 600) ?? p.tracks[0]?.cover_url;
  const playing = plays(orderedDisplayedTracks(all, shown, sort, sortCounts));
  const listId = playlistListId(id);
  const effectiveListId = shown ? filteredListId(listId) : listId;
  const shownCount = shown ? shown.length : all.length;
  const editable = p.editable !== false;
  const isForeignPublic = p.editable === false && p.kind === 'user';
  const showMixControl = !IOS_BROWSER && all.length > 1 && (editable || Boolean(p.mix_enabled));
  const canHarmonicSort = Boolean(p.mix_enabled) && editable && !shown && analyzedCount >= 2 && all.every((t) => t.library_track_id != null);
  const canReorder = editable && !shown && all.length > 1;
  const reorderDisabled = !online || pending.length > 0 || all.some((t) => !t.library_track_id);
  const hasMobileFilter = filterBarStyle === 'ribbon' || Boolean(search.q?.trim()) || filterActive(filter);
  const reserveMobileFilter = !desktop && !editing && all.length > 0 && !search.open && hasMobileFilter;

  const toggleSaveForeign = async () => {
    setSavingPublic(true);
    const wasSaved = Boolean(p.saved);
    const ok = await attempt(
      () => (wasSaved ? api.playlistUnsave(id) : api.playlistSave(id)),
      wasSaved ? 'Убрано из вашей медиатеки' : 'Плейлист сохранён в медиатеку',
    );
    setSavingPublic(false);
    if (ok) {
      res.setData((prev) => (prev ? { ...prev, saved: !wasSaved } : prev));
    }
  };
  const toggleMix = async () => {
    const nextEnabled = !p.mix_enabled;
    const updated = await attempt(
      () => api.playlistSetMix(id, nextEnabled),
      nextEnabled ? 'Режим «Микс» включён' : 'Режим «Микс» выключен',
    );
    if (updated) {
      res.setData((prev) => (prev ? { ...prev, mix_enabled: updated.mix_enabled } : prev));
    }
  };
  const runHarmonicSort = async () => {
    const sortedTracks = sortTracksHarmonically(all);
    const previous = all.map((t) => t.library_track_id);
    const track_ids = sortedTracks.map((t) => t.library_track_id);
    res.setData({ ...p, tracks: sortedTracks });
    try {
      await request('PUT', '/api/playlists/' + encodeURIComponent(id) + '/order', { json: { previous, track_ids } });
      setSort(null);
      toast('Треки выстроены по темпу и тональности', 'success', undefined, false, { icon: 'wave' });
    } catch (e) {
      res.setData((latest) => (latest ? { ...latest, tracks: all } : latest));
      toastError(e);
    } finally {
      res.reload(true);
    }
  };

  const menuPlaylist: MenuPlaylist = {
    id,
    name: p.name,
    editable: p.editable,
    is_public: p.is_public,
    cover_url: p.cover_url,
    banner_url: p.banner_url,
    onEditOrder: canReorder && !reorderDisabled
      ? () => {
          if (sort !== null) setSort(null);
          edit();
        }
      : undefined,
    onHarmonicSort: canHarmonicSort ? () => void runHarmonicSort() : undefined,
    onSaveSelection: filterActive(filter) ? () => setSaving(true) : undefined,
  };

  return (
    <div className={reserveMobileFilter ? 'pb-14' : undefined}>
      <ListBar
        title={p.name}
        overBanner={Boolean(p.banner_url)}
        kind={isForeignPublic && p.owner_name ? `Плейлист · ${p.owner_name}` : 'Плейлист'}
        back={parent}
        tracks={playing}
        context="playlist"
        listId={effectiveListId}
        searchAlone={search.alone}
        onSearchClose={search.dismiss}
        menu={
          <IconButton
            icon="more"
            label="Ещё"
            className="text-muted hover:text-fg"
            onClick={(e) => openPlaylistMenu(menuPlaylist, menuAtButton(e.currentTarget))}
          />
        }
        extra={
          !editing && all.length > 0 ? (
            <>
              {showMixControl && (
                <MixHeaderButton enabled={Boolean(p.mix_enabled)} editable={editable} onToggle={toggleMix} />
              )}
              <FilterSearchHeaderButton search={search} filter={filter} />
              {all.length > 1 && <SortHeaderButton sort={sort} setSort={setSort} allowCustomOrder />}
            </>
          ) : undefined
        }
        offline={{ key: `playlist:${id}`, to: `/playlist/${id}`, tracks: plays(all) }}
        like={
          isForeignPublic ? (
            <IconButton
              icon="heart"
              filled={Boolean(p.saved)}
              busy={savingPublic}
              label={p.saved ? 'Убрать из медиатеки' : 'Сохранить плейлист в медиатеку'}
              className={p.saved ? '!text-accent' : 'text-muted hover:text-fg'}
              onClick={() => void toggleSaveForeign()}
            />
          ) : undefined
        }
      />
      {viewing && <CoverView src={cover} title={p.name} playlistId={editable ? id : undefined} own={ownCover(p.cover_url)} onClose={closeCover} />}
      {!search.alone && (
        <div {...playlistMenuProps(menuPlaylist)}>
          <PlaylistHero
            playlist={{
              ...playlistLook(p),
              cover,
              ownerTo: isForeignPublic && p.owner_id != null ? `/user/${p.owner_id}` : undefined,
            }}
            onCover={() => setViewing(true)}
            facts={[
              editable && p.is_public === false ? 'скрытый' : null,
              shown ? `${tracksWord(shown.length)} из ${all.length}` : tracksWord(all.length),
              p.duration_s ? fmtLength(p.duration_s) : null,
            ]}
            tracks={playing}
            context="playlist"
            listId={effectiveListId}
          />
        </div>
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
          <PlaylistFilterBar
            search={search}
            songIds={songIds}
            shownSongIds={shownSongIds}
            filter={filter}
            onFilterChange={setFilter}
            shownCount={shownCount}
            editing={editing}
            onSaveSelection={() => setSaving(true)}
          />
          <SongList
            tracks={all}
            found={shown}
            sort={sort}
            onSort={setSort}
            listId={effectiveListId}
            mix={{
              enabled: Boolean(p.mix_enabled),
              transitions: p.transitions,
              onInspect: (outTrack, inTrack) => setInspectPair({ out: outTrack, in: inTrack }),
            }}
            extra={editable ? (t) => [{ icon: 'x', label: 'Убрать из плейлиста', shortcut: 'Del', onClick: () => remove(t) }] : undefined}
          />
          {inspectPair && (
            <PlaylistTransitionSheet
              playlistId={id}
              listId={effectiveListId ?? plListId}
              outTrack={inspectPair.out}
              inTrack={inspectPair.in}
              initial={inspectPair.out.library_track_id != null ? p.transitions?.[String(inspectPair.out.library_track_id)] : undefined}
              editable={editable}
              onSaved={(trackId, cfg) => {
                res.setData((prev) => {
                  if (!prev) return prev;
                  const nextTransitions = { ...prev.transitions };
                  if (cfg.preset === 'auto' && cfg.bars === 4) delete nextTransitions[String(trackId)];
                  else nextTransitions[String(trackId)] = cfg;
                  return { ...prev, transitions: nextTransitions };
                });
              }}
              onClose={() => setInspectPair(null)}
            />
          )}
          {editable && !shown && !search.alone && <PlaylistRecs key={id} playlistId={id} trackCount={all.length} />}
        </>
      ) : (
        <Empty icon="playlist" title="Плейлист пуст" text="Добавляйте треки через ⋯ → «Добавить в плейлист»." />
      )}
    </div>
  );
}
