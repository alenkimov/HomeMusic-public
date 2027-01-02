import { CreatePlaylist, LibraryList, SelectionRow, UnifiedLibraryList } from '../components/LibraryList';
import { useAlbumLinks } from '../lib/favoriteAlbums';
import { ShelfAlbum } from '../components/MusicShelf';
import { Chip } from '../components/Chip';
import { useEffect, useRef, useState } from 'react';

import { api } from '../api/client';
import type { PlaylistOut } from '../api/types';

import { ArtistRow, artistLine } from '../components/Artist';
import { Icon, type IconName } from '../components/Icon';
import { MobileSearchDock } from '../components/MobileSearchDock';
import { SearchPill } from '../components/SearchPill';
import { ArtistBubble, TrackRow, TrackTableHeader } from '../components/catalog';
import { TrackTable } from '../components/TrackTable';
import { buttonClass, Empty, ErrorState, IconButton, PageBar, PageHeader, SectionTitle, Sheet, SkeletonRows, cx } from '../components/ui';

import { useDesktop } from '../lib/desktop';
import { fmtSize, plural, tracksWord } from '../lib/format';
import { useDebounced } from '../lib/hooks';
import { setLibraryFilter, useLibraryFilter, type LibraryFilter } from '../lib/libraryFilterStore';
import { useSavedListSearch } from '../lib/listSearchStore';
import { primeMobileSearchFocus } from '../lib/mobileSearch';
import { offlineSupported, useKeptLists } from '../lib/offline';
import { filteredListId } from '../lib/playbackModes';
import { hasAnyPerm } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { useReleases } from '../lib/releases';
import { enc, goBack, Link, navigate } from '../lib/router';
import { useSession } from '../lib/session';
import type { TagSelection } from '../lib/tags';
import { useRegisterPullSearch } from '../lib/topPull';


export function FavoriteAlbumsPage() {
  const albums = useAlbumLinks();
  return <div>
    <PageHeader title="Любимые альбомы" back="/library" />
    <div className="px-4 lg:px-6">
      <div className="mb-3 flex items-center justify-between text-sm text-muted">
        <span>{albums.length + ' ' + plural(albums.length, ['альбом', 'альбома', 'альбомов'])}</span>
      </div>
      {!albums.length ?
        <Empty icon="heart" title="Здесь появятся любимые альбомы" /> :
        <div className="grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-[repeat(auto-fill,minmax(160px,1fr))]">
          {albums.map((a) => <ShelfAlbum key={a.to} {...a} />)}
        </div>}
    </div>
  </div>;
}

function LibraryArtistsFeed() {
  const res = useReleases();
  const following = res.data?.following ?? [];

  if (res.loading && !res.data) return <SkeletonRows n={5} />;
  if (res.error && !res.data) return <ErrorState text={res.error} onRetry={() => res.reload()} />;
  if (!following.length) {
    return (
      <Empty
        icon="mic"
        title="Нет любимых исполнителей"
        text="Подпишитесь на исполнителя, чтобы видеть его здесь и получать новые релизы."
      >
        <Link to="/artists" className={buttonClass('secondary', true)}>
          Все исполнители медиатеки
        </Link>
      </Empty>
    );
  }
  return (
    <div className="space-y-2">
      <div>
        {following.map((f) => (
          <ArtistRow
            key={f.ref}
            artist={{ name: f.name, to: `/artist/${enc(f.ref)}`, photo: f.picture_url }}
            sub={f.new > 0 ? `Новых релизов: ${f.new}` : artistLine()}
            className="px-3"
          />
        ))}
      </div>
      <div className="px-2 pt-2">
        <Link to="/artists" className={buttonClass('secondary', true, 'w-full')}>
          Все исполнители медиатеки
        </Link>
      </div>
    </div>
  );
}

