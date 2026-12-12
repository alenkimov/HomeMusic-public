import { queryClient } from '../lib/queryClient';
import { VirtualRows } from '../components/VirtualRows';
import { TrackTitle } from '../components/TrackTitle';
import { useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { api, errorMessage, isAbort, peekCache, withQuery } from '../api/client';
import type { NdLikedOut, Candidate, SearchArtistOut, SearchOut, SearchRecent, SearchRecentIn, SearchTrackOut, SearchTracksOut } from '../api/types';
import { ArtistBubble, ReleaseCard, TrackRow, TrackTableHeader, listenTrack } from '../components/catalog';
import { TrackTable } from '../components/TrackTable';
import { SourceStatuses } from '../components/SourceStatuses';
import { CatalogSourceMarks } from '../components/CatalogSourceMarks';
import { CandidateRow, fileRef } from '../components/candidate';
import { ServiceText } from '../components/ServiceBadge';
import { Icon } from '../components/Icon';
import { Button, Cover, Empty, ErrorState, IconButton, Notice, PageBar, SectionTitle, Segmented, SkeletonRows, Spinner } from '../components/ui';
import { startDownload } from '../lib/actions';
import { useHubEvent } from '../lib/events';
import { useDebounced, useRememberScrollX } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { isCommittedEnter } from '../lib/keys';
import { extendQueue, markQueued, useListen } from '../lib/listen';
import { PlaylistRow } from '../components/Playlist';
import { RouteBackground, albumPath, artistPath, enc, navigate } from '../lib/router';
import { useLiveSearch } from '../lib/search';
import { spotifyURL } from '../lib/spotify';
import { FOCUS_SEARCH } from '../components/TabBar';
import { onHubBack } from '../lib/reach';

type SearchTab = 'catalog' | 'files' | 'reuploads';

export const searchTab = (v: string | null): SearchTab => (v === 'files' || v === 'reuploads' ? v : 'catalog');

export function SearchPage({ initialQuery, initialTab }: { initialQuery: string; initialTab: SearchTab }) {
  const background = useContext(RouteBackground);
  const [q, setQ] = useState(initialQuery);
  const [tab, setTab] = useState<SearchTab>(initialTab);
  const dq = useDebounced(q.trim(), 140);
  const publicLink = spotifyURL(dq);
  const inFiles = tab === 'files' || tab === 'reuploads';
  const scope = tab === 'files' ? 'sources' : tab === 'reuploads' ? 'reuploads' : 'catalog';
  const search = useLiveSearch(dq, scope, !!dq && !publicLink);
  const inputRef = useRef<HTMLInputElement>(null);

  // Keep the query in the URL so "back" from an artist/album restores the results.
  useEffect(() => {
    if (background) return;
    const target = withQuery('/search', { q: dq, tab: tab === 'catalog' ? undefined : tab });
    if (window.location.hash !== '#' + target) navigate(target, { replace: true });
  }, [background, dq, tab]);

  // External navigation to /search?q=… (links, tab bar) replaces the query.
  const [prevInitialQuery, setPrevInitialQuery] = useState(initialQuery);
  if (prevInitialQuery !== initialQuery) {
    setPrevInitialQuery(initialQuery);
    if (q.trim() !== initialQuery) setQ(initialQuery);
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
      <PageBar className="pt-safe sticky top-(--page-top) z-20 bg-bg px-4 pb-3">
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
              placeholder="Трек, исполнитель или просьба"
              aria-label="Поиск"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => {
                if (!isCommittedEnter(e)) return;
                (e.target as HTMLInputElement).blur();
                const link = spotifyURL(q);
                if (link) { navigate(`/open?url=${enc(link)}`); return; }
                // Enter is asking for it: the query is kept. What is merely typed is not («still lovi» on the way to a song)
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
          <div className="relative mt-2 flex min-h-11 flex-wrap items-center justify-between gap-x-2 [&_[role=tab]]:min-h-11 max-[400px]:[&_[role=tab]]:px-2.5">
            <Segmented<'catalog' | 'files'>
              label="Где искать"
              value={inFiles ? 'files' : 'catalog'}
              onChange={(next) => setTab(next)}
              options={[
                { value: 'catalog', label: 'Музыка' },
                { value: 'files', label: 'Файлы' },
              ]}
            />
            {search.sources.length > 0 && <SourceStatuses key={search.key} sources={search.sources} label="Статусы источников поиска" />}
          </div>
        )}
      </PageBar>

      {publicLink ? (
        <div className="p-4"><Button icon="link" onClick={() => navigate(`/open?url=${enc(publicLink)}`)}>Открыть ссылку Spotify</Button></div>
      ) : !q.trim() ? (
        <RecentSearches onPick={setQ} />
      ) : !inFiles && (q.trim() !== dq || (search.loading && !search.data)) ? (
        <LocalMatches query={q.trim()} />
      ) : !inFiles ? (
        <CatalogResults q={dq} search={search} onSearchFiles={() => setTab('files')} />
      ) : (
        <FileResults search={search} reuploads={tab === 'reuploads'} onToggleReuploads={(on) => setTab(on ? 'reuploads' : 'files')} />
      )}
    </div>
  );
}

