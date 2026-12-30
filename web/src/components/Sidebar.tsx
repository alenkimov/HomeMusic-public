import { CollapsedLibraryRail, CreatePlaylist, LibraryList } from './LibraryList';
import { api } from '../api/client';
import type { PlaylistOut } from '../api/types';
import type { TagSelection } from '../lib/tags';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, useRoute } from '../lib/router';
import { toggleSidebarCollapsed, useSidebarCollapsed } from '../lib/sidebarState';
import { Icon } from './Icon';
import { cx, IconButton, iconButtonClass, PlayingBars } from './ui';
import { useListen } from '../lib/listen';
import { selectionListId } from '../lib/playbackModes';

const CATALOG_LINKS = [
  { to: '/lib/albums', icon: 'disc' as const, label: 'Все альбомы' },
  { to: '/artists', icon: 'mic' as const, label: 'Исполнители' },
  { to: '/files', icon: 'folder' as const, label: 'Файлы' },
];

function CollapsedSidebarBody({
  at,
  lists,
  selections,
}: {
  at: (to: string) => boolean;
  lists: PlaylistOut[] | undefined;
  selections: TagSelection[] | undefined;
}) {
  return (
    <div className="flex min-h-0 flex-1 flex-col items-center rounded-lg bg-surface py-2">
      <div className="flex flex-col items-center gap-1 pb-2">
        <IconButton
          icon="panelLeft"
          size={19}
          label="Развернуть медиатеку"
          onClick={toggleSidebarCollapsed}
          className="!h-10 !w-10 text-muted hover:text-fg"
        />
        <Link
          to="/library/search"
          title="Поиск по библиотеке"
          aria-label="Поиск по библиотеке"
          aria-current={at('/library/search') ? 'page' : undefined}
          className={cx(
            'flex size-9 items-center justify-center rounded-full transition-colors',
            at('/library/search')
              ? 'bg-accent/18 text-accent hover:bg-accent/25'
              : 'bg-fg/[0.06] text-muted hover:bg-fg/[0.12] hover:text-fg',
          )}
        >
          <Icon name="search" size={17} />
        </Link>
      </div>
      <div className="no-scrollbar flex w-full flex-1 flex-col items-center gap-1.5 overflow-y-auto overscroll-contain px-1.5 pb-2">
        <CollapsedLibraryRail lists={lists} selections={selections} />
      </div>
    </div>
  );
}

function ExpandedSidebarBody({
  at,
  lists,
  selections,
  activeListId,
  activePage,
  playingPhase,
}: {
  at: (to: string) => boolean;
  lists: PlaylistOut[] | undefined;
  selections: TagSelection[] | undefined;
  activeListId: string | null;
  activePage: string;
  playingPhase: boolean;
}) {
  const item = 'flex min-h-10 items-center gap-3 rounded-lg px-3 text-sm transition-colors duration-150';
  return (
    <div className="flex min-h-0 flex-1 flex-col rounded-lg bg-surface">
      <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto overscroll-contain pb-2 pl-2 pr-1 pt-1.5">
        <div className="flex items-center justify-between py-1 pl-2 pr-1">
          <div className="flex min-w-0 items-center gap-1">
            <IconButton
              icon="panelLeft"
              size={17}
              label="Свернуть медиатеку"
              onClick={toggleSidebarCollapsed}
              className="!h-8 !w-8 text-muted hover:text-fg"
            />
            <Link
              to="/library"
              className="text-xs font-semibold uppercase tracking-wide text-dim transition-[color,opacity] duration-150 hover:text-fg active:opacity-75"
            >
              Медиатека
            </Link>
          </div>
          <div className="flex items-center gap-0.5 text-muted" role="group" aria-label="Библиотека">
            <CreatePlaylist compact />
            <Link
              to="/library/search"
              title="Поиск по библиотеке"
              aria-label="Поиск по библиотеке"
              aria-current={at('/library/search') ? 'page' : undefined}
              className={iconButtonClass(cx('!h-8 !w-8', at('/library/search') ? '!text-accent' : 'text-muted hover:text-fg'))}
            >
              <Icon name="search" size={17} />
            </Link>
          </div>
        </div>
        <nav aria-label="Каталог медиатеки" className="space-y-0.5 pb-1">
          {CATALOG_LINKS.map((entry) => {
            const on = at(entry.to);
            return (
              <Link
                key={entry.to}
                to={entry.to}
                aria-current={on ? 'page' : undefined}
                className={cx(
                  'flex min-h-9 items-center gap-2.5 rounded-lg px-2.5 text-[13px] font-medium transition-colors duration-150',
                  on ? 'bg-fg/[0.08] text-fg' : 'text-muted hover:bg-fg/[0.06] hover:text-fg active:bg-fg/[0.11]',
                )}
              >
                <Icon name={entry.icon} size={16} className={on ? 'text-accent' : 'text-muted'} />
                <span className="truncate">{entry.label}</span>
              </Link>
            );
          })}
        </nav>
        <Link
          to="/playlists"
          className="block px-3 pb-1.5 pt-2 text-xs font-semibold uppercase tracking-wide text-dim transition-[color,opacity] duration-150 hover:text-fg active:opacity-75"
        >
          Плейлисты
        </Link>
        <LibraryList kind="playlist" lists={lists} compact />
        <Link
          to="/liked/albums"
          className="block px-3 pb-2 pt-4 text-xs font-semibold uppercase tracking-wide text-dim transition-[color,opacity] duration-150 hover:text-fg active:opacity-75"
        >
          Альбомы
        </Link>
        <LibraryList kind="album" compact />
        <div className="flex items-center gap-1 px-1 pb-1 pt-4 text-xs text-dim">
          <Link
            to="/tags"
            className="flex h-7 flex-1 items-center font-semibold uppercase tracking-wide transition-[color,opacity] duration-150 hover:text-fg active:opacity-75"
          >
            Подборки по тегам
          </Link>
        </div>
        {(selections ?? []).map((x) => {
          const to = `/selection/${x.id}`;
          const on = at(to);
          const selId = selectionListId(String(x.id));
          const current = (Boolean(selId) && activeListId === selId) || activePage === to;
          const from =
            x.scope === 'liked'
              ? 'Любимое'
              : x.scope === 'library'
                ? 'Вся библиотека'
                : (lists?.find((p) => `playlist:${p.id}` === x.scope)?.name ?? 'Плейлист');
          return (
            <Link
              key={x.id}
              to={to}
              aria-current={on ? 'page' : undefined}
              className={cx(item, 'py-1.5', on ? 'bg-fg/[0.08]' : 'hover:bg-fg/[0.06] active:bg-fg/[0.11]')}
            >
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
        {selections && !selections.length && (
          <p className="px-3 py-1 text-xs text-dim">Сохранённые фильтры по тегам появятся здесь</p>
        )}
      </div>
    </div>
  );
}

export function Sidebar() {
  const route = useRoute();
  const collapsed = useSidebarCollapsed();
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
  const at = (to: string) => route.path === to;

  return (
    <aside
      className="hm-sidebar fixed bottom-(--tabbar-h) left-2 top-(--page-top) z-30 flex w-[calc(var(--side-w)-8px)] flex-col gap-2 overflow-hidden overscroll-contain"
      aria-label="Медиатека"
    >
      {collapsed ? (
        <CollapsedSidebarBody at={at} lists={lists.data} selections={sels.data} />
      ) : (
        <ExpandedSidebarBody
          at={at}
          lists={lists.data}
          selections={sels.data}
          activeListId={activeListId}
          activePage={activePage}
          playingPhase={playingPhase}
        />
      )}
    </aside>
  );
}
