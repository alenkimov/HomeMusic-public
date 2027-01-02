import { queryClient } from '../lib/queryClient';
import { MusicShelf } from '../components/MusicShelf';
import { VirtualRows } from '../components/VirtualRows';
import { useCallback, useContext, memo, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import { api, isAbort, peekCache, searchTracksCacheKey, withQuery } from '../api/client';
import type { CatalogPlaylist, NdLikedOut, Candidate, SearchArtistOut, SearchOut, SearchRecentIn, SearchTrackOut, SearchTracksOut } from '../api/types';
import { ArtistBubble, ReleaseCard, TrackRow, TrackTableHeader, listenTrack } from '../components/catalog';
import { ContextMenu, useContextMenu } from '../components/ContextMenu';
import { useMarkActions } from '../components/LibraryMarks';
import { RecentSearches } from '../components/RecentSearches';
import { TrackTable } from '../components/TrackTable';
import { SourceStatuses } from '../components/SourceStatuses';
import { CatalogSourceMarks } from '../components/CatalogSourceMarks';
import { CandidateRow, fileRef } from '../components/candidate';
import { ServiceText } from '../components/ServiceBadge';
import { Icon } from '../components/Icon';
import { MobileSearchDock } from '../components/MobileSearchDock';
import { Button, Cover, Empty, ErrorState, IconButton, Notice, PageBar, SectionTitle, Segmented, SkeletonRows, Spinner, cx } from '../components/ui';
import { cascadeProps, useCascadeOnce } from '../components/Skeletons';
import { startDownload } from '../lib/actions';
import { useDesktop } from '../lib/desktop';
import { setGlobalSearchQuery, setGlobalSearchTab, syncGlobalSearchFromRoute, useGlobalSearch } from '../lib/globalSearchStore';
import { primeMobileSearchFocus } from '../lib/mobileSearch';
import { keptPlayableTracks } from '../lib/offline';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { extendQueue, markQueued, useListen } from '../lib/listen';
import { playSpotifyPlaylist } from '../lib/quickPlay';
import { PlaylistRow } from '../components/Playlist';
import { RouteBackground, albumPath, artistPath, enc, navigate } from '../lib/router';
import { attempt } from '../lib/ui';
import { useLiveSearch } from '../lib/search';
import { getTrackIndex, searchTrackIndex } from '../lib/trackSearch';
import { spotifyURL } from '../lib/spotify';
import { useRegisterPullSearch } from '../lib/topPull';
import { FOCUS_SEARCH } from '../components/TabBar';

type SearchTab = 'catalog' | 'files' | 'reuploads';

export const searchTab = (v: string | null): SearchTab => (v === 'files' || v === 'reuploads' ? v : 'catalog');

/** Debounces incremental typing while letting clear, Enter, recent picks and URL nav settle on the same frame. */
function useSettledQuery(query: string, immediateSeq: number, ms = 160): string {
  const [settled, setSettled] = useState(query);
  const [lastSeq, setLastSeq] = useState(immediateSeq);
  if (!query && settled !== '') {
    setSettled('');
  } else if (immediateSeq !== lastSeq) {
    setLastSeq(immediateSeq);
    if (settled !== query) setSettled(query);
  }
  useEffect(() => {
    if (query === settled) return;
    const t = window.setTimeout(() => setSettled(query), ms);
    return () => window.clearTimeout(t);
  }, [query, settled, ms]);
  return settled;
}

function SearchFilterStrip({
  desktop,
  inFiles,
  loading,
  sources,
  onSetTab,
}: {
  desktop: boolean;
  inFiles: boolean;
  loading: boolean;
  sources: ReturnType<typeof useLiveSearch>['sources'];
  onSetTab: (tab: 'catalog' | 'files') => void;
}) {
  return (
    <div className={cx('relative flex min-h-11 flex-wrap items-center justify-between gap-x-2 hm-filter-bar', !desktop && 'mt-1')}>
      <Segmented<'catalog' | 'files'>
        label="Где искать"
        value={inFiles ? 'files' : 'catalog'}
        onChange={onSetTab}
        options={[
          { value: 'catalog', label: 'Музыка' },
          { value: 'files', label: 'Файлы' },
        ]}
      />
      {sources.length > 0 ? (
        <SourceStatuses sources={sources} label="Статусы источников поиска" />
      ) : loading ? (
        <div className="flex h-11 shrink-0 items-center gap-1.5 px-1 text-xs text-muted" role="status" aria-label="Поиск в источниках">
          <span className="hm-spin h-3 w-3 rounded-full border-[1.5px] border-info border-r-transparent motion-reduce:animate-none" />
          <span className="hidden sm:inline">Источники…</span>
        </div>
      ) : null}
    </div>
  );
}

export function SearchPage({ initialQuery, initialTab }: { initialQuery: string; initialTab: SearchTab }) {
  const desktop = useDesktop();
  const background = useContext(RouteBackground);
  const globalSearch = useGlobalSearch();
  const [localQ, setLocalQ] = useState(initialQuery);
  const [localTab, setLocalTab] = useState<SearchTab>(initialTab);
  const [localImmediateSeq, setLocalImmediateSeq] = useState(0);
  const [mobileFocusSeq, setMobileFocusSeq] = useState(0);

  const q = desktop ? globalSearch.query : localQ;
  const tab = desktop ? globalSearch.tab : localTab;
  const immediateSeq = desktop ? globalSearch.immediateSeq : localImmediateSeq;
  const setTab = useCallback(
    (next: SearchTab) => {
      if (desktop) setGlobalSearchTab(next);
      else setLocalTab(next);
    },
    [desktop],
  );

  // Only delay the network while typing. A cached hit, clear, Enter, recent pick or pasted link acts immediately.
  const query = q.trim();
  const dq = useSettledQuery(query, immediateSeq, 160);
  const publicLink = spotifyURL(query);
  const online = useHubReachable();
  const inFiles = tab === 'files' || tab === 'reuploads';
  const scope = tab === 'files' ? 'sources' : tab === 'reuploads' ? 'reuploads' : 'catalog';
  const search = useLiveSearch(query, scope, online && !!query && !publicLink, query === dq);
  // Progress events often change only the source strip, not a single result.
  const { data, loading, error, reload } = search;
  const results = useMemo(() => ({ data, loading, error, reload }), [data, loading, error, reload]);
  const showFiles = useCallback(() => setTab('files'), [setTab]);
  const toggleReuploads = useCallback((on: boolean) => setTab(on ? 'reuploads' : 'files'), [setTab]);
  const pickRecent = useCallback(
    (next: string) => {
      if (desktop) {
        setGlobalSearchQuery(next, { immediate: true });
      } else {
        setLocalQ(next);
        setLocalImmediateSeq((n) => n + 1);
      }
    },
    [desktop],
  );

  const syncedRouteRef = useRef<{ q: string; tab: SearchTab } | null>(null);
  const skipNextUrlSyncRef = useRef(false);

  // External navigation to /search?q=… (links, Browser Back/Forward) replaces desktop store query/tab immediately.
  useEffect(() => {
    if (!desktop) return;
    const prev = syncedRouteRef.current;
    if (prev !== null && prev.q === initialQuery && prev.tab === initialTab) return;
    syncedRouteRef.current = { q: initialQuery, tab: initialTab };
    syncGlobalSearchFromRoute(initialQuery, initialTab);
    skipNextUrlSyncRef.current = true;
  }, [desktop, initialQuery, initialTab]);

  // Keep the query in the URL so "back" from an artist/album restores the results.
  useEffect(() => {
    if (skipNextUrlSyncRef.current) {
      skipNextUrlSyncRef.current = false;
      return;
    }
    if (background || query !== dq) return;
    const target = withQuery('/search', { q: dq, tab: tab === 'catalog' ? undefined : tab });
    if (window.location.hash !== '#' + target) navigate(target, { replace: true });
  }, [background, query, dq, tab]);

  // Mobile external navigation sync.
  const [prevInitialQuery, setPrevInitialQuery] = useState(initialQuery);
  if (!desktop && prevInitialQuery !== initialQuery) {
    setPrevInitialQuery(initialQuery);
    if (localQ.trim() !== initialQuery) {
      setLocalQ(initialQuery);
      setLocalImmediateSeq((n) => n + 1);
    }
  }
  const [prevInitialTab, setPrevInitialTab] = useState(initialTab);
  if (!desktop && prevInitialTab !== initialTab) {
    setPrevInitialTab(initialTab);
    setLocalTab(initialTab);
  }

  const commitMobileSearch = useCallback(() => {
    const link = spotifyURL(localQ);
    if (link) { navigate(`/open?url=${enc(link)}`); return; }
    setLocalImmediateSeq((n) => n + 1);
    if (localQ.trim().length >= 2) remember({ kind: 'query', title: localQ.trim() });
  }, [localQ]);

  useEffect(() => {
    if (desktop) return;
    const focus = () => setMobileFocusSeq((n) => n + 1);
    window.addEventListener(FOCUS_SEARCH, focus);
    return () => window.removeEventListener(FOCUS_SEARCH, focus);
  }, [desktop]);

  useRegisterPullSearch(
    !desktop
      ? () => {
          primeMobileSearchFocus();
          window.dispatchEvent(new Event(FOCUS_SEARCH));
        }
      : null,
  );

  const filterBar = query && !publicLink && (
    <SearchFilterStrip desktop={desktop} inFiles={inFiles} loading={search.loading} sources={search.sources} onSetTab={setTab} />
  );

  return (
    <div>
      {desktop ? (
        filterBar ? (
          <PageBar className="pt-safe sticky top-(--page-top) z-20 bg-bg px-4 pb-1 pt-1 lg:px-6">
            <h1 className="sr-only">Поиск</h1>
            {filterBar}
          </PageBar>
        ) : (
          <h1 className="sr-only">Поиск</h1>
        )
      ) : (
        <PageBar className="pt-safe sticky top-(--page-top) z-20 bg-bg px-4 pb-1 lg:px-6">
          <h1 className={query ? 'pt-2 text-lg font-bold' : 'hm-page-title flex min-h-14 items-center pt-1'}>Поиск</h1>
          {filterBar}
        </PageBar>
      )}

      {publicLink ? (
        <div className="px-4 py-4 lg:px-6"><Button icon="link" disabled={!online} onClick={() => navigate(`/open?url=${enc(publicLink)}`)}>Открыть ссылку Spotify</Button></div>
      ) : !q.trim() ? (
        <RecentSearches onPick={pickRecent} />
      ) : !online && !search.data ? (
        inFiles ? (
          <Empty icon="radio" title="Поиск файлов требует сеть" text="Переключитесь на каталог, чтобы искать среди треков на устройстве.">
            <Button small variant="primary" onClick={() => setTab('catalog')}>Искать на устройстве</Button>
          </Empty>
        ) : (
          <LocalMatches query={query} offline />
        )
      ) : !inFiles && search.loading && !search.data ? (
        <LocalMatches query={query} />
      ) : !inFiles ? (
        <CatalogResults q={query} search={results} onSearchFiles={showFiles} />
      ) : (
        <FileResults search={results} reuploads={tab === 'reuploads'} onToggleReuploads={toggleReuploads} />
      )}
      {!desktop && (
        <>
          <div aria-hidden="true" className="h-14" />
          <MobileSearchDock open value={localQ} onChange={setLocalQ} onSubmit={commitMobileSearch} focusSeq={mobileFocusSeq} placeholder="Что ищем?" />
        </>
      )}
    </div>
  );
}

type SearchRun = Pick<ReturnType<typeof useLiveSearch>, 'data' | 'loading' | 'error' | 'reload'>;

/** «Недавнее» gets a line: a result was opened, or a query asked for. It is a convenience — a line that could not
 * be written is not worth a word to the listener. */
function remember(item: SearchRecentIn) {
  void api.rememberSearch(item).catch((e) => console.debug('remember search failed', e));
}

/** Tracks of the list from its end at which the next page starts loading. */
const MORE_AT = 10;

interface MoreTracks {
  q: string;
  first: SearchOut | undefined;
  pages: SearchTrackOut[][];
  next: number | null;
  loading: boolean;
  failed: boolean;
}

/** Pages loaded earlier for this search are still in the request cache: "back" to the results gets them (and the
 * scroll position) again at once. */
function restoreMore(q: string, first: SearchOut | undefined): MoreTracks {
  const pages: SearchTrackOut[][] = [];
  let next = first?.tracks_next ?? null;
  for (let p: SearchTracksOut | undefined; next !== null && (p = peekCache(searchTracksCacheKey(q, next))); ) {
    pages.push(p.tracks);
    next = p.next_offset ?? null;
  }
  return { q, first, pages, next, loading: false, failed: false };
}

/** The search's tracks, more of them as the list is scrolled (GET /api/search/tracks): the next page is asked for
 * when the row `MORE_AT` from the end comes into view, until the catalog has no more. */
function useMoreTracks(q: string, first: SearchOut | undefined) {
  const [st, setSt] = useState(() => restoreMore(q, first));
  const ctl = useRef<AbortController | null>(null);
  let cur = st;
  if (st.q !== q || st.first !== first) {
    cur = restoreMore(q, first);
    setSt(cur);
  }
  // a new search: the page being loaded for the old one is not needed
  useEffect(() => () => ctl.current?.abort(), [q, first]);

  const tracks = useMemo(() => {
    const seen = new Set<string>();
    return [...(cur.first?.tracks ?? []), ...cur.pages.flat()].filter((t) => !seen.has(t.ref) && !!seen.add(t.ref));
  }, [cur.first, cur.pages]);

  const loadMore = () => {
    if (cur.loading || cur.next === null) return;
    const { q: forQ, first: forFirst, next } = cur;
    const c = new AbortController();
    ctl.current?.abort();
    ctl.current = c;
    const same = (s: MoreTracks) => s.q === forQ && s.first === forFirst;
    setSt((s) => (same(s) ? { ...s, loading: true, failed: false } : s));
    api.searchTracks(forQ, next, c.signal).then(
      (p) => setSt((s) => (same(s) && !c.signal.aborted ? { ...s, pages: [...s.pages, p.tracks], next: p.next_offset ?? null, loading: false } : s)),
      (e) => {
        if (c.signal.aborted || isAbort(e)) return;
        setSt((s) => (same(s) ? { ...s, loading: false, failed: true } : s));
      },
    );
  };

  // the row MORE_AT from the end (the last one in a short list) is watched; when the list grows, the next one is
  const trigger = cur.next !== null && !cur.loading && !cur.failed ? Math.max(0, tracks.length - MORE_AT) : -1;
  const sentinel = useRef<HTMLDivElement>(null);
  const loadRef = useRef(loadMore);
  useEffect(() => {
    loadRef.current = loadMore;
  });
  useEffect(() => {
    const el = sentinel.current;
    if (trigger < 0 || !el || typeof IntersectionObserver === 'undefined') return;
    // a row above the screen counts too: a fast fling may pass it between two frames
    const o = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting || e.boundingClientRect.bottom < 0)) loadRef.current();
    }, { rootMargin: `0px 0px ${MORE_AT * 56}px 0px` });
    o.observe(el);
    return () => o.disconnect();
  }, [trigger, tracks]);

  // the player plays on through the tracks loaded after it started
  useEffect(() => {
    extendQueue(tracks.map(listenTrack));
  }, [tracks]);

  return { tracks, trigger, sentinel, loading: cur.loading, failed: cur.failed, loadMore };
}

