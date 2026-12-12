import { useLikedCount } from '../lib/stars';
import { queryClient } from '../lib/queryClient';
import { Fragment, useState } from 'react';
import { useForYouCounts } from '../lib/forYou';
import { forYouListId, likedListId, playlistListId } from '../lib/playbackModes';
import { playlistMenuProps } from '../lib/playlistMenu';
import { api } from '../api/client';
import type { TrackOut } from '../api/types';
import { tracksWord } from '../lib/format';
import { useActiveDownloads } from '../lib/activeDownloads';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useUnseenReleases } from '../lib/releases';
import { AUTO_PLAYLISTS } from '../lib/stats';
import { attempt } from '../lib/ui';
import { playAll } from './catalog';
import { Link, enc, useRoute } from '../lib/router';
import { Icon, type IconName } from './Icon';
import type { Tab } from './TabBar';
import { Cover, cx } from './ui';

const NAV: Array<{ id: Tab; to: string; label: string; icon: IconName }> = [
  { id: 'home', to: '/home', label: 'Главная', icon: 'home' },
  { id: 'search', to: '/search', label: 'Поиск', icon: 'search' },
  { id: 'library', to: '/library', label: 'Библиотека', icon: 'library' },
  { id: 'more', to: '/more', label: 'Меню', icon: 'menu' },
];

/** The left panel of a computer (instead of the tab bar of a phone): the sections on top, then the user's own
 * music — «Любимое», the playlists and the lists that make themselves, one click away from any screen (a phone has
 * them on its «Библиотека»). Its width is `--side-w`, it ends
 * above the player bar (`--tabbar-h`). */