function LibraryDownloadedFeed({ kept }: { kept: ReturnType<typeof useKeptLists> }) {
  if (!kept.lists.length) {
    return (
      <Empty
        icon="download"
        title="На устройстве пока пусто"
        text="Откройте плейлист или «Любимое» и нажмите на значок загрузки, чтобы слушать без сети."
      >
        <Link to="/offline" className={buttonClass('secondary', true)}>
          Офлайн-хранилище
        </Link>
      </Empty>
    );
  }
  return (
    <div className="space-y-2">
      <div>
        {kept.lists.map((list) => {
          const st = kept.stateOf(list);
          const bytes = kept.sizeOf(list);
          const isLiked = list.key === 'liked';
          const isAlbum = list.key.startsWith('album:') || list.key.startsWith('nd-album:');
          return (
            <Link
              key={list.key}
              to={list.to}
              className="flex h-[60px] select-none items-center gap-3 rounded-lg px-3 text-sm transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11]"
            >
              <span className={cx('grid size-11 shrink-0 place-items-center rounded-md', isLiked ? 'bg-accent/15 text-accent' : 'bg-raised text-fg')}>
                <Icon name={isLiked ? 'heart' : isAlbum ? 'disc' : 'playlist'} size={20} filled={isLiked} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate font-medium text-fg">{list.title}</span>
                <span className="block truncate text-xs text-muted tabular-nums">
                  {st.busy ? `Скачивается ${st.done} из ${st.total}` : `${tracksWord(st.done)} · ${fmtSize(bytes)}`}
                </span>
              </span>
              <Icon name="chevron" size={16} className="shrink-0 text-dim" />
            </Link>
          );
        })}
      </div>
      <div className="px-2 pt-2">
        <Link to="/offline" className={buttonClass('secondary', true, 'w-full')}>
          Офлайн-хранилище · {tracksWord(kept.tracks)} ({fmtSize(kept.bytes)})
        </Link>
      </div>
    </div>
  );
}

function LibraryTagsFeed({ selections, lists }: { selections: TagSelection[]; lists?: PlaylistOut[] }) {
  return (
    <div className="space-y-2">
      {selections.length > 0 ? (
        <div>
          {selections.map((x) => (
            <SelectionRow key={x.id} selection={x} lists={lists} />
          ))}
        </div>
      ) : (
        <Empty icon="tag" title="Пока нет подборок по тегам" text="Отфильтруйте треки по тегам и сохраните подборку." />
      )}
      <div className="px-2 pt-2">
        <Link to="/tags" className={buttonClass('secondary', true, 'w-full')}>
          Все теги и подборки
        </Link>
      </div>
    </div>
  );
}

function LibraryMoreSheet({
  open,
  canFiles,
  onClose,
}: {
  open: boolean;
  canFiles: boolean;
  onClose: () => void;
}) {
  const sections: Array<{ to: string; icon: IconName; label: string }> = [
    { to: '/lib/albums', icon: 'disc', label: 'Все альбомы медиатеки' },
    { to: '/files', icon: 'folder', label: canFiles ? 'Все файлы' : 'Мои файлы' },
    { to: '/tags', icon: 'tag', label: 'Все теги и подборки' },
    { to: '/playlists', icon: 'link', label: 'Импорт плейлиста по ссылке' },
    ...(offlineSupported() ? [{ to: '/offline', icon: 'hardDrive' as const, label: 'Офлайн-хранилище' }] : []),
  ];
  return (
    <Sheet open={open} onClose={onClose} title="Разделы медиатеки">
      <div className="flex flex-col gap-1">
        {sections.map((item) => (
          <button
            key={item.to}
            type="button"
            onClick={() => {
              onClose();
              navigate(item.to);
            }}
            className="flex min-h-12 w-full items-center gap-3 rounded-xl px-3 text-left text-sm font-medium text-fg transition-colors hover:bg-fg/[0.06] active:bg-fg/[0.11]"
          >
            <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-raised text-accent">
              <Icon name={item.icon} size={18} />
            </span>
            <span className="min-w-0 flex-1 truncate">{item.label}</span>
            <Icon name="chevron" size={16} className="shrink-0 text-dim" />
          </button>
        ))}
      </div>
    </Sheet>
  );
}

