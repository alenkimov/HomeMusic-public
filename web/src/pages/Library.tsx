import { CreatePlaylist, LibraryList } from '../components/LibraryList';
import { useAlbumLinks } from '../lib/favoriteAlbums';
import { MusicShelf, ShelfAlbum } from '../components/MusicShelf';
import { Chip } from '../components/Chip';
import { useEffect, useRef, useState } from 'react';

import { api } from '../api/client';

import { Icon } from '../components/Icon';
import { MobileSearchDock } from '../components/MobileSearchDock';
import { SearchPill } from '../components/SearchPill';
import { ArtistBubble, TrackRow, TrackTableHeader } from '../components/catalog';
import { TrackTable } from '../components/TrackTable';
import { Empty, ErrorState, IconButton, PageBar, PageHeader, SectionTitle, SkeletonRows } from '../components/ui';

import { useDesktop } from '../lib/desktop';
import { plural } from '../lib/format';
import { useDebounced } from '../lib/hooks';
import { useSavedListSearch } from '../lib/listSearchStore';
import { primeMobileSearchFocus } from '../lib/mobileSearch';
import { offlineSupported } from '../lib/offline';
import { filteredListId } from '../lib/playbackModes';
import { hasAnyPerm } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, goBack, navigate } from '../lib/router';
import { useSession } from '../lib/session';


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

export function LibraryPage() {
  const { me } = useSession();
  const canFiles = hasAnyPerm(me, 'manage_files', 'delete_files');
  const lists = useHubQuery({ queryKey: qk.library.playlists(), queryFn: (s) => api.playlists(s), keep: 'playlists' });
  const sels = useHubQuery({ queryKey: qk.library.selections(), queryFn: (s) => api.tagSelections(s), keep: 'selections' });
  const albums = useAlbumLinks();

  return (
    <div className="hm-collection pt-safe pb-4">
      <PageBar className="flex min-h-16 items-center py-2 @[44rem]:min-h-20">
        <h1 className="hm-page-title flex-1">Библиотека</h1>
        <CreatePlaylist />
        <IconButton
          icon="search"
          size={22}
          label="Поиск по библиотеке"
          onClick={() => {
            primeMobileSearchFocus();
            navigate('/library/search');
          }}
        />
      </PageBar>
      <div className="flex flex-col gap-(--section-gap)">
        <nav aria-label="Каталог медиатеки" className="flex flex-wrap gap-2">
          <Chip size="lg" icon="disc" to="/lib/albums">Все альбомы</Chip>
          <Chip size="lg" icon="mic" to="/artists">Исполнители</Chip>
          <Chip size="lg" icon="folder" to="/files">{canFiles ? 'Все файлы' : 'Мои файлы'}</Chip>
          {offlineSupported() && <Chip size="lg" icon="hardDrive" to="/offline">Офлайн</Chip>}
          <Chip size="lg" icon="history" to="/history">История</Chip>
        </nav>
        {!!albums.length && (
          <MusicShelf title={<Link to="/liked/albums" className="inline-flex items-center gap-1">Любимые альбомы <Icon name="chevron" size={17} /></Link>} storageKey="library:favorites">
            {albums.map((a) => <ShelfAlbum key={a.to} {...a} />)}
          </MusicShelf>
        )}
        <section aria-label="Плейлисты">
          <Link to="/playlists" className="hm-section-name flex min-h-11 items-center justify-between">Плейлисты <span className="text-sm font-medium text-muted">Все ›</span></Link>
          <LibraryList kind="playlist" lists={lists.data} pinnedOnly />
          {lists.error && !lists.data && <ErrorState text={lists.error} onRetry={() => lists.reload()} />}
        </section>

        <LibraryList kind="album" pinnedOnly />
        <section aria-label="Подборки по тегам">
          <h2 className="hm-section-name mb-3">Подборки по тегам</h2>
          <div className="flex flex-wrap gap-2">
            {(sels.data ?? []).map((x) => (
              <Chip key={x.id} size="lg" icon="filter" iconClass="text-accent" to={'/selection/' + x.id} className="max-w-64">{x.name}</Chip>
            ))}
            <Chip size="lg" icon="tag" to="/tags">Все теги</Chip>
          </div>
        </section>
      </div>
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