export function Sidebar({ active, last }: { active: Tab | null; last: Partial<Record<Tab, string>> }) {
  const route = useRoute();
  const activeDownloads = useActiveDownloads();
  const lists = useHubQuery({
    queryKey: qk.library.playlists(),
    queryFn: (s) => api.playlists(s),
    keep: 'playlists',
  });
  const counts = useForYouCounts();
  const fresh = useUnseenReleases();
  // the saved filters by tags (lib/tags.ts)
  const sels = useHubQuery({
    queryKey: qk.library.selections(),
    queryFn: (s) => api.tagSelections(s),
    keep: 'selections',
  });
  // «Любимое» is a playlist too: its number of tracks, kept fresh as ♥ are set
  const likedCount = useLikedCount();
  // the downloads: in «Меню». A page of the library is none of the sections: its own row below is lit
  const shown = active && !NAV.some((x) => x.id === active) ? 'more' : active;
  const item = 'flex min-h-10 items-center gap-3 rounded-lg px-3 text-sm transition-colors';
  const at = (to: string) => route.path === to;

  return (
    <aside className="hm-sidebar fixed bottom-(--tabbar-h) left-2 top-2 z-30 flex w-[calc(var(--side-w)-8px)] flex-col gap-2" aria-label="Разделы и медиатека">
      <nav className="space-y-0.5 rounded-2xl bg-surface p-2" aria-label="Разделы">
        {NAV.map((t) => {
          const on = shown === t.id;
          return (
            <Fragment key={t.id}>
            {/* what the followed artists released: before «Меню», which is the last of the sections */}
            {t.id === 'more' && (
            <Link title="Релизы" aria-label="Релизы" to="/subscriptions" aria-current={at('/subscriptions') ? 'page' : undefined} className={cx(item, at('/subscriptions') ? 'bg-accent/15 font-semibold text-accent' : 'text-muted hover:bg-fg/5 hover:text-fg')}>
              <Icon name="bell" size={20} stroke={at('/subscriptions') ? 2.4 : 2} />
              <span className="flex-1">Релизы</span>
              {fresh > 0 && <span className="min-w-5 rounded-full bg-accent px-1.5 text-center text-[11px] font-bold leading-5 text-on-accent">{fresh > 99 ? '99+' : fresh}</span>}
            </Link>
            )}
            <Link title={t.label} aria-label={t.label} to={on ? t.to : (last[t.id] ?? t.to)} aria-current={on ? 'page' : undefined} className={cx(item, on ? 'bg-accent/15 font-semibold text-accent' : 'text-muted hover:bg-fg/5 hover:text-fg')}>
              <Icon name={t.icon} size={20} stroke={on ? 2.4 : 2} />
              <span className="flex-1">{t.label}</span>
              {t.id === 'more' && activeDownloads > 0 && (
                <span className="min-w-5 rounded-full bg-accent px-1.5 text-center text-[11px] font-bold leading-5 text-on-accent">{activeDownloads > 99 ? '99+' : activeDownloads}</span>
              )}
            </Link>
            </Fragment>
          );
        })}
      </nav>
      <div className="flex min-h-0 flex-1 flex-col rounded-2xl bg-surface">
      <div className="flex items-center gap-1 px-3 pb-1 pt-3 text-xs text-dim">
        {/* the page of playlists: all of them, and a new one is made there */}
        <Link to="/playlists" className="flex h-7 flex-1 items-center font-semibold uppercase tracking-wide hover:text-fg">Плейлисты</Link>
      </div>
      <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto p-2 pt-0">
        <div className="group relative">
          <Link to="/liked" aria-current={at('/liked') ? 'page' : undefined} className={cx(item, 'py-1.5', at('/liked') ? 'bg-fg/10 text-fg' : 'text-muted hover:bg-fg/5 hover:text-fg')}>
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-accent/20 text-accent">
              <Icon name="heart" size={18} filled />
            </span>
            <span className="min-w-0">
              <span className={cx('block truncate', at('/liked') ? 'font-semibold text-accent' : 'text-fg')}>Любимое</span>
              {likedCount != null && <span className="block truncate text-xs text-dim">{tracksWord(likedCount)}</span>}
            </span>
          </Link>
          <PlayOver name="Любимое" context="liked" listId={likedListId()} page="/liked" load={async () => (await queryClient.ensureQueryData({ queryKey: qk.library.liked(), queryFn: ({ signal }) => api.ndLiked(signal), revalidateIfStale: true })).songs} />
        </div>
        {(lists.data ?? []).map((p) => {
          const to = `/playlist/${enc(p.id)}`;
          const on = at(`/playlist/${p.id}`) || at(to);
          return (
            <div key={p.id} className="group relative" {...playlistMenuProps(p)}>
              <Link to={to} aria-current={on ? 'page' : undefined} className={cx(item, 'py-1.5', on ? 'bg-fg/10' : 'hover:bg-fg/5')}>
                {/* the playlist's own picture (Navidrome makes one of its albums' covers); it changes with the tracks */}
                <Cover src={p.cover_url ? `${p.cover_url}&size=96` : null} size={36} icon="playlist" />
                <span className="min-w-0">
                  <span className={cx('block truncate', on ? 'font-semibold text-accent' : 'text-fg')}>{p.name}</span>
                  <span className="block truncate text-xs text-dim">{tracksWord(p.song_count + (p.pending_count ?? 0))}</span>
                </span>
              </Link>
              {p.song_count > 0 && <PlayOver name={p.name} context="playlist" listId={playlistListId(p.id)} page={to} load={async () => (await queryClient.ensureQueryData({ queryKey: qk.library.playlist(p.id), queryFn: ({ signal }) => api.playlist(p.id, signal), revalidateIfStale: true })).tracks} />}
            </div>
          );
        })}
        {lists.data && !lists.data.length && <p className="px-3 py-2 text-xs text-dim">Плейлистов пока нет</p>}
        <div className="px-1 pb-1 pt-4 text-xs font-semibold uppercase tracking-wide text-dim">Для вас</div>
        {/* «Микс дня» makes itself, like the rest of these: it is here, not among the playlists one keeps */}
        <div className="group relative">
          <Link to="/mix" aria-current={route.path.startsWith('/mix') ? 'page' : undefined} className={cx(item, 'py-1.5', route.path.startsWith('/mix') ? 'bg-fg/10' : 'hover:bg-fg/5')}>
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-accent/20 text-accent">
              <Icon name="sparkle" size={17} />
            </span>
            <span className="min-w-0">
              <span className={cx('block truncate', route.path.startsWith('/mix') ? 'font-semibold text-accent' : 'text-fg')}>Микс дня</span>
              {counts.mix !== undefined && <span className="block truncate text-xs text-dim">{tracksWord(counts.mix)}</span>}
            </span>
          </Link>
          {(counts.mix ?? 0) > 0 && <PlayOver name="Микс дня" listId={forYouListId('mix')} page="/mix" load={() => api.forYouList('mix', {})} />}
        </div>
        <div className="group relative">
          <Link to="/discoveries" aria-current={at('/discoveries') ? 'page' : undefined} className={cx(item, 'py-1.5', at('/discoveries') ? 'bg-fg/10' : 'hover:bg-fg/5')}>
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-accent/20 text-accent">
              <Icon name="wave" size={17} />
            </span>
            <span className="min-w-0">
              <span className={cx('block truncate', at('/discoveries') ? 'font-semibold text-accent' : 'text-fg')}>Открытия недели</span>
              {counts.weekly !== undefined && <span className="block truncate text-xs text-dim">{tracksWord(counts.weekly)}</span>}
            </span>
          </Link>
          {(counts.weekly ?? 0) > 0 && <PlayOver name="Открытия недели" listId={forYouListId('weekly')} page="/discoveries" load={() => api.forYouList('weekly', {})} />}
        </div>
        {AUTO_PLAYLISTS.map((a) => {
          const to = `/auto/${a.kind}`;
          const on = at(to);
          return (
            <div key={a.kind} className="group relative">
              <Link to={to} aria-current={on ? 'page' : undefined} className={cx(item, 'py-1.5', on ? 'bg-fg/10' : 'hover:bg-fg/5')}>
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-raised text-accent">
                  <Icon name={a.icon} size={17} />
                </span>
                <span className="min-w-0">
                  <span className={cx('block truncate', on ? 'font-semibold text-accent' : 'text-fg')}>{a.title}</span>
                  {counts[a.kind] !== undefined && <span className="block truncate text-xs text-dim">{tracksWord(counts[a.kind]!)}</span>}
                </span>
              </Link>
              {(counts[a.kind] ?? 0) > 0 && <PlayOver name={a.title} listId={forYouListId(a.kind)} page={to} load={() => api.forYouList(a.kind, {})} />}
            </div>
          );
        })}
        <div className="flex items-center gap-1 px-1 pb-1 pt-4 text-xs text-dim">
          <Link to="/tags" className="flex h-7 flex-1 items-center font-semibold uppercase tracking-wide hover:text-fg">Подборки по тегам</Link>
        </div>
        {(sels.data ?? []).map((x) => {
          const to = `/selection/${x.id}`;
          const on = at(to);
          const from = x.scope === 'liked' ? 'Любимое' : x.scope === 'library' ? 'Вся библиотека' : (lists.data?.find((p) => `playlist:${p.id}` === x.scope)?.name ?? 'Плейлист');
          return (
            <Link key={x.id} to={to} aria-current={on ? 'page' : undefined} className={cx(item, 'py-1.5', on ? 'bg-fg/10' : 'hover:bg-fg/5')}>
              <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-raised text-accent">
                <Icon name="filter" size={17} />
              </span>
              <span className="min-w-0">
                <span className={cx('block truncate', on ? 'font-semibold text-accent' : 'text-fg')}>{x.name}</span>
                <span className="block truncate text-xs text-dim">{from}</span>
              </span>
            </Link>
          );
        })}
        {sels.data && !sels.data.length && <p className="px-3 py-1 text-xs text-dim">Сохранённые фильтры по тегам появятся здесь</p>}
      </div>
      </div>
    </aside>
  );
}

/** ▶ over a list's picture while the pointer is on its row: plays the list from the top without opening it. */
function PlayOver({
  name,
  context,
  listId,
  page,
  load,
}: {
  name: string;
  context?: string;
  listId?: string | null;
  page: string;
  load: () => Promise<readonly TrackOut[] | { tracks: readonly TrackOut[]; context?: string }>;
}) {
  const [busy, setBusy] = useState(false);
  const play = async () => {
    if (busy) return;
    setBusy(true);
    const res = await attempt(load);
    setBusy(false);
    if (!res) return;
    const tracks = 'tracks' in res ? res.tracks : res;
    const ctx = 'tracks' in res ? (res.context ?? context) : context;
    if (tracks.length) playAll(tracks, { context: ctx, listId, page });
  };
  return (
    <button
      type="button"
      onClick={() => void play()}
      aria-label={`Слушать: ${name}`}
      title={`Слушать: ${name}`}
      className={cx('absolute left-3 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-md bg-black/60 text-white transition focus-visible:opacity-100', busy ? 'opacity-100' : 'opacity-0 group-hover:opacity-100')}
    >
      <Icon name="play" size={20} filled className="translate-x-px" />
    </button>
  );
}