export function LibraryPage() {
  const { me } = useSession();
  const canFiles = hasAnyPerm(me, 'manage_files', 'delete_files');
  const lists = useHubQuery({ queryKey: qk.library.playlists(), queryFn: (s) => api.playlists(s), keep: 'playlists' });
  const sels = useHubQuery({ queryKey: qk.library.selections(), queryFn: (s) => api.tagSelections(s), keep: 'selections' });
  const kept = useKeptLists();
  const online = useHubReachable();
  const filter = useLibraryFilter();
  const [moreOpen, setMoreOpen] = useState(false);
  const autoOfflineChecked = useRef(false);

  const selections = sels.data ?? [];
  const hasOffline = offlineSupported();
  const hasKept = kept.tracks > 0 || kept.lists.length > 0;
  const showDownloadedChip = hasOffline && (hasKept || !online);
  const showTagsChip = selections.length > 0;

  useEffect(() => {
    if (autoOfflineChecked.current) return;
    if (online) {
      autoOfflineChecked.current = true;
      return;
    }
    if (hasOffline && hasKept) {
      autoOfflineChecked.current = true;
      if (filter === 'all') setLibraryFilter('downloaded');
    }
  }, [online, hasOffline, hasKept, filter]);

  useRegisterPullSearch(
    !moreOpen
      ? () => {
          primeMobileSearchFocus();
          navigate('/library/search');
        }
      : null,
  );

  const selectFilter = (next: LibraryFilter) => {
    autoOfflineChecked.current = true;
    setLibraryFilter(next);
  };

  const effectiveFilter: LibraryFilter =
    (filter === 'downloaded' && !showDownloadedChip) || (filter === 'tags' && !showTagsChip)
      ? 'all'
      : filter;

  const chips: Array<{ id: LibraryFilter; label: string }> = [
    { id: 'all', label: 'Все' },
    { id: 'playlists', label: 'Плейлисты' },
    { id: 'albums', label: 'Альбомы' },
    { id: 'artists', label: 'Исполнители' },
    ...(showDownloadedChip ? [{ id: 'downloaded' as const, label: 'На устройстве' }] : []),
    ...(showTagsChip ? [{ id: 'tags' as const, label: 'Теги' }] : []),
  ];

  return (
    <div className="hm-collection pt-safe pb-4">
      <PageBar className="flex min-h-16 items-center gap-1 py-2 @[44rem]:min-h-20">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <h1 className="hm-page-title truncate">Библиотека</h1>
          {effectiveFilter !== 'all' && (
            <button
              type="button"
              onClick={() => selectFilter('all')}
              aria-label="Сбросить фильтр библиотеки"
              className="inline-flex min-h-11 shrink-0 items-center px-1.5"
            >
              <span className="inline-flex h-7 items-center rounded-full bg-fg/10 px-2.5 text-xs font-medium text-muted transition-colors hover:bg-fg/15 hover:text-fg">
                Сброс ×
              </span>
            </button>
          )}
        </div>
        <IconButton icon="history" size={22} label="История" onClick={() => navigate('/history')} />
        <IconButton
          icon="search"
          size={22}
          label="Поиск по библиотеке"
          onClick={() => {
            primeMobileSearchFocus();
            navigate('/library/search');
          }}
        />
        <CreatePlaylist />
        <IconButton icon="more" size={22} label="Ещё разделы" onClick={() => setMoreOpen(true)} />
      </PageBar>

      <div className="flex flex-col gap-3">
        <nav aria-label="Фильтр библиотеки" className="no-scrollbar flex items-center gap-2 overflow-x-auto pb-1">
          {chips.map((c) => {
            const active = effectiveFilter === c.id;
            return (
              <Chip
                key={c.id}
                tone={active ? 'on' : 'plain'}
                button={{ 'aria-pressed': active }}
                onClick={() => selectFilter(c.id)}
                className="min-h-10 px-3.5 text-sm font-medium pointer-coarse:min-h-11"
              >
                {c.label}
              </Chip>
            );
          })}
        </nav>

        {effectiveFilter === 'all' && (
          <>
            <UnifiedLibraryList lists={lists.data} selections={selections} />
            {lists.error && !lists.data && <ErrorState text={lists.error} onRetry={() => lists.reload()} />}
          </>
        )}
        {effectiveFilter === 'playlists' && (
          <>
            <LibraryList kind="playlist" lists={lists.data} />
            {lists.error && !lists.data && <ErrorState text={lists.error} onRetry={() => lists.reload()} />}
          </>
        )}
        {effectiveFilter === 'albums' && <LibraryList kind="album" />}
        {effectiveFilter === 'artists' && <LibraryArtistsFeed />}
        {effectiveFilter === 'downloaded' && <LibraryDownloadedFeed kept={kept} />}
        {effectiveFilter === 'tags' && <LibraryTagsFeed selections={selections} lists={lists.data} />}
      </div>

      <LibraryMoreSheet open={moreOpen} canFiles={canFiles} onClose={() => setMoreOpen(false)} />
    </div>
  );
}

