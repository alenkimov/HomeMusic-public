import { memo, useEffect, useId, useMemo, useRef, useState, type MouseEvent } from 'react';
import type { AlbumOut, FollowOut, ReleaseOut } from '../api/types';
import { TrackRow, playAll } from '../components/catalog';
import { albumListId } from '../lib/playbackModes';
import { Icon } from '../components/Icon';
import { Cover, Empty, ErrorState, IconButton, PageHeader, Segmented, SkeletonRows, cx } from '../components/ui';
import { plural, tracksWord, yearOf } from '../lib/format';
import { flushSeen, queueSeen, useReleases } from '../lib/releases';
import { releaseDay } from '../lib/releaseFeed';
import { withAlbumCover } from '../lib/albumTracks';
import { AlbumRow } from '../components/Album';
import { ArtistRow } from '../components/Artist';
import { AlbumMenu } from '../components/EntityMenus';
import { VirtualRows } from '../components/VirtualRows';
import { enc, Link, navigate, useRoute } from '../lib/router';
import { toggleLike, useLiked, useLikesKnown } from '../lib/stars';

type Kind = 'all' | 'album' | 'single';
const KINDS: Array<{ value: Kind; label: string }> = [
  { value: 'all', label: 'Все' },
  { value: 'album', label: 'Альбомы' },
  { value: 'single', label: 'Синглы и EP' },
];
const kindOf = (r: ReleaseOut): Kind => (r.record_type === 'single' || r.record_type === 'ep' ? 'single' : 'album');
const artistsWord = (n: number) => n + ' ' + plural(n, ['исполнитель', 'исполнителя', 'исполнителей']);
const feedPath = '/subscriptions';
const directoryPath = feedPath + '?view=artists';

export function SubscriptionsPage() {
  const { data: feed, error, reload } = useReleases();
  const directory = useRoute().query.get('view') === 'artists';
  const [kind, setKind] = useState<Kind>('all');
  const [only, setOnly] = useState<string | null>(null);
  const who = feed?.following.find((f) => f.ref === only);
  const ref = who?.ref;
  const items = useMemo(() => (feed?.items ?? []).filter((r) =>
    (kind === 'all' || kindOf(r) === kind) && (!ref || r.artist_ref === ref)), [feed?.items, kind, ref]);
  const pick = (id: string) => {
    setOnly(id === ref ? null : id);
    if (directory) navigate(feedPath, { replace: true });
    else window.scrollTo(0, 0);
  };
  const header = <PageHeader title={directory ? 'Подписки' : 'Релизы'} back={directory ? feedPath : '/home'}
    sub={directory && feed ? artistsWord(feed.artists) : undefined}
    right={!directory && !!feed?.artists && <Link to={directoryPath}
      className="flex min-h-11 items-center gap-1 px-2 text-sm text-muted hover:text-fg @min-[52rem]/releases:hidden">
      Подписки <Icon name="chevron" size={16} />
    </Link>} />;

  if (!feed) return <>{header}{error ? <ErrorState text={error} onRetry={() => reload()} /> : <SkeletonRows n={6} />}</>;
  if (!feed.artists) return <>{header}
    <Empty icon="user" title="Пока нет подписок" text="Подпишитесь на исполнителя, чтобы видеть здесь его новые альбомы и синглы." />
    <Link to="/search" className="mx-auto flex min-h-11 w-fit items-center font-medium text-accent">Найти исполнителя</Link>
  </>;
  const artists = <FollowList artists={feed.following} selected={ref} pick={pick} directory={directory} />;
  return (
    <div className="@container/releases">
      {header}
      {directory ? <div className="mx-auto max-w-xl px-4">{artists}</div> :
        <div className="grid items-start gap-x-8 px-2 pb-6 @min-[52rem]/releases:grid-cols-[minmax(0,1fr)_clamp(17rem,27%,24rem)] @min-[52rem]/releases:px-5">
          <section aria-label="Лента релизов" className="min-w-0">
            <div className="hm-filter-bar flex min-w-0 flex-wrap items-center gap-x-4 px-2">
              <Segmented value={kind} options={KINDS} onChange={setKind} label="Тип релиза" />
              {who && <button type="button" onClick={() => pick(who.ref)} aria-label={'Снять фильтр · ' + who.name}
                className="flex min-h-11 min-w-0 max-w-full items-center gap-2 text-sm font-medium text-accent">
                <Cover src={who.picture_url} size={24} round icon="user" />
                <span className="truncate">{who.name}</span><Icon name="x" size={16} className="shrink-0" />
              </button>}
            </div>
            {!who && feed.following.length > 1 &&
              <div className="no-scrollbar flex gap-2 overflow-x-auto overscroll-x-contain px-2 pt-3 @min-[52rem]/releases:hidden" aria-label="Фильтр по исполнителю">
                {feed.following.slice(0, 8).map((f) =>
                  <button key={f.ref} type="button" onClick={() => pick(f.ref)} aria-label={'Релизы · ' + f.name} title={f.name} className="w-16 shrink-0">
                    <span className="relative mx-auto block w-fit">
                      <Cover src={f.picture_url} round size={48} icon="user" alt="" />
                      {!!f.new && <span className="absolute right-0 bottom-0 size-2.5 rounded-full bg-accent ring-2 ring-bg" />}
                    </span>
                    <span className="mt-1.5 block truncate text-xs text-muted">{f.name}</span>
                  </button>)}
                {feed.following.length > 8 && <Link to={directoryPath} className="grid size-12 shrink-0 place-items-center text-sm text-muted">Все</Link>}
              </div>}
            {items.length ? <Feed items={items} /> :
              <Empty icon="disc" title="Нет релизов" text="За последние три месяца по этому фильтру ничего не вышло." />}
          </section>
          <aside className="sticky top-[calc(var(--page-top)+var(--hm-page-bar-height))] hidden max-h-[calc(100dvh-var(--page-top)-var(--hm-page-bar-height)-var(--tabbar-h)-1rem)] min-w-0 flex-col @min-[52rem]/releases:flex">
            {artists}
          </aside>
        </div>}
    </div>
  );
}