type SearchRun = ReturnType<typeof useLiveSearch>;

/** «Недавнее» gets a line: a result was opened, or a query asked for. It is a convenience — a line that could not
 * be written is not worth a word to the listener. */
function remember(item: SearchRecentIn) {
  void api.rememberSearch(item).catch((e) => console.debug('remember search failed', e));
}

const RECENT_KIND: Record<SearchRecent['kind'], string> = { query: 'Запрос', track: 'Трек', album: 'Альбом', artist: 'Исполнитель' };

/** «Недавнее»: what was opened from the results (with its picture; a tap opens it again) and the queries asked for
 * (a tap searches again). × takes a line out. */
function RecentSearches({ onPick }: { onPick: (q: string) => void }) {
  const res = useHubQuery({ queryKey: qk.search.history(), queryFn: (s) => api.searchHistory(s) });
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
    window.addEventListener('focus', wake);
    const offBack = onHubBack(wake);
    return () => {
      document.removeEventListener('visibilitychange', wake);
      window.removeEventListener('hm:resume', wake);
      window.removeEventListener('focus', wake);
      offBack();
    };
  }, [reload]);

  const clear = async () => {
    setClearing(true);
    setClearError(undefined);
    try {
      await api.clearSearchHistory();
      res.reload(true);
    } catch (e) {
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
    return <Empty icon="search" title="Что будем слушать?" text={<ServiceText text="Ищите по каталогу Deezer и hitmoz, по своей библиотеке или по файлам в источниках." />} />;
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
          <li key={r.key} className="flex items-center pr-4 hover:bg-fg/5">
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
            <IconButton icon="x" size={16} label={`Убрать из недавнего: ${r.title}`} onClick={() => forget(r.key)} className="w-10 text-dim hover:text-fg" />
          </li>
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
  for (let p: SearchTracksOut | undefined; next !== null && (p = peekCache(withQuery('/api/search/tracks', { q, offset: next }))); ) {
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
function FoundArtists({ artists, row }: { artists: SearchArtistOut[]; row: (el: HTMLElement | null) => void }) {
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
      <SectionTitle>Исполнители</SectionTitle>
      <div ref={row} className="no-scrollbar flex gap-3 overflow-x-auto px-4 pb-1">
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
      </div>
    </section>
  );
}

function CatalogResults({ q, search, onSearchFiles }: { q: string; search: SearchRun; onSearchFiles: () => void }) {
  const data = search.data && 'library' in search.data ? search.data : undefined;
  const more = useMoreTracks(q, data);
  const artistsRow = useRememberScrollX(`search:${q}:artists`);
  const albumsRow = useRememberScrollX(`search:${q}:albums`);
  const playlists = data?.playlists ?? [];
  const empty = !!data && !data.library.length && !data.artists.length && !data.albums.length && !data.tracks.length && !playlists.length;
  if (search.loading && (!data || empty)) return <SkeletonRows n={8} />;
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
          text="Попробуйте другое написание или поищите сырые файлы напрямую."
        >
          <Button variant="primary" icon="search" onClick={onSearchFiles}>Искать в файлах</Button>
        </Empty>
      )}

      {data.artists.length > 0 && <FoundArtists key={q} artists={data.artists} row={artistsRow} />}

      {data.albums.length > 0 && (
        <section aria-label="Альбомы">
          <SectionTitle>Альбомы</SectionTitle>
          <div ref={albumsRow} className="no-scrollbar flex gap-4 overflow-x-auto px-4 pb-1">
            {data.albums.map((a) => (
              <Opened key={a.ref} className="w-36 shrink-0" item={{ kind: 'album', ref: a.ref, title: a.title, subtitle: a.artist, cover_url: a.cover_small_url ?? a.cover_url, link: albumPath(a) }}>
                <ReleaseCard album={a} showArtist showSources />
              </Opened>
            ))}
          </div>
        </section>
      )}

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
                <PlaylistRow
                  playlist={{ title: p.title, to: `/spotify/playlist/${enc(p.id)}?q=${enc(q)}`, cover: p.cover_url, kind: 'Плейлист Spotify', owners: p.owner ? [p.owner] : ['Spotify'], count: p.total_tracks }}
                  className="rounded-lg !px-2 hover:bg-hover"
                />
              </li>
            ))}
          </ul>
        </section>
      )}

      {!empty && !search.loading && (
        <div className="mt-4 flex flex-col items-center gap-2 border-t border-line/60 px-4 pt-5 text-center">
          <p className="text-xs text-muted">Не нашлась нужная версия, ремикс или бутлег?</p>
          <Button small variant="ghost" icon="search" onClick={onSearchFiles}>
            Искать сырые файлы (YouTube, SoundCloud, Hitmoz)
          </Button>
        </div>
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

function FileResults({ search, reuploads, onToggleReuploads }: { search: SearchRun; reuploads: boolean; onToggleReuploads: (on: boolean) => void }) {
  const [queued, setQueued] = useState<Record<string, 'busy' | 'done'>>({});
  const data = search.data && 'candidates' in search.data ? search.data : undefined;

  const download = async (c: Candidate) => {
    const key = `${c.provider}:${c.provider_id}`;
    setQueued((m) => ({ ...m, [key]: 'busy' }));
    const r = await startDownload({ items: [{ artist: c.artist, title: c.title, explicit: c.explicit ?? null, duration_s: c.duration_s ?? null, candidate: c }] });
    if (r) markQueued(fileRef(c)); // the player shows it too
    setQueued((m) => {
      const next = { ...m };
      if (r) next[key] = 'done';
      else delete next[key];
      return next;
    });
  };

  return (
    <div className="pb-4">
      <div className="flex flex-wrap items-center gap-2 px-4 pt-2 pb-1">
        <button
          type="button"
          onClick={() => onToggleReuploads(false)}
          aria-pressed={!reuploads}
          className={`rounded-full px-3 py-1 text-xs font-medium transition ${!reuploads ? 'bg-fg text-bg' : 'bg-surface text-muted hover:text-fg'}`}
        >
          Все источники
        </button>
        <button
          type="button"
          onClick={() => onToggleReuploads(true)}
          aria-pressed={reuploads}
          className={`rounded-full px-3 py-1 text-xs font-medium transition ${reuploads ? 'bg-fg text-bg' : 'bg-surface text-muted hover:text-fg'}`}
        >
          Перезаливы без цензуры
        </button>
      </div>
      <p className="px-4 pt-1 text-xs text-muted">
        <ServiceText text={reuploads
          ? 'Копии с маленьких каналов YouTube и SoundCloud: там выкладывают треки без цензуры. Перед скачиванием их можно послушать.'
          : 'Сырые файлы из hitmoz, hitmos.fm, YouTube и SoundCloud. Выберите конкретный файл, если нужен бутлег, ремикс или ручная замена; ▷ — послушать до скачивания.'} />
      </p>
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
      {!!data?.candidates.length && <ul className="divide-y divide-line/60">
        {data.candidates.map((c) => {
          const key = `${c.provider}:${c.provider_id}`;
          return (
            <li key={key}>
              <CandidateRow c={c} queue={data.candidates} action={<FileAction c={c} st={queued[key]} onDownload={() => download(c)} />} />
            </li>
          );
        })}
      </ul>}
    </div>
  );
}

/** «Скачать этот файл», or «В очереди» once it is queued (here, or from the player while it played). */
function FileAction({ c, st, onDownload }: { c: Candidate; st?: 'busy' | 'done'; onDownload: () => void }) {
  const dl = useListen((s) => s.downloads.get(fileRef(c)));
  if (st === 'done' || dl)
    return (
      <span className="inline-flex items-center gap-1 text-sm text-accent">
        <Icon name="check" size={16} /> {dl === 'done' ? 'В библиотеке' : 'В очереди'}
      </span>
    );
  return (
    <Button small icon="download" busy={st === 'busy'} onClick={onDownload}>
      Скачать этот файл
    </Button>
  );
}

function LocalMatches({ query }: { query: string }) {
  const songs = queryClient.getQueryData<NdLikedOut>(qk.library.liked())?.songs;
  const matches = useMemo(() => {
    const words = query.toLowerCase().split(/\s+/);
    const rows = [];
    for (const t of songs ?? []) {
      const label = (t.title + ' ' + t.artist + ' ' + (t.album_title ?? '')).toLowerCase();
      if (words.every((word) => label.includes(word))) rows.push(t);
      if (rows.length === 8) break;
    }
    return rows;
  }, [query, songs]);
  return matches.length ? <section>
    <SectionTitle>Из любимого</SectionTitle>
    <TrackTable tracks={matches}>{matches.map((t) => <TrackRow key={t.ref} track={t} queue={matches} />)}</TrackTable>
  </section> : <div className="px-4 py-2 text-sm text-muted" role="status">Ищем «{query}»…</div>;
}