/** The search of «Библиотека» (`/library/search`): through what the listener keeps and nothing else — the artists
 * they follow and the tracks of their playlists and «Любимое» (`/api/search/mine`). No releases: a release is not
 * kept as such. The field has the cursor at once: the page is opened to type. */
export function LibrarySearchPage() {
  const desktop = useDesktop();
  const [q, setQ] = useSavedListSearch('/library/search');
  const dq = useDebounced(q.trim(), 100);
  const input = useRef<HTMLInputElement>(null);
  const [initialEmpty] = useState(() => !q);
  useEffect(() => {
    if (desktop && initialEmpty) input.current?.focus();
  }, [desktop, initialEmpty]);
  const res = useHubQuery({
    queryKey: qk.search.mine(dq),
    queryFn: (s) => api.searchMine(dq, s),
    enabled: !!dq,
  });
  const d = dq ? res.data : null;
  const tracks = d?.tracks ?? [];
  const totalFound = d ? d.artists.length + tracks.length : null;
  return (
    <div className="pb-4">
      <PageHeader
        title="Поиск по библиотеке"
        back="/library"
        toolbar={
          desktop ? (
            <div className="px-4 pb-2 lg:px-6">
              <SearchPill
                size="lg"
                className="max-w-[34rem]"
                inputRef={input}
                value={q}
                onChange={setQ}
                placeholder="Что ищем?"
                ariaLabel="Поиск по библиотеке"
              />
            </div>
          ) : undefined
        }
      />
      {!desktop && (
        <MobileSearchDock
          open
          autoFocus={initialEmpty}
          value={q}
          onChange={setQ}
          placeholder="Что ищем?"
          count={totalFound}
          onClose={() => {
            setQ('');
            goBack('/library');
          }}
        />
      )}
      {!dq ? null : res.loading && !d ? (
        <SkeletonRows n={6} />
      ) : res.error ? (
        <ErrorState text={res.error} onRetry={() => res.reload()} />
      ) : d && !d.artists.length && !tracks.length ? (
        <Empty icon="search" title="В библиотеке такого нет" text="Попробуйте другое написание — или поищите во всём каталоге на вкладке «Поиск»." />
      ) : (
        d && (
          <>
            {d.artists.length > 0 && (
              <section aria-label="Исполнители">
                <SectionTitle page>Исполнители</SectionTitle>
                <div className="no-scrollbar flex gap-3 overflow-x-auto px-4 pb-1 lg:px-6">
                  {d.artists.map((a) => (
                    <ArtistBubble key={a.ref} artist={a} />
                  ))}
                </div>
              </section>
            )}
            {tracks.length > 0 && (
              <section aria-label="Треки">
                <SectionTitle page>Треки</SectionTitle>
                <TrackTable tracks={tracks} numbered album>
                  <TrackTableHeader numbered album />
                  {tracks.map((t, i) => (
                    <TrackRow key={`${t.ref}:${i}`} track={t} showAlbum queue={tracks.filter((x) => !x.unknown)} listId={filteredListId('library-search')} rows={tracks} index={i + 1} />
                  ))}
                </TrackTable>
              </section>
            )}
          </>
        )
      )}
    </div>
  );
}