function FollowList({ artists, selected, pick, directory }: {
  artists: FollowOut[]; selected?: string; pick: (ref: string) => void; directory: boolean;
}) {
  const [q, setQ] = useState('');
  const needle = q.trim().toLocaleLowerCase('ru');
  const rows = useMemo(() => needle ? artists.filter((f) => f.name.toLocaleLowerCase('ru').includes(needle)) : artists, [artists, needle]);
  const row = (f: FollowOut) => <ArtistLine f={f} on={selected === f.ref} onPick={() => pick(f.ref)} />;
  return <>
    {!directory && <h2 className="flex min-h-11 items-center gap-2 px-1 text-base font-semibold">Подписки
      <span className="text-sm font-normal text-muted">{artists.length}</span></h2>}
    <label className="mb-2 flex min-h-11 items-center gap-2 rounded-lg bg-surface pl-3 text-muted focus-within:ring-1 focus-within:ring-accent">
      <Icon name="search" size={17} />
      <input type="search" aria-label="Поиск по подпискам" placeholder="Поиск по подпискам" value={q}
        onChange={(e) => setQ(e.target.value)} className="min-w-0 flex-1 bg-transparent py-2 text-base text-fg outline-none placeholder:text-muted" />
      {q && <IconButton icon="x" label="Очистить поиск" size={16} onClick={() => setQ('')} />}
    </label>
    <div className={directory ? 'pb-4' : 'min-h-0 overflow-y-auto overscroll-contain'}>
      {!rows.length ? <p className="px-2 py-4 text-sm text-muted">Исполнитель не найден</p>
        : rows.length > 30 ? <VirtualRows items={rows} rowKey={(f) => f.ref} estimate={64} nested={!directory} render={row} />
        : <ul>{rows.map((f) => <li key={f.ref}>{row(f)}</li>)}</ul>}
    </div>
  </>;
}

