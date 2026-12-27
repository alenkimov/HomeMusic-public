import { CreatePlaylist, LibraryList } from './LibraryList';
import { api } from '../api/client';
import { useActiveDownloads } from '../lib/activeDownloads';
import { useOfflineBannerState } from '../lib/netNotice';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, navigate, useRoute } from '../lib/router';
import { Icon, type IconName } from './Icon';
import type { Tab } from './TabBar';
import { cx, IconButton, PlayingBars } from './ui';
import { useListen } from '../lib/listen';
import { selectionListId } from '../lib/playbackModes';

const NAV: Array<{ id: Tab; to: string; label: string; icon: IconName }> = [
  { id: 'home', to: '/home', label: 'Главная', icon: 'home' },
  { id: 'search', to: '/search', label: 'Поиск', icon: 'search' },
  { id: 'more', to: '/more', label: 'Меню', icon: 'menu' },
];

export function Sidebar({ active, last }: { active: Tab | null; last: Partial<Record<Tab, string>> }) {
  const route = useRoute();
  const activeDownloads = useActiveDownloads();
  const { showOffline } = useOfflineBannerState();
  const activeListId = useListen((s) => (s.track ? s.listId : null));
  const activePage = useListen((s) => (s.track ? s.page : ''));
  const playingPhase = useListen((s) => s.phase === 'playing');
  const lists = useHubQuery({
    queryKey: qk.library.playlists(),
    queryFn: (s) => api.playlists(s),
    keep: 'playlists',
  });
  // the saved filters by tags (lib/tags.ts)
  const sels = useHubQuery({
    queryKey: qk.library.selections(),
    queryFn: (s) => api.tagSelections(s),
    keep: 'selections',
  });
  // the downloads: in «Меню». A page of the library is none of the sections: its own row below is lit
  const shown = active !== 'library' && active && !NAV.some((x) => x.id === active) ? 'more' : active;
  const item = 'flex min-h-10 items-center gap-3 rounded-lg px-3 text-sm transition-colors duration-150';
  const navBtn = 'relative flex min-h-10 items-center justify-center rounded-lg transition-[background-color,color,transform] duration-150 active:scale-95';
  const at = (to: string) => route.path === to;

  return (
    <aside className="hm-sidebar fixed bottom-(--tabbar-h) left-2 top-2 z-30 flex w-[calc(var(--side-w)-8px)] flex-col gap-2 overflow-hidden overscroll-contain" aria-label="Разделы и медиатека">
      <nav className="flex flex-col gap-0.5 rounded-lg bg-surface p-2 min-[1100px]:grid min-[1100px]:grid-cols-3 min-[1100px]:gap-1 min-[1100px]:p-1.5" aria-label="Разделы">
        {NAV.map((t) => {
          const on = shown === t.id;
          const offlineMore = t.id === 'more' && showOffline;
          return (
            <Link
              key={t.id}
              title={offlineMore ? `${t.label} · без сети` : t.label}
              aria-label={offlineMore ? `${t.label} · без сети` : t.label}
              to={on ? t.to : (last[t.id] ?? t.to)}
              aria-current={on ? 'page' : undefined}
              className={cx(navBtn, on ? 'bg-accent/15 text-accent' : 'text-muted hover:bg-fg/[0.06] hover:text-fg active:bg-fg/[0.11]')}
            >
              <Icon
                name={offlineMore ? 'wifiOff' : t.icon}
                size={20}
                stroke={on ? 2.4 : 2}
                className={offlineMore ? 'text-amber-400' : undefined}
              />
              {t.id === 'more' && activeDownloads > 0 && (
                <span className="absolute left-1/2 top-1 ml-1.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[10px] font-bold leading-none text-on-accent ring-2 ring-bg">
                  {activeDownloads > 99 ? '99+' : activeDownloads}
                </span>
              )}
            </Link>
          );
        })}
        <Link to="/liked" aria-label="Любимое" title="Любимое" className={cx(navBtn, 'min-[1100px]:hidden', at('/liked') ? 'text-accent' : 'text-muted hover:bg-fg/[0.06] hover:text-fg active:bg-fg/[0.11]')}><Icon name="heart" size={20} /></Link>
        <Link to="/liked/albums" aria-label="Любимые альбомы" title="Любимые альбомы" className={cx(navBtn, 'min-[1100px]:hidden', at('/liked/albums') ? 'text-accent' : 'text-muted hover:bg-fg/[0.06] hover:text-fg active:bg-fg/[0.11]')}><Icon name="disc" size={20} /></Link>
        <Link to="/playlists" aria-label="Плейлисты" title="Плейлисты" className={cx(navBtn, 'min-[1100px]:hidden', at('/playlists') ? 'text-accent' : 'text-muted hover:bg-fg/[0.06] hover:text-fg active:bg-fg/[0.11]')}><Icon name="playlist" size={20} /></Link>
      </nav>
      <div className="flex min-h-0 flex-1 flex-col rounded-lg bg-surface">
      <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto overscroll-contain pb-2 pl-2 pr-1 pt-1.5">
        <div className="flex items-center justify-between py-1 pl-3 pr-1">
          <Link to="/playlists" className="text-xs font-semibold uppercase tracking-wide text-dim transition-[color,opacity] duration-150 hover:text-fg active:opacity-75">Плейлисты</Link>
          <div className="flex items-center gap-0.5 text-muted" role="group" aria-label="Библиотека">
            <CreatePlaylist compact />
            <IconButton icon="search" size={17} label="Поиск по библиотеке" onClick={() => navigate('/library/search')} className="!h-8 !w-8 text-muted hover:text-fg" />
          </div>
        </div>
        <LibraryList kind="playlist" lists={lists.data} compact />
        <Link to="/liked/albums" className="block px-3 pb-2 pt-4 text-xs font-semibold uppercase tracking-wide text-dim transition-[color,opacity] duration-150 hover:text-fg active:opacity-75">Альбомы</Link>
        <LibraryList kind="album" compact />
        <div className="flex items-center gap-1 px-1 pb-1 pt-4 text-xs text-dim">
          <Link to="/tags" className="flex h-7 flex-1 items-center font-semibold uppercase tracking-wide transition-[color,opacity] duration-150 hover:text-fg active:opacity-75">Подборки по тегам</Link>
        </div>
        {(sels.data ?? []).map((x) => {
          const to = `/selection/${x.id}`;
          const on = at(to);
          const selId = selectionListId(String(x.id));
          const current = (!!selId && activeListId === selId) || activePage === to;
          const from = x.scope === 'liked' ? 'Любимое' : x.scope === 'library' ? 'Вся библиотека' : (lists.data?.find((p) => `playlist:${p.id}` === x.scope)?.name ?? 'Плейлист');
          return (
            <Link key={x.id} to={to} aria-current={on ? 'page' : undefined} className={cx(item, 'py-1.5', on ? 'bg-fg/[0.08]' : 'hover:bg-fg/[0.06] active:bg-fg/[0.11]')}>
              <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-raised text-accent">
                <Icon name="filter" size={17} />
              </span>
              <span className="min-w-0">
                <span className="flex min-w-0 items-center gap-1.5">
                  {current && <PlayingBars on={playingPhase} />}
                  <span className={cx('min-w-0 truncate font-medium', current ? 'text-accent' : 'text-fg')}>{x.name}</span>
                </span>
                <span className="block truncate text-xs text-dim">{from}</span>
              </span>
            </Link>
          );
        })}
        {sels.data && !sels.data.length && <p className="px-3 py-1 text-xs text-dim">Сохранённые фильтры по тегам появятся здесь</p>}
      </div>
      {showOffline && (
        <Link
          to="/offline"
          className="m-2 mt-0 flex items-center gap-2 rounded-lg border border-amber-400/25 bg-amber-400/10 px-3 py-2 text-xs font-medium text-amber-200 transition-colors hover:bg-amber-400/15"
        >
          <Icon name="wifiOff" size={15} className="shrink-0 text-amber-400" />
          <span className="min-w-0 flex-1 truncate">Без сети · скачанное</span>
        </Link>
      )}
      </div>
    </aside>
  );
}