/** The artists found: the ones looked for, then «Скрытые · N» — the pages with no music and the ones hidden by hand,
 * shown dimmed on a press. A profile is hidden from the search (and brought back) from its ⋯. */
function FoundArtists({ artists, query }: { artists: SearchArtistOut[]; query: string }) {
  const [moved, setMoved] = useState<Record<string, boolean>>({}); // hidden or brought back by hand here
  const [open, setOpen] = useState(false);
  const why = (a: SearchArtistOut) => (a.ref in moved ? (moved[a.ref] ? 'hidden' : a.hidden === 'empty' ? 'empty' : null) : a.hidden ?? null);
  const shown = artists.filter((a) => !why(a));
  const apart = artists.filter((a) => why(a));
  const bubble = (a: SearchArtistOut, dim: boolean) => (
    <Opened key={a.ref} className={dim ? 'opacity-50 transition hover:opacity-100' : undefined} item={{ kind: 'artist', ref: a.ref, title: a.name, cover_url: a.picture_small_url ?? a.picture_url, link: artistPath(a) }}>
      <ArtistBubble artist={a} search={{ hidden: why(a) === 'hidden', onChange: (hidden) => setMoved((m) => ({ ...m, [a.ref]: hidden })) }} />
      <div className="mt-1 flex justify-center">
        {dim ? <span className="text-[12px] text-dim">{why(a) === 'empty' ? 'пустая страница' : 'скрыт'}</span> : <CatalogSourceMarks services={a.found_in} />}
      </div>
    </Opened>
  );
  if (!shown.length && !apart.length) return null;
  return (
    <section aria-label="Исполнители">
      <MusicShelf storageKey={`search:${query}:artists`} title="Исполнители" layout="artists">
        {shown.map((a) => bubble(a, false))}
        {apart.length > 0 && (
          <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
            title={open ? 'Убрать скрытых' : 'Пустые страницы исполнителей и скрытые вручную'}
            className="flex w-24 shrink-0 flex-col items-center justify-start gap-2 pt-8 text-center text-[13px] text-muted hover:text-fg">
            <span className="flex h-11 w-11 items-center justify-center rounded-full bg-fg/10">
              <Icon name={open ? 'back' : 'more'} size={20} />
            </span>
            {open ? 'Свернуть' : `Скрытые · ${apart.length}`}
          </button>
        )}
        {open && apart.map((a) => bubble(a, true))}
      </MusicShelf>
    </section>
  );
}