type Expansion = 'closed' | 'preview' | 'all';
function Feed({ items }: { items: ReleaseOut[] }) {
  // Keep the user's choice even after an off-screen row is unmounted.
  const [expanded] = useState(() => new Map<string, Expansion>());
  useEffect(() => {
    const flush = () => { if (document.hidden) flushSeen(); };
    document.addEventListener('visibilitychange', flush);
    return () => {
      document.removeEventListener('visibilitychange', flush);
      flushSeen();
    };
  }, []);
  const row = (r: ReleaseOut, i: number) => <>
    {items[i - 1]?.release_date !== r.release_date &&
      <h2 className="px-2 pt-5 pb-1 text-base font-semibold tracking-tight">{releaseDay(r.release_date)}</h2>}
    <ReleaseBlock r={r} expanded={expanded} />
  </>;
  return items.length > 20
    ? <VirtualRows items={items} rowKey={(r) => r.album_ref} estimate={184} overscan={0.6} render={row} />
    : <ul>{items.map((r, i) => <li key={r.album_ref}>{row(r, i)}</li>)}</ul>;
}

const ReleaseBlock = memo(function ReleaseBlock({ r, expanded }: { r: ReleaseOut; expanded: Map<string, Expansion> }) {
  const [mode, setMode] = useState<Expansion>(() => expanded.get(r.album_ref) ?? 'preview');
  const change = (next: Expansion) => {
    expanded.set(r.album_ref, next);
    setMode(next);
  };
  const tracks = useMemo(() => withAlbumCover(r.tracks, r.cover_url), [r.tracks, r.cover_url]);
  const marker = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const el = marker.current;
    const ids = r.unseen_ids;
    if (!el || !ids?.length || !('IntersectionObserver' in window)) return;
    let timer: ReturnType<typeof setTimeout>;
    let visible = false;
    const check = () => {
      clearTimeout(timer);
      if (visible && !document.hidden) timer = setTimeout(() => {
        if (window.location.hash.split('?')[0] === '#/subscriptions') queueSeen(ids);
      }, 650);
    };
    const observer = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting && entry.intersectionRatio >= 0.5;
      check();
    }, { rootMargin: '-56px 0px -90px', threshold: 0.5 });
    // Observe just the header, so an expanded album taller than the viewport can still be read.
    observer.observe(el);
    document.addEventListener('visibilitychange', check);
    return () => {
      clearTimeout(timer);
      observer.disconnect();
      document.removeEventListener('visibilitychange', check);
    };
  }, [r.unseen_ids, r.tracks?.length]);
  const mark = r.new && <span ref={marker} className="pointer-events-none absolute top-0 left-0 z-1 flex h-16 items-center">
    <span aria-label="Новое" title="Новый релиз" className="size-1.5 rounded-full bg-accent" />
  </span>;
  if (tracks.length === 1) return <div className="relative">
    {mark}
    <TrackRow track={tracks[0]} queue={tracks} releaseFeed />
  </div>;
  const visible = mode === 'all' ? tracks : tracks.slice(0, 3);
  const rest = tracks.length - visible.length;
  const asAlbum = { ref: r.album_ref, title: r.title, artist: r.artist, artist_ref: r.artist_ref, record_type: r.record_type,
    release_date: r.release_date, cover_url: r.cover_url, nb_tracks: r.nb_tracks } as AlbumOut;
  return (
    <div className="relative">
      {mark}
      <AlbumRow
        album={{ title: r.title, to: '/album/' + enc(r.album_ref), cover: r.cover_url, type: r.record_type, artist: r.artist, year: yearOf(r) }}
        className="[&>div]:px-2 [&>div]:gap-0 [&>div:first-child>button]:!size-11"
        menu={(at, onClose) => <AlbumMenu album={asAlbum} at={at} onClose={onClose} />}
        actions={tracks.length > 0 && <>
          <IconButton icon="play" label={'Слушать «' + r.title + '»'} filled size={20}
            onClick={() => playAll(tracks, { context: 'album', listId: albumListId(r.album_ref) })} />
          <IconButton icon="down" label={mode === 'closed' ? 'Показать треки альбома' : 'Свернуть треки альбома'}
            aria-expanded={mode !== 'closed'} size={18} onClick={() => change(mode === 'closed' ? 'preview' : 'closed')}
            className={cx('text-muted', mode !== 'closed' && 'rotate-180')} />
        </>}
        below={mode !== 'closed' && tracks.length > 0 &&
          <div className="min-w-0 pb-2 @min-[32rem]/releases:pl-5">
            {visible.map((t, i) => <TrackRow key={t.ref + ':' + i} track={t} number={t.track_no ?? i + 1} queue={tracks} releaseFeed />)}
            {tracks.length > 3 && <button type="button" onClick={() => change(rest ? 'all' : 'preview')}
              className="ml-2 flex min-h-11 items-center gap-1 whitespace-nowrap text-sm font-medium text-muted hover:text-fg">
              <Icon name="down" size={16} className={rest ? undefined : 'rotate-180'} />
              {rest ? 'Ещё ' + tracksWord(rest) : 'Свернуть до трёх треков'}
            </button>}
          </div>}
      />
    </div>
  );
});

