import { queryClient } from '../lib/queryClient';
import { MusicShelf } from '../components/MusicShelf';
import { VirtualRows } from '../components/VirtualRows';
import { TrackTitle } from '../components/TrackTitle';
import { useCallback, useContext, memo, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import { api, errorMessage, isAbort, peekCache, searchTracksCacheKey, withQuery } from '../api/client';
import type { CatalogPlaylist, NdLikedOut, Candidate, SearchArtistOut, SearchOut, SearchRecent, SearchRecentIn, SearchTrackOut, SearchTracksOut } from '../api/types';
import { ArtistBubble, ReleaseCard, TrackRow, TrackTableHeader, listenTrack } from '../components/catalog';
import { ContextMenu, useContextMenu } from '../components/ContextMenu';
import { LikeButton } from '../components/LikeButton';
import { useMarkActions } from '../components/LibraryMarks';
import { SaveButton } from '../components/PlaylistsButton';
import { TrackTable } from '../components/TrackTable';
import { SourceStatuses } from '../components/SourceStatuses';
import { CatalogSourceMarks } from '../components/CatalogSourceMarks';
import { CandidateRow, fileRef } from '../components/candidate';
import { ServiceText } from '../components/ServiceBadge';
import { Icon } from '../components/Icon';
import { Button, Cover, Empty, ErrorState, IconButton, Notice, PageBar, SectionTitle, Segmented, SkeletonRows, Spinner, cx } from '../components/ui';
import { startDownload } from '../lib/actions';
import { useHubEvent } from '../lib/events';
import { keptPlayableTracks } from '../lib/offline';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { onHubBack, useHubReachable } from '../lib/reach';
import { isCommittedEnter } from '../lib/keys';
import { extendQueue, listen, markQueued, useListen } from '../lib/listen';
import { playCatalogAlbum, playSpotifyPlaylist } from '../lib/quickPlay';
import { PlaylistRow } from '../components/Playlist';
import { RouteBackground, albumPath, artistPath, enc, matchPath, navigate } from '../lib/router';
import { attempt } from '../lib/ui';
import { useLiveSearch } from '../lib/search';
import { getTrackIndex, searchTrackIndex } from '../lib/trackSearch';
import { spotifyURL } from '../lib/spotify';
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

export function SearchPage({ initialQuery, initialTab }: { initialQuery: string; initialTab: SearchTab }) {
  const background = useContext(RouteBackground);
  const [q, setQ] = useState(initialQuery);
  const [tab, setTab] = useState<SearchTab>(initialTab);
  const [immediateSeq, setImmediateSeq] = useState(0);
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
  const showFiles = useCallback(() => setTab('files'), []);
  const toggleReuploads = useCallback((on: boolean) => setTab(on ? 'reuploads' : 'files'), []);
  const pickRecent = useCallback((next: string) => {
    setQ(next);
    setImmediateSeq((n) => n + 1);
  }, []);
  const inputRef = useRef<HTMLInputElement>(null);

  // Keep the query in the URL so "back" from an artist/album restores the results.
  useEffect(() => {
    if (background || query !== dq) return;
    const target = withQuery('/search', { q: dq, tab: tab === 'catalog' ? undefined : tab });
    if (window.location.hash !== '#' + target) navigate(target, { replace: true });
  }, [background, query, dq, tab]);

  // External navigation to /search?q=… (links, tab bar) replaces the query immediately.
  const [prevInitialQuery, setPrevInitialQuery] = useState(initialQuery);
  if (prevInitialQuery !== initialQuery) {
    setPrevInitialQuery(initialQuery);
    if (q.trim() !== initialQuery) {
      setQ(initialQuery);
      setImmediateSeq((n) => n + 1);
    }
  }
  const [prevInitialTab, setPrevInitialTab] = useState(initialTab);
  if (prevInitialTab !== initialTab) {
    setPrevInitialTab(initialTab);
    setTab(initialTab);
  }

  useEffect(() => {
    const focus = () => {
      inputRef.current?.focus();
      inputRef.current?.select();
    };
    window.addEventListener(FOCUS_SEARCH, focus);
    return () => window.removeEventListener(FOCUS_SEARCH, focus);
  }, []);

  // a computer has its keyboard at hand: the cursor is in the field at once. A phone's keyboard would cover half of
  // the page the moment it opens, so there it comes up when asked for — a tap on the field, or on «Поиск» again
  useEffect(() => {
    if (!initialQuery && window.matchMedia('(hover: hover) and (pointer: fine)').matches) inputRef.current?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div>
      <PageBar className="pt-safe sticky top-(--page-top) z-20 bg-bg px-4 pb-1 lg:px-6">
        <h1 className="sr-only">Поиск</h1>
        <div className="relative pt-3 max-[359px]:-mx-1.5">
          <div className="flex min-h-12 items-center gap-1 rounded-2xl bg-surface pl-3 pr-0.5 ring-1 ring-inset ring-transparent focus-within:ring-fg/20">
            <Icon name="search" size={20} className="pointer-events-none shrink-0 text-dim" />
            <input
              ref={inputRef}
              type="search"
              maxLength={512}
              enterKeyHint="search"
              className="h-12 w-0 min-w-0 flex-1 appearance-none bg-transparent pl-1.5 text-base outline-none [&::-webkit-search-cancel-button]:appearance-none"
              placeholder="Трек, артист или альбом"
              aria-label="Поиск"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => {
                if (!isCommittedEnter(e)) return;
                (e.target as HTMLInputElement).blur();
                const link = spotifyURL(q);
                if (link) { navigate(`/open?url=${enc(link)}`); return; }
                // Enter is asking for it: flush debounce immediately and remember the query.
                setImmediateSeq((n) => n + 1);
                if (q.trim().length >= 2) remember({ kind: 'query', title: q.trim() });
              }}
            />

            <div className="flex shrink-0 items-center">
              {q && (
                <IconButton
                  icon="x"
                  label="Очистить"
                  className="!w-11 text-muted"
                  onClick={() => {
                    setQ('');
                    inputRef.current?.focus();
                  }}
                />
              )}
            </div>
          </div>
        </div>
        {q.trim() && !publicLink && (
          <div className="relative mt-1 flex min-h-11 flex-wrap items-center justify-between gap-x-2 hm-filter-bar">
            <Segmented<'catalog' | 'files'>
              label="Где искать"
              value={inFiles ? 'files' : 'catalog'}
              onChange={(next) => setTab(next)}
              options={[
                { value: 'catalog', label: 'Музыка' },
                { value: 'files', label: 'Файлы' },
              ]}
            />
            {search.sources.length > 0 ? (
              <SourceStatuses sources={search.sources} label="Статусы источников поиска" />
            ) : search.loading ? (
              <div className="flex h-11 shrink-0 items-center gap-1.5 px-1 text-xs text-muted" role="status" aria-label="Поиск в источниках">
                <span className="hm-spin h-3 w-3 rounded-full border-[1.5px] border-info border-r-transparent motion-reduce:animate-none" />
                <span className="hidden sm:inline">Источники…</span>
              </div>
            ) : null}
          </div>
        )}
      </PageBar>

      {publicLink ? (
        <div className="p-4"><Button icon="link" disabled={!online} onClick={() => navigate(`/open?url=${enc(publicLink)}`)}>Открыть ссылку Spotify</Button></div>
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
    </div>
  );
}

type SearchRun = Pick<ReturnType<typeof useLiveSearch>, 'data' | 'loading' | 'error' | 'reload'>;

/** «Недавнее» gets a line: a result was opened, or a query asked for. It is a convenience — a line that could not
 * be written is not worth a word to the listener. */
function remember(item: SearchRecentIn) {
  void api.rememberSearch(item).catch((e) => console.debug('remember search failed', e));
}

const RECENT_KIND: Record<SearchRecent['kind'], string> = { query: 'Запрос', track: 'Трек', album: 'Альбом', artist: 'Исполнитель' };

/** «Недавнее»: what was opened from the results (with its picture; a tap opens it again) and the queries asked for
 * (a tap searches again). × takes a line out. */
function RecentSearches({ onPick }: { onPick: (q: string) => void }) {
  const res = useHubQuery({ queryKey: qk.search.history(), queryFn: (s) => api.searchHistory(s), keep: 'search-history' });
  const { reload } = res;
  const [expanded, setExpanded] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [clearError, setClearError] = useState<string>();
  useHubEvent('search_history', () => reload(true));
  useHubEvent('reconnect', () => reload(true));
  useEffect(() => {
    const wake = () => { if (document.visibilityState === 'visible') reload(true); };
    document.addEventListener('visibilitychange', wake);
    window.addEventListener('hm:resume', wake);
    const offBack = onHubBack(wake);
    return () => {
      document.removeEventListener('visibilitychange', wake);
      window.removeEventListener('hm:resume', wake);
      offBack();
    };
  }, [reload]);

  const clear = async () => {
    setClearing(true);
    setClearError(undefined);
    const previous = res.data;
    res.setData({ items: [] });
    try {
      await api.clearSearchHistory();
    } catch (e) {
      if (previous) res.setData(previous);
      setClearError(`Не удалось очистить историю. ${errorMessage(e)}`);
    } finally {
      setClearing(false);
    }
  };

  const forget = (key: string) => {
    res.setData((prev) => (prev ? { items: prev.items.filter((x) => x.key !== key) } : prev));
    api.forgetSearch(key).catch((e) => {
      setClearError(`Не удалось убрать из недавнего. ${errorMessage(e)}`);
      res.reload(true);
    });
  };

  const recent = res.data?.items ?? [];
  if (!res.data && res.loading) return <SkeletonRows n={3} />;
  if (res.error && !recent.length) return <ErrorState text={res.error} onRetry={() => res.reload()} />;
  if (!recent.length) {
    return <Empty icon="search" title="Что будем слушать?" text="Введите название, имя исполнителя или вставьте ссылку Spotify." />;
  }
  return (
    <div>
      <SectionTitle
        right={
          <Button
            small
            variant="ghost"
            disabled={clearing}
            onClick={() => void clear()}
          >
            Очистить
          </Button>
        }
      >
        Недавнее
      </SectionTitle>
      {(clearError || res.error) && <div className="px-4 pb-3"><Notice>{clearError || res.error}</Notice></div>}
      <ul id="recent-searches-list">
        {(expanded ? recent : recent.slice(0, 8)).map((r) => (
          <RecentSearchItem key={r.key} item={r} onPick={onPick} onForget={() => forget(r.key)} />
        ))}
      </ul>
      {recent.length > 8 && (
        <div className="px-4 py-2">
          <Button variant="ghost" aria-expanded={expanded} aria-controls="recent-searches-list" onClick={() => setExpanded((v) => !v)}>
            {expanded ? 'Свернуть' : 'Показать ещё'}
          </Button>
        </div>
      )}
    </div>
  );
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
  const empty = !!data && !data.library.length && !data.artists.length && !data.albums.length && !data.tracks.length && !playlists.length;
  if (search.loading && (!data || empty)) return <LocalMatches query={q} />;
  if (search.error && !data) return <ErrorState text={search.error} onRetry={search.reload} />;
  if (!data) return null;
  return (
    <div className="pb-4">
      {search.error && <ErrorState text={search.error} onRetry={search.reload} />}
      {data.errors.length > 0 && (
        <div className="px-4 pt-2">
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
                {data.albums.map((a) => (
                  <Opened key={a.ref} item={{ kind: 'album', ref: a.ref, title: a.title, subtitle: a.artist, cover_url: a.cover_small_url ?? a.cover_url, link: albumPath(a) }}>
                    <ReleaseCard album={a} showArtist showSources />
                  </Opened>
                ))}
              </MusicShelf>
            </section>
          )}

        </div>
      </div>

      {more.tracks.length > 0 && (
        <section aria-label="Треки">
          <SectionTitle>Треки</SectionTitle>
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
            <div className="flex items-center justify-center gap-3 px-4 py-3 text-sm text-muted">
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
          <SectionTitle>Плейлисты</SectionTitle>
          <ul className="space-y-1 px-4">
            {playlists.slice(0, 6).map((p) => (
              <li key={p.id}>
                <SearchPlaylistRow playlist={p} query={q} />
              </li>
            ))}
          </ul>
        </section>
      )}

      {!empty && !search.loading && (
        <div className="mt-4 flex flex-col items-center gap-2 border-t border-line/60 px-4 pt-5 text-center">
          <p className="text-xs text-muted">Не нашлась нужная версия, ремикс или бутлег?</p>
          <Button small variant="ghost" icon="search" onClick={onSearchFiles}>
            Искать в файлах
          </Button>
        </div>
      )}
    </div>
  );
});

/** A recent search item with instant play-over-cover and save/like controls for albums and tracks. */
function RecentSearchItem({ item: r, onPick, onForget }: { item: SearchRecent; onPick: (q: string) => void; onForget: () => void }) {
  const [playBusy, setPlayBusy] = useState(false);
  const albumRef = r.kind === 'album' ? (r.ref || (r.link ? matchPath('/album/:ref', r.link)?.ref : null) || null) : null;
  const trackRef = r.kind === 'track' ? r.ref : null;
  const canPlay = !!(albumRef || trackRef);

  const handlePlay = async () => {
    if (playBusy) return;
    if (trackRef) {
      listen({ ref: trackRef, title: r.title, artist: r.subtitle ?? '', cover_url: r.cover_url ?? undefined });
      return;
    }
    if (albumRef) {
      setPlayBusy(true);
      try {
        await playCatalogAlbum(albumRef, r.link ?? undefined);
      } finally {
        setPlayBusy(false);
      }
    }
  };

  return (
    <li className="group relative flex items-center rounded-lg pr-3 transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11]">
      <button type="button" className="flex min-h-16 min-w-0 flex-1 items-center gap-3 py-2 pl-4 text-left" onClick={() => (r.link ? navigate(r.link) : onPick(r.title))}>
        {r.kind === 'query' ? (
          <span className="flex h-12 w-12 shrink-0 items-center justify-center text-dim">
            <Icon name="search" size={18} />
          </span>
        ) : (
          <Cover src={r.cover_url} size={48} round={r.kind === 'artist'} icon={r.kind === 'artist' ? 'user' : r.kind === 'album' ? 'disc' : 'note'} alt="" />
        )}
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[15px]"><TrackTitle title={r.title} track={r.kind === 'track' ? r : undefined} /></span>
          <span className="block truncate text-[13px] text-muted">{[RECENT_KIND[r.kind], r.subtitle].filter(Boolean).join(' · ')}</span>
        </span>
      </button>
      {canPlay && (
        <button
          type="button"
          aria-label={`Слушать: ${r.title}`}
          title={`Слушать: ${r.title}`}
          disabled={playBusy}
          onClick={(e) => { e.stopPropagation(); void handlePlay(); }}
          className={cx(
            'group/play absolute left-4 top-1/2 flex h-12 w-12 -translate-y-1/2 items-center justify-center rounded-md bg-black/60 text-white transition-[opacity,background-color] duration-150 hover:bg-black/75 focus-visible:opacity-100',
            playBusy ? 'opacity-100' : 'opacity-0 group-hover:opacity-100',
          )}
        >
          {playBusy ? <Spinner size={18} /> : <Icon name="play" size={20} filled className="transition-transform duration-150 group-active/play:scale-90" />}
        </button>
      )}
      {albumRef && (
        <LikeButton
          targetType="album"
          refId={albumRef}
          title={r.title}
          size={19}
          data={{ title: r.title, artist: r.subtitle ?? '', cover_url: r.cover_url }}
          className="!h-10 !w-10"
        />
      )}
      {trackRef && (
        <SaveButton
          refId={trackRef}
          title={r.title}
          size={19}
          data={{ ref: trackRef, title: r.title, artist: r.subtitle ?? '', cover_url: r.cover_url }}
          className="!h-10 !w-10"
        />
      )}
      <IconButton icon="x" size={16} label={`Убрать из недавнего: ${r.title}`} onClick={onForget} className="!h-10 !w-10 text-dim hover:text-fg" />
    </li>
  );
}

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
      <div className="hm-filter-bar mb-2 px-4 lg:px-6">
        <Segmented label="Тип файлов" value={reuploads ? 'reuploads' : 'all'}
          onChange={(v) => onToggleReuploads(v === 'reuploads')}
          options={[{ value: 'all', label: 'Все файлы' }, { value: 'reuploads', label: 'Перезаливы без цензуры' }]} />
      </div>
      {search.loading && !data?.candidates.length && <SkeletonRows n={reuploads ? 4 : 6} />}
      {search.error && <ErrorState text={search.error} onRetry={search.reload} />}
      {!!data?.errors.length && (
        <div className="px-4 pt-2">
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
        <SectionTitle>{offline ? 'На устройстве и в библиотеке' : 'Из любимого'}</SectionTitle>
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
  return <div className="px-4 py-2 text-sm text-muted" role="status">Ищем «{query}»…</div>;
});