const CatalogResults = memo(function CatalogResults({ q, search, onSearchFiles }: { q: string; search: SearchRun; onSearchFiles: () => void }) {
  const data = search.data && 'library' in search.data ? search.data : undefined;
  const more = useMoreTracks(q, data);
  const playlists = data?.playlists ?? [];
  const cascade = useCascadeOnce(Boolean(data && (data.artists.length || data.albums.length || playlists.length)), q);
  const empty = !!data && !data.library.length && !data.artists.length && !data.albums.length && !data.tracks.length && !playlists.length;
  if (search.loading && (!data || empty)) return <LocalMatches query={q} />;
  if (search.error && !data) return <ErrorState text={search.error} onRetry={search.reload} />;
  if (!data) return null;
  return (
    <div className="pb-4">
      {search.error && <ErrorState text={search.error} onRetry={search.reload} />}
      {data.errors.length > 0 && (
        <div className="px-4 pt-2 lg:px-6">
          <Notice><ServiceText text={data.errors.join('. ')} /></Notice>
        </div>
      )}
      {empty && !search.error && (
        <Empty
          icon="search"
          title="Ничего не найдено"
          text="Попробуйте другое написание или поищите в файлах."
        >
          <Button variant="primary" icon="search" onClick={onSearchFiles}>Искать в файлах</Button>
        </Empty>
      )}

      <div className="@container">
        <div className="grid gap-3 px-4 lg:px-6 [&>section]:min-w-0 @[54rem]:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] [&>section:only-child]:col-span-full">
          {data.artists.length > 0 && <FoundArtists key={q} artists={data.artists} query={q} />}

          {data.albums.length > 0 && (
            <section aria-label="Альбомы">
              <MusicShelf title="Альбомы" layout="releases" storageKey={`search:${q}:albums`}>
                {data.albums.map((a, i) => {
                  const cp = cascadeProps(i, cascade);
                  return (
                    <Opened key={a.ref} item={{ kind: 'album', ref: a.ref, title: a.title, subtitle: a.artist, cover_url: a.cover_small_url ?? a.cover_url, link: albumPath(a) }}>
                      <div className={cp.className} style={cp.style}>
                        <ReleaseCard album={a} showArtist showSources />
                      </div>
                    </Opened>
                  );
                })}
              </MusicShelf>
            </section>
          )}

        </div>
      </div>

      {more.tracks.length > 0 && (
        <section aria-label="Треки">
          <SectionTitle page>Треки</SectionTitle>
          <TrackTable tracks={more.tracks} numbered album>
            <TrackTableHeader numbered album />
            <VirtualRows items={more.tracks} rowKey={(t) => t.ref} render={(t, i) => (
              <Opened key={t.ref} item={{ kind: 'track', ref: t.ref, title: t.title, subtitle: t.artists?.length ? t.artists.join(', ') : t.artist, cover_url: t.cover_small_url ?? t.cover_url, link: t.album_ref ? `/album/${enc(t.album_ref)}` : null }}>
                <TrackRow track={t} showAlbum queue={more.tracks} index={i + 1} foundIn={t.found_in} />
              </Opened>
            )} />
            <div ref={more.sentinel} aria-hidden />
          </TrackTable>
          {more.loading && (
            <div className="flex justify-center py-4 text-muted" role="status" aria-label="Загружаю ещё">
              <Spinner size={20} />
            </div>
          )}
          {more.failed && (
            <div className="flex items-center justify-center gap-3 px-4 py-3 text-sm text-muted lg:px-6">
              Не удалось загрузить ещё
              <Button small variant="ghost" onClick={more.loadMore}>
                Повторить
              </Button>
            </div>
          )}
        </section>
      )}

      {playlists.length > 0 && (
        <section aria-label="Плейлисты">
          <SectionTitle page>Плейлисты</SectionTitle>
          <ul className="space-y-1 px-2 lg:px-4">
            {playlists.slice(0, 6).map((p, i) => {
              const cp = cascadeProps(i, cascade);
              return (
                <li key={p.id} className={cp.className} style={cp.style}>
                  <SearchPlaylistRow playlist={p} query={q} />
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {!empty && !search.loading && (
        <div className="mt-4 flex flex-col items-center gap-2 border-t border-line/60 px-4 pt-5 text-center lg:px-6">
          <p className="text-xs text-muted">Не нашлась нужная версия, ремикс или бутлег?</p>
          <Button small variant="ghost" icon="search" onClick={onSearchFiles}>
            Искать в файлах
          </Button>
        </div>
      )}
    </div>
  );
});

/** A Spotify playlist search result with hover play-over-cover, quick save-to-library heart, and context menu. */
function SearchPlaylistRow({ playlist: p, query }: { playlist: CatalogPlaylist; query: string }) {
  const [playBusy, setPlayBusy] = useState(false);
  const [importBusy, setImportBusy] = useState(false);
  const menu = useContextMenu();
  const { marks, toggle } = useMarkActions();
  const canonicalPath = `/spotify/playlist/${enc(p.id)}`;
  const to = `${canonicalPath}?q=${enc(query)}`;
  const markTarget = { kind: 'playlist' as const, path: canonicalPath, title: p.title, cover: p.cover_url, artist: p.owner ?? 'Spotify' };
  const rowMark = marks.find((m) => m.path === canonicalPath);
  const liked = !!rowMark?.liked;
  const pinned = !!rowMark?.pinned;

  const handlePlay = async () => {
    if (playBusy) return;
    setPlayBusy(true);
    try {
      await playSpotifyPlaylist(p.id, to);
    } finally {
      setPlayBusy(false);
    }
  };

  const handleImport = async () => {
    if (importBusy) return;
    setImportBusy(true);
    const imp = await attempt(() => api.createImport({ source: 'spotify', method: 'link', url: `spotify:playlist:${p.id}` }));
    setImportBusy(false);
    if (imp) navigate(`/import/${imp.id}`);
  };

  return (
    <div className="group relative">
      <PlaylistRow
        playlist={{ title: p.title, to, cover: p.cover_url, kind: 'Плейлист Spotify', owners: p.owner ? [p.owner] : ['Spotify'], count: p.total_tracks }}
        className="rounded-lg !px-2 transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11]"
        onMenu={menu.openAt}
        actions={
          <IconButton
            icon="heart"
            filled={liked}
            size={19}
            aria-pressed={liked}
            label={liked ? `Убрать «${p.title}» из любимых` : `Добавить «${p.title}» в любимые`}
            onClick={() => toggle(markTarget, 'like', !liked)}
            className={cx('!h-10 !w-10 shrink-0', liked ? '!text-accent' : 'text-muted hover:text-fg')}
          />
        }
      />
      <button
        type="button"
        aria-label={`Слушать плейлист «${p.title}»`}
        title={`Слушать «${p.title}»`}
        disabled={playBusy}
        onClick={(e) => { e.stopPropagation(); void handlePlay(); }}
        className={cx(
          'group/play absolute left-2 top-1/2 flex h-12 w-12 -translate-y-1/2 items-center justify-center rounded-md bg-black/60 text-white transition-[opacity,background-color] duration-150 hover:bg-black/75 focus-visible:opacity-100',
          playBusy ? 'opacity-100' : 'opacity-0 group-hover:opacity-100',
        )}
      >
        {playBusy ? <Spinner size={18} /> : <Icon name="play" size={20} filled className="transition-transform duration-150 group-active/play:scale-90" />}
      </button>
      {menu.shown && (
        <ContextMenu
          at={menu.at}
          head={{ title: p.title, sub: p.owner || 'Spotify', cover: <Cover src={p.cover_url} size={44} icon="playlist" /> }}
          onClose={menu.close}
          entries={[
            { icon: 'play', label: 'Слушать', onSelect: () => void handlePlay() },
            { icon: 'playlist', label: 'Открыть плейлист', onSelect: () => navigate(to) },
            'sep',
            { icon: 'heart', label: liked ? 'Убрать из любимых' : 'Добавить в любимые', active: liked, onSelect: () => toggle(markTarget, 'like', !liked) },
            { icon: 'pin', label: pinned ? 'Открепить плейлист' : 'Закрепить плейлист', active: pinned, onSelect: () => toggle(markTarget, 'pin', !pinned) },
            { icon: 'transfer', label: 'Импортировать в библиотеку', disabled: importBusy, onSelect: () => void handleImport() },
          ]}
        />
      )}
    </div>
  );
}

/** A result of the search: whatever is done with it — opened, played, ♥ — it was found, and goes to «Недавнее». */
function Opened({ item, className, children }: { item: SearchRecentIn; className?: string; children: ReactNode }) {
  return (
    <div className={className} onClickCapture={(e) => {
      if (!(e.target instanceof Element && e.target.closest('[data-source-details]'))) remember(item);
    }}>
      {children}
    </div>
  );
}

const FileResults = memo(function FileResults({ search, reuploads, onToggleReuploads }: { search: SearchRun; reuploads: boolean; onToggleReuploads: (on: boolean) => void }) {
  const [queued, setQueued] = useState<Record<string, 'busy'>>({});
  const data = search.data && 'candidates' in search.data ? search.data : undefined;

  const download = async (c: Candidate) => {
    const key = fileRef(c);
    setQueued((m) => ({ ...m, [key]: 'busy' }));
    const r = await startDownload({ items: [{ artist: c.artist, title: c.title, explicit: c.explicit ?? null, duration_s: c.duration_s ?? null, candidate: c }] });
    if (r) markQueued(fileRef(c)); // the player shows it too
    setQueued((m) => {
      const next = { ...m };
      delete next[key];
      return next;
    });
  };

  return (
    <div className="pb-4">
      <div className="mb-2 px-4 lg:px-6">
        <div className="hm-filter-bar">
          <Segmented label="Тип файлов" value={reuploads ? 'reuploads' : 'all'}
            onChange={(v) => onToggleReuploads(v === 'reuploads')}
            options={[{ value: 'all', label: 'Все файлы' }, { value: 'reuploads', label: 'Перезаливы без цензуры' }]} />
        </div>
      </div>
      {search.loading && !data?.candidates.length && <SkeletonRows n={reuploads ? 4 : 6} />}
      {search.error && <ErrorState text={search.error} onRetry={search.reload} />}
      {!!data?.errors.length && (
        <div className="px-4 pt-2 lg:px-6">
          <Notice><ServiceText text={data.errors.join('. ')} /></Notice>
        </div>
      )}
      {!search.loading && !search.error && data && !data.candidates.length && (
        <Empty icon="search" title={reuploads ? 'Перезаливов не нашлось' : 'Файлы не найдены'} />
      )}
      {!!data?.candidates.length && (
        <VirtualRows items={data.candidates} estimate={96} rowKey={fileRef} render={(c) => (
          <CandidateRow c={c} queue={data.candidates} action={<FileAction c={c} st={queued[fileRef(c)]} onDownload={() => download(c)} />} />
        )} />
      )}
    </div>
  );
});

/** «Скачать этот файл», or «В очереди» once it is queued (here, or from the player while it played). */
function FileAction({ c, st, onDownload }: { c: Candidate; st?: 'busy'; onDownload: () => void }) {
  const dl = useListen((s) => s.downloads.get(fileRef(c)));
  const status = dl === 'done' ? 'В библиотеке' : dl ? 'В очереди' : undefined;
  return <IconButton icon={status ? 'check' : 'download'} label={(status ?? 'Скачать') + ' · ' + c.title}
    disabled={!!status} busy={st === 'busy'} onClick={onDownload} size={19}
    className={status ? '!text-accent disabled:!opacity-100' : 'text-muted'} />;
}

const subscribeLikedCache = (listener: () => void) =>
  queryClient.getQueryCache().subscribe((event) => {
    const key = event.query.queryKey;
    if (key[0] === 'library' && key[1] === 'liked' && key[2] === 'all') listener();
  });

const getLikedSongsSnapshot = () => queryClient.getQueryData<NdLikedOut>(qk.library.liked())?.songs;

const LocalMatches = memo(function LocalMatches({ query, offline = false }: { query: string; offline?: boolean }) {
  const songs = useSyncExternalStore(subscribeLikedCache, getLikedSongsSnapshot, getLikedSongsSnapshot);
  const pool = useMemo(() => {
    if (!offline) return songs ?? [];
    const seen = new Set<string>();
    const out = [...keptPlayableTracks(), ...(songs ?? [])].filter((t) => {
      const k = t.nd_song_id ? `nd:${t.nd_song_id}` : t.ref;
      if (!k || seen.has(k)) return false;
      seen.add(k);
      return true;
    });
    return out;
  }, [offline, songs]);
  const matches = useMemo(() => {
    if (!pool.length || !query) return [];
    const hits = searchTrackIndex(getTrackIndex(pool), query);
    return hits.slice(0, offline ? 40 : 8).map((h) => pool[h.index]);
  }, [offline, pool, query]);
  if (matches.length) {
    return (
      <section>
        <SectionTitle page>{offline ? 'На устройстве и в библиотеке' : 'Из любимого'}</SectionTitle>
        <TrackTable tracks={matches}>{matches.map((t) => <TrackRow key={t.ref} track={t} queue={matches} />)}</TrackTable>
      </section>
    );
  }
  if (offline) {
    return (
      <Empty
        icon="search"
        title="На устройстве не найдено"
        text="В скачанных плейлистах и кэше «Любимого» нет совпадений. Полный каталог откроется, когда появится сеть."
      />
    );
  }
  return <div className="px-4 py-2 text-sm text-muted lg:px-6" role="status">Ищем «{query}»…</div>;
});
