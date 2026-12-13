import { DownloadedPlaylist } from './Offline';
import { CreatePlaylist, LibraryList, PlayOver } from './LibraryList';
import { useLikedCount } from '../lib/stars';
import { queryClient } from '../lib/queryClient';
import { Fragment } from 'react';
import { likedListId } from '../lib/playbackModes';
import { api } from '../api/client';
import { tracksWord } from '../lib/format';
import { useActiveDownloads } from '../lib/activeDownloads';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useUnseenReleases } from '../lib/releases';
import { Link, navigate, useRoute } from '../lib/router';
import { Icon, type IconName } from './Icon';
import type { Tab } from './TabBar';
import { cx, IconButton } from './ui';

const NAV: Array<{ id: Tab; to: string; label: string; icon: IconName }> = [
  { id: 'home', to: '/home', label: 'Главная', icon: 'home' },
  { id: 'search', to: '/search', label: 'Поиск', icon: 'search' },
  { id: 'more', to: '/more', label: 'Меню', icon: 'menu' },
];

export function Sidebar({ active, last }: { active: Tab | null; last: Partial<Record<Tab, string>> }) {
  const route = useRoute();
  const activeDownloads = useActiveDownloads();
  const lists = useHubQuery({
    queryKey: qk.library.playlists(),
    queryFn: (s) => api.playlists(s),
    keep: 'playlists',
  });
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
  const shown = active !== 'library' && active && !NAV.some((x) => x.id === active) ? 'more' : active;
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
        <Link to="/liked" aria-label="Любимое" title="Любимое" className={cx(item, 'min-[1100px]:hidden', at('/liked') ? 'text-accent' : 'text-muted')}><Icon name="heart" size={20} /></Link>
        <Link to="/liked/albums" aria-label="Любимые альбомы" title="Любимые альбомы" className={cx(item, 'min-[1100px]:hidden text-muted')}><Icon name="disc" size={20} /></Link>
        <Link to="/playlists" aria-label="Плейлисты" title="Плейлисты" className={cx(item, 'min-[1100px]:hidden', at('/playlists') ? 'text-accent' : 'text-muted')}><Icon name="playlist" size={20} /></Link>
      </nav>
      <div className="flex min-h-0 flex-1 flex-col rounded-2xl bg-surface">
      <div className="flex items-center justify-between px-3 pt-1 text-muted" role="group" aria-label="Библиотека">
        <CreatePlaylist />
        <IconButton icon="search" size={19} label="Поиск по библиотеке" onClick={() => navigate('/library/search')} />
      </div>
      <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto p-2 pt-0">
        <Link to="/playlists" className="block px-3 py-2 text-xs font-semibold uppercase tracking-wide text-dim hover:text-fg">Плейлисты</Link>
        <div className="group relative">
          <Link to="/liked" aria-current={at('/liked') ? 'page' : undefined} className={cx(item, 'py-1.5', at('/liked') ? 'bg-fg/10 text-fg' : 'text-muted hover:bg-fg/5 hover:text-fg')}>
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-accent/20 text-accent">
              <Icon name="heart" size={18} filled />
            </span>
            <span className="min-w-0">
              <span className={cx('block truncate', at('/liked') ? 'font-semibold text-accent' : 'text-fg')}>Любимое</span>
              <span className="flex items-center gap-1 text-xs text-dim">
                <DownloadedPlaylist path="/liked" count={likedCount} />
                {likedCount != null && <span className="truncate">{tracksWord(likedCount)}</span>}
              </span>
            </span>
          </Link>
          <PlayOver name="Любимое" context="liked" listId={likedListId()} page="/liked" load={async () => (await queryClient.ensureQueryData({ queryKey: qk.library.liked(), queryFn: ({ signal }) => api.ndLiked(signal), revalidateIfStale: true })).songs} />
        </div>
        <LibraryList kind="playlist" lists={lists.data} compact />
        <Link to="/liked/albums" className="block px-3 pb-2 pt-4 text-xs font-semibold uppercase tracking-wide text-dim hover:text-fg">Альбомы</Link>
        <LibraryList kind="album" compact />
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