/** The avatar filters the feed and the artist name opens their page. */
function ArtistLine({ f, on, onPick }: { f: FollowOut; on: boolean; onPick: () => void }) {
  const target = { targetType: 'artist' as const, ref: f.like_ref ?? (f.nd_id ? undefined : f.ref), ndId: f.nd_id ?? undefined, data: { name: f.name } };
  const followed = useLiked(target);
  const known = useLikesKnown();
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const id = useId();
  const menu = useRef<HTMLDivElement>(null);
  const unfollow = followed || !known;

  useEffect(() => {
    if (!open) return;
    const close = () => menu.current?.hidePopover();
    window.addEventListener('scroll', close, { passive: true, capture: true });
    window.addEventListener('resize', close);
    return () => {
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('resize', close);
    };
  }, [open]);

  const positionMenu = (event: MouseEvent<HTMLButtonElement>) => {
    if (!menu.current) return;
    const button = event.currentTarget.getBoundingClientRect();
    menu.current.style.left = `${Math.max(8, button.right - 184)}px`;
    menu.current.style.top = `${button.bottom + 60 <= window.innerHeight ? button.bottom : Math.max(8, button.top - 56)}px`;
  };
  const flip = async () => {
    menu.current?.hidePopover();
    setBusy(true);
    try {
      await toggleLike(target);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className={cx('flex items-center rounded-lg pr-1', on && 'bg-accent/10')}>
      <ArtistRow
        artist={{ name: f.name, to: `/artist/${enc(f.ref)}` }}
        className="min-w-0 flex-1 !gap-2 !px-1"
        lead={
          <button type="button" onClick={onPick} aria-pressed={on} aria-label={on ? 'Показать релизы всех' : `Релизы · ${f.name}`} className={cx('shrink-0 rounded-full p-0.5', f.new > 0 && 'ring-2 ring-accent')}>
            <Cover src={f.picture_url} size={42} round icon="user" alt="" />
          </button>
        }
        picture={null}
        sub={
          <span className={unfollow && f.new ? 'text-accent' : undefined}>
            {!unfollow ? 'Подписка снята' : f.new ? `Новых релизов: ${f.new}` : f.last_release_date ? `${f.last_release_title ?? 'Последний релиз'} · ${releaseDay(f.last_release_date)}` : 'Релизов пока не видно'}
          </span>
        }
      />
      <IconButton icon="more" size={18} label={`Действия · ${f.name}`} popoverTarget={id} onClick={positionMenu}
        aria-expanded={open} busy={busy} className="text-muted hover:bg-fg/5 hover:text-fg" />
      <div id={id} ref={menu} popover="auto" onToggle={(event) => setOpen(event.newState === 'open')}
        className="fixed inset-auto m-0 w-[184px] rounded-xl border border-line bg-raised p-1 shadow-xl"
      >
        <button type="button" onClick={() => void flip()} disabled={busy || !known}
          className={cx('flex min-h-11 w-full items-center gap-2 rounded-lg px-3 text-left text-sm hover:bg-fg/5 disabled:opacity-50', unfollow ? 'text-danger' : 'text-fg')}>
          <Icon name={unfollow ? 'x' : 'bell'} size={17} />
          {unfollow ? 'Отписаться' : 'Подписаться'}
        </button>
      </div>
    </div>
  );
}
