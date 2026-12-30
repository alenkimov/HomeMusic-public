import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../api/client';
import type { AlbumOut, SourceStatus, TrackOut } from '../api/types';
import { TrackRow, TrackTableHeader } from '../components/catalog';
import { TrackTable } from '../components/TrackTable';
import { AlbumSourceMarks } from '../components/CatalogSourceMarks';
import { serviceName } from '../components/ServiceBadge';
import { partitionNamesakeClutter } from '../lib/namesakeClutter';
import { SourceStatuses } from '../components/SourceStatuses';
import { ListBar } from '../components/ListBar';
import { SearchDockContext, useSearchField } from '../components/ListSearch';
import { Button, Checkbox, Empty, ErrorState, PageHeader, Segmented, SkeletonRows, Spinner, cx } from '../components/ui';
import { AlbumGridSkeleton } from '../components/Skeletons';
import { findCachedArtist } from '../lib/cachedPreview';
import { useHubEvent } from '../lib/events';
import { fmtWhen, plural, tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { attempt, toast } from '../lib/ui';
import { AlbumRow, catalogLook } from '../components/Album';
import { AlbumMenu } from '../components/EntityMenus';
import { Link, artistPath, enc, navigate, useCanonicalPath, useRoute } from '../lib/router';
import { artistListId, filteredListId } from '../lib/playbackModes';
import { VirtualRows } from '../components/VirtualRows';

/** «Дискография» (`/artist/<ref>/discography`): everything an artist released, shown one of two ways. «Релизы» —
 * the releases alone, newest first, by kind; a tap opens the release. «Треки» (`?view=tracks`, what «Все треки» of
 * the artist's page opens) — every song once, as one list: the most listened first, or the newest. The search of the
 * bar looks through both at once — the releases by name, every track — whichever is shown (`?search=1`: the field
 * is open as the page opens). The Hub gives it whole (`/api/catalog/artist/<ref>/discography`): the first opening of
 * a long one takes a few seconds. */

type Kind = 'all' | 'album' | 'single' | 'compile';
const KINDS: Array<{ value: Kind; label: string }> = [
  { value: 'all', label: 'Всё' },
  { value: 'album', label: 'Альбомы' },
  { value: 'single', label: 'Синглы и EP' },
  { value: 'compile', label: 'Сборники' },
];
const STEP = 8; // releases drawn at once; more as the end comes into view
const SOURCE_LABELS = { searching: 'Загружает', ready: 'Ответил', empty: 'Нет данных', error: 'Ошибка запроса' };

const kindOf = (a: AlbumOut): Kind => (a.record_type === 'ep' ? 'single' : a.record_type === 'single' || a.record_type === 'compile' ? a.record_type : 'album');
const yearOf = (a: AlbumOut) => a.year ?? (a.release_date ? Number(a.release_date.slice(0, 4)) : null);

type View = 'releases' | 'tracks';
type Order = 'popular' | 'new';
const VIEWS: Array<{ value: View; label: string }> = [
  { value: 'releases', label: 'Релизы' },
  { value: 'tracks', label: 'Треки' },
];
const ORDERS: Array<{ value: Order; label: string }> = [
  { value: 'popular', label: 'Популярные' },
  { value: 'new', label: 'Новые' },
];
const TRACKS_STEP = 60; // tracks drawn at once; more as the end comes into view
const KIND_RANK: Record<Kind, number> = { all: 0, album: 0, single: 1, compile: 2 };
const dayOf = (a: AlbumOut) => a.release_date ?? (yearOf(a) ? `${yearOf(a)}-01-01` : '');
/** One song under whatever release carries it: its name and who leads it, without the letters' case or the marks. */
const songKey = (t: TrackOut) => `${t.title}|${t.artists?.[0] ?? t.artist}`.toLocaleLowerCase('ru').replace(/[^\p{L}\p{N}|]+/gu, '');

interface Row {
  t: TrackOut;
  a: AlbumOut;
}

export function DiscographyPage({ refId }: { refId: string }) {
  const [statuses, setStatuses] = useState<SourceStatus[]>([]);
  const res = useHubQuery({
    queryKey: qk.catalog.discography(refId),
    queryFn: async (signal) => {
      try {
        return await api.discography(refId, signal, (sources) => {
          if (!signal.aborted) setStatuses(sources);
        });
      } catch (error) {
        if (!signal.aborted) setStatuses((sources) => sources.map((s) =>
          s.state === 'searching' ? { ...s, state: 'error' } : s,
        ));
        throw error;
      }
    },
    keep: `discography:${refId}`,
  });
  const route = useRoute();
  // which of the two the page shows is in its address: «Дискография» opens the releases, «Все треки» the tracks
  const view: View = route.query.get('view') === 'tracks' ? 'tracks' : 'releases';
  const asked = route.query.get('search') === '1';
  const [kind, setKind] = useState<Kind>('all');
  const [order, setOrder] = useState<Order>('popular');
  const [shown, setShown] = useState(STEP);
  const sf = useSearchField('Трек или релиз', undefined, asked);
  // «это другой исполнитель»: the releases being picked as a namesake's (null: not picking)
  const [picked, setPicked] = useState<ReadonlySet<string> | null>(null);
  const [showSuspect, setShowSuspect] = useState(false);
  const [busy, setBusy] = useState(false);
  const d = res.data;
  useHubEvent('artist', ({ id }) => { if (d?.artist.hub_artist_id === id) res.reload(true); });
  const deezerRef = d?.profiles?.find((ref) => ref.startsWith('dz:'));
  const pick = (ref: string) =>
    setPicked((cur) => {
      const next = new Set(cur ?? []);
      if (!next.delete(ref)) next.add(ref);
      return next;
    });
  const exclude = async () => {
    if (!picked?.size || !deezerRef) return;
    setBusy(true);
    const r = await attempt(() => api.namesakesExclude(deezerRef, [...picked]));
    setBusy(false);
    if (!r) return;
    setPicked(null);
    toast(`Убрано у исполнителя: ${r.excluded}`, 'success', { label: 'Скрытое', to: '/hidden' });
    res.reload(true);
  };
  const needle = sf.q.trim().toLocaleLowerCase('ru');
  const visibleSources = new Map(statuses.map((source) => [source.service, source]));
  if (d?.spotify_pending && !res.error) visibleSources.set('spotify', { service: 'spotify', state: 'searching' });
  const sourceMarks = visibleSources.size > 0
    ? <SourceStatuses sources={[...visibleSources.values()]} label="Статусы источников дискографии" labels={SOURCE_LABELS} />
    : d?.refreshing
      ? <span aria-label="Обновляем дискографию" role="status"><Spinner size={16} /></span>
      : d?.observed_at && <span className="whitespace-nowrap text-xs text-muted">Сохранено {fmtWhen(d.observed_at)}</span>;
  const { reload, loading: resLoading, error: resError } = res;
  useEffect(() => {
    if ((!d?.spotify_pending && !d?.refreshing) || resLoading || resError) return;
    const timer = window.setTimeout(() => reload(true), 8000);
    return () => window.clearTimeout(timer);
  }, [d, resLoading, resError, reload]);
  const back = d ? artistPath(d.artist) : `/artist/${enc(refId)}`;
  const at = (v: View) => `${back}/discography${v === 'tracks' ? '?view=tracks' : ''}`;
  useCanonicalPath(`/artist/${enc(refId)}/discography`, d?.artist.hub_artist_id ? `${back}/discography` : undefined);
  // asked for from the artist's page by its search: the field is open at once
  useEffect(() => {
    if (asked && !sf.open) sf.show();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asked]);

  const { main: mainAlbums, suspect: suspectAlbums, noisyServices } = useMemo(
    () => partitionNamesakeClutter(d?.albums ?? [], d?.artist.name ?? ''),
    [d],
  );
  const albums = useMemo(() => {
    const pool = picked || showSuspect ? (d?.albums ?? []) : mainAlbums;
    return pool.filter((a) => kind === 'all' || kindOf(a) === kind);
  }, [picked, showSuspect, d, mainAlbums, kind]);
  // every song of the artist once: a single that went into an album later is the album's track
  const songs = useMemo(() => {
    const first = new Map<string, Row>();
    const byWeight = (d?.albums ?? []).toSorted((x, y) => KIND_RANK[kindOf(x)] - KIND_RANK[kindOf(y)] || dayOf(x).localeCompare(dayOf(y)));
    for (const a of byWeight) for (const t of a.tracks ?? []) if (!first.has(songKey(t))) first.set(songKey(t), { t, a });
    return [...first.values()];
  }, [d]);
  const ranked = useMemo(() => songs.some((x) => x.t.rank), [songs]); // a catalog that counts no listens has no «Популярные»
  const sort: Order = ranked ? order : 'new';
  const tracks = useMemo(() => {
    const list = [...songs];
    if (sort === 'popular') list.sort((x, y) => (y.t.rank ?? -1) - (x.t.rank ?? -1));
    else list.sort((x, y) => dayOf(y.a).localeCompare(dayOf(x.a)) || (x.a.ref === y.a.ref ? (x.t.track_no ?? 0) - (y.t.track_no ?? 0) : 0));
    return list;
  }, [songs, sort]);
  // the search looks through everything the artist has, whichever of the two is shown: their releases by name, and
  // every track
  const foundReleases = useMemo(() => (needle ? (d?.albums ?? []).filter((a) =>
    [a.title, ...(a.alternate_titles ?? [])].some((title) => title.toLocaleLowerCase('ru').includes(needle))) : null), [d, needle]);
  const foundTracks = useMemo(
    () => (needle ? tracks.filter(({ t }) => [t.title, ...(t.alternate_titles ?? [])].some((title) =>
      `${title} ${t.artists?.join(' ') ?? t.artist}`.toLocaleLowerCase('ru').includes(needle))) : null),
    [tracks, needle],
  );
  const shownKey = `${kind}|${refId}|${view}|${sort}`;
  const [prevShownKey, setPrevShownKey] = useState(shownKey);
  if (prevShownKey !== shownKey) {
    setPrevShownKey(shownKey);
    setShown(STEP);
  }

  const hasNeedle = !!needle;
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = end.current;
    if (!el) return;
    const io = new IntersectionObserver((xs) => xs.some((x) => x.isIntersecting) && setShown((n) => n + STEP), { rootMargin: '800px' });
    io.observe(el);
    return () => io.disconnect();
  }, [albums.length, tracks.length, view, hasNeedle]);

  const cachedArtist = useMemo(() => findCachedArtist(refId, 'catalog'), [refId]);
  if (!d) return (
    <>
      <PageHeader title={cachedArtist?.name ?? 'Дискография'} back={back} right={sourceMarks} />
      {res.loading
        ? (view === 'tracks' ? <SkeletonRows n={8} /> : <AlbumGridSkeleton />)
        : <ErrorState text={res.error ?? 'Не удалось получить дискографию'} onRetry={() => res.reload()} />}
      {sf.alone && <SearchDockContext.Provider value={true}>{sf.field(null)}</SearchDockContext.Provider>}
    </>
  );

  const named = (x: Row): TrackOut => ({ ...x.t, album_title: `${x.a.title}${yearOf(x.a) ? ` · ${yearOf(x.a)}` : ''}` });
  const release = (a: AlbumOut) => (
    <li key={a.ref} className={cx('lg:px-2', picked?.has(a.ref) && 'opacity-50')}>
      <AlbumRow
        album={catalogLook(a)}
        showArtist={false}
        lead={picked && <Checkbox checked={picked.has(a.ref)} onChange={() => pick(a.ref)} label={`«${a.title}» — другого исполнителя`} />}
        actions={<AlbumSourceMarks album={a} />}
        below={a.catalog_unlisted && <span className="text-xs text-muted">Сохранённый релиз · источник больше его не показывает</span>}
        menu={(at, onClose) => <AlbumMenu album={a} at={at} onClose={onClose} />}
      />
    </li>
  );
  const baseList = artistListId(d.artist.ref, d.artist.hub_artist_id);
  const list = (rows: Row[], queue: TrackOut[], listId?: string | null) => {
    const displayed = rows.map(named);
    return (
      <TrackTable tracks={displayed} numbered album>
        {displayed.length > 0 && <TrackTableHeader numbered album />}
        <VirtualRows items={displayed} rowKey={(track, i) => `${rows[i].a.ref}:${track.ref}`}
          render={(track, i) => <TrackRow track={track} showAlbum queue={queue} listId={listId} index={i + 1} />} />
      </TrackTable>
    );
  };

  const toolbar = (
    <>
      {d.spotify_partial && !d.spotify_pending && <p className="px-4 pb-2 text-sm text-muted lg:px-6">
        Часть релизов Spotify пока недоступна.
      </p>}
      {picked ? (
        <div className="sticky top-[calc(var(--page-top)+var(--hm-page-bar-height))] z-10 flex flex-wrap items-center gap-2 bg-bg/95 px-4 py-2 backdrop-blur lg:px-6">
          <span className="mr-auto text-sm font-semibold">{picked.size ? `Выбрано: ${picked.size}` : 'Отметьте релизы другого исполнителя'}</span>
          <Button small variant="danger" busy={busy} disabled={!picked.size} onClick={() => void exclude()}>
            Это другой {d.artist.name}
          </Button>
          <Button small variant="ghost" onClick={() => setPicked(null)}>
            Отмена
          </Button>
        </div>
      ) : (
        !needle && (
          <div className="space-y-2 px-4 pb-2 lg:px-6">
            <Segmented<View> label="Что показать" value={view} onChange={(v) => navigate(at(v), { replace: true })} options={VIEWS} />
            <div className="flex flex-wrap items-center gap-3">
              {view === 'releases' ? (
                <>
                  <Segmented<Kind> label="Какие релизы" value={kind} onChange={setKind} options={KINDS.filter((k) => k.value === 'all' || (d.albums ?? []).some((a) => kindOf(a) === k.value))} />
                  {deezerRef && (
                    <button type="button" onClick={() => setPicked(new Set())} title="Каталог держит тёзок под одним исполнителем: отметьте релизы, которые не его" className="text-sm text-muted hover:text-fg hover:underline">
                      Здесь есть чужие?
                    </button>
                  )}
                  <span className="ml-auto text-xs tabular-nums text-dim">
                    {albums.length} {plural(albums.length, ['релиз', 'релиза', 'релизов'])}
                  </span>
                </>
              ) : (
                <>
                  {ranked && <Segmented<Order> label="В каком порядке" value={sort} onChange={setOrder} options={ORDERS} />}
                  <span className="ml-auto text-xs tabular-nums text-dim">{tracksWord(tracks.length)}</span>
                </>
              )}
            </div>
          </div>
        )
      )}
    </>
  );

  return (
    <div>
      <ListBar plain title={d.artist.name} back={back} end={sourceMarks} toolbar={toolbar} search={{
        found: null, open: sf.open, alone: sf.alone, show: sf.show, close: sf.close,
        field: sf.field(needle ? (foundReleases?.length ?? 0) + (foundTracks?.length ?? 0) : undefined),
      }} />
      {needle ? (
        foundReleases?.length || foundTracks?.length ? (
          <div className="pb-4">
            {!!foundReleases?.length && <ul className="pb-2">{foundReleases.slice(0, 50).map(release)}</ul>}
            {list((foundTracks ?? []).slice(0, 300), (foundTracks ?? []).map((x) => x.t), filteredListId(baseList))}
          </div>
        ) : (
          <Empty icon="search" title="Ничего не нашлось" text="Ни релиза, ни трека с таким названием у этого исполнителя нет." />
        )
      ) : view === 'tracks' ? (
        !tracks.length ? (
          <Empty icon="note" title="Треков нет" text="Каталог не отдал треки этого исполнителя." />
        ) : (
          <div className="pb-4">
            {list(tracks.slice(0, (shown / STEP) * TRACKS_STEP), tracks.map((x) => x.t), baseList)}
            <div ref={end} className="h-8" />
          </div>
        )
      ) : !albums.length ? (
        <Empty icon="disc" title="Релизов нет" text="Каталог не знает релизов этого исполнителя." />
      ) : (
        <div className="pb-4">
          <ul>{albums.slice(0, shown * 4).map(release)}</ul>
          <div ref={end} className="h-8" />
          {!picked && suspectAlbums.length > 0 && shown * 4 >= albums.length && (
            <div className="px-4 pb-3 lg:px-6">
              <button
                type="button"
                onClick={() => setShowSuspect((v) => !v)}
                aria-expanded={showSuspect}
                className="text-sm text-muted hover:text-fg hover:underline"
              >
                {showSuspect
                  ? `Скрыть возможные релизы тёзок (${suspectAlbums.length})`
                  : `Скрыто ${suspectAlbums.length} ${plural(suspectAlbums.length, ['релиз', 'релиза', 'релизов'])} только из ${noisyServices.map(serviceName).join(', ')} (возможно, тёзки) · показать`}
              </button>
            </div>
          )}
          {!!d.excluded && shown * 4 >= albums.length && (
            <p className="px-4 pb-2 text-sm text-dim lg:px-6">
              Скрыто как чужие: {d.excluded} ·{' '}
              <Link to="/hidden" className="text-muted hover:text-fg hover:underline">
                показать
              </Link>
            </p>
          )}
        </div>
      )}
    </div>
  );
}
