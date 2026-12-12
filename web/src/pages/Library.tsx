import { useFavoriteAlbums, useLikedCount } from '../lib/stars';
import { MusicShelf, ShelfAlbum } from '../components/MusicShelf';
import { Chip } from '../components/Chip';
import { useEffect, useRef, useState, useMemo } from 'react';
import { useFollowedCount, useUnseenReleases } from '../lib/releases';
import { api } from '../api/client';
import { ForYouTiles } from '../components/ForYouTiles';
import { Icon, type IconName } from '../components/Icon';
import { ArtistBubble, TrackRow, TrackTableHeader } from '../components/catalog';
import { TrackTable } from '../components/TrackTable';
import { Empty, ErrorState, IconButton, PageBar, PageHeader, SectionTitle, SkeletonRows } from '../components/ui';

import { plural, tracksWord } from '../lib/format';
import { useDebounced } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { PlaylistRow, playlistLook } from '../components/Playlist';
import { useSession } from '../lib/session';
import { openPlaylistMenu } from '../lib/playlistMenu';
import { Link, navigate } from '../lib/router';

const byName = new Intl.Collator('ru', { numeric: true, sensitivity: 'base' });

export function LibraryPage() {
  const lists = useHubQuery({ queryKey: qk.library.playlists(), queryFn: (s) => api.playlists(s), keep: 'playlists' });
  const { me } = useSession();
  const likedCount = useLikedCount();
  const sels = useHubQuery({ queryKey: qk.library.selections(), queryFn: (s) => api.tagSelections(s), keep: 'selections' });
  const favorites = useFavoriteAlbums();
  const albums = favorites.map((t) => {
    return {
      title: String(t.data?.title || 'Альбом'),
      artist: String(t.data?.artist || ''),
      cover: String(t.data?.cover_url || ''),
      to: t.ref ? '/album/' + encodeURIComponent(t.ref) : '/lib/album/' + encodeURIComponent(t.ndId ?? ''),
    };
  });
  const followed = useFollowedCount();
  const fresh = useUnseenReleases();

  const [alphabetical, setAlphabetical] = useState(false);
  const playlists = useMemo(() => {
    const all = lists.data ?? [];
    return alphabetical ? [...all].sort((a, b) => byName.compare(a.name, b.name)) : all;
  }, [alphabetical, lists.data]);

  return (
    <div className="hm-collection pt-safe pb-4">
      <PageBar className="flex min-h-16 items-center py-2 @[44rem]:min-h-20">
        <h1 className="hm-page-title flex-1">Библиотека</h1>
        <IconButton icon="search" size={22} label="Поиск по библиотеке" onClick={() => navigate('/library/search')} />
        <IconButton icon="plus" size={25} label="Создать плейлист" onClick={() => navigate('/playlists')} />
      </PageBar>
      <div className="flex flex-col gap-(--section-gap)">
        <nav aria-label="Медиатека" className="flex flex-col gap-2 @[56rem]:flex-row @[56rem]:items-center @[56rem]:gap-6">
          <div className="grid flex-1 grid-cols-2 gap-2">
            <Shortcut to="/liked" icon="heart" title="Любимое" note={likedCount != null ? tracksWord(likedCount) : 'Любимые треки'} />
            <Shortcut to="/subscriptions" icon="bell" title="Релизы" fresh={!!fresh}
              note={fresh ? 'Новых ' + fresh : followed ? followed + ' ' + plural(followed, ['исполнитель', 'исполнителя', 'исполнителей']) : 'Подписки'} />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-x-3 text-sm font-medium text-muted @[26rem]:justify-start @[26rem]:gap-x-6">
            <Link to="/lib/albums" aria-label="Все альбомы" className="flex min-h-11 items-center gap-2 hover:text-fg"><Icon name="disc" size={18} className="hidden @[26rem]:block" />Альбомы</Link>
            <Link to="/artists" className="flex min-h-11 items-center gap-2 hover:text-fg"><Icon name="user" size={18} className="hidden @[26rem]:block" />Исполнители</Link>
            <Link to="/offline" className="flex min-h-11 items-center gap-2 hover:text-fg"><Icon name="download" size={18} className="hidden @[26rem]:block" />Офлайн</Link>
          </div>
        </nav>

        {!!albums.length && (
          <section aria-label="Любимые альбомы">
            <MusicShelf title="Любимые альбомы" storageKey="library:favorites">
              {albums.map((a) => <ShelfAlbum key={a.to} {...a} />)}
            </MusicShelf>
          </section>
        )}

        <section aria-label="Плейлисты">
          <div className="flex min-h-11 items-center justify-between gap-2">
            <h2 className="hm-section-name">Плейлисты</h2>
            {playlists.length > 1 && <button className="min-h-11 text-sm text-muted hover:text-fg" type="button"
              aria-pressed={alphabetical} onClick={() => setAlphabetical(!alphabetical)}>
              {alphabetical ? 'По умолчанию' : 'По алфавиту'}
            </button>}
          </div>
          <ul className="grid gap-x-6 @[44rem]:grid-cols-2 @[75rem]:grid-cols-3 @[105rem]:grid-cols-4">
            {playlists.map((p) => (
              <li key={p.id} className="min-w-0">
                <PlaylistRow playlist={playlistLook(p)}
                  sub={p.owners?.length === 1 && p.owners[0].name === me.username ? tracksWord(p.song_count + (p.pending_count ?? 0)) : undefined}
                  onMenu={(at) => openPlaylistMenu(p, at)} className="rounded-lg !px-0 hover:bg-surface" />
              </li>
            ))}
          </ul>
          {lists.loading && !lists.data ? <SkeletonRows n={3} /> : lists.error && !lists.data ? <ErrorState text={lists.error} onRetry={() => lists.reload()} />
            : !playlists.length && <Link to="/playlists" className="inline-flex min-h-11 items-center text-accent">Создать первый плейлист</Link>}
        </section>

        <section aria-label="Для вас">
          <h2 className="hm-section-name mb-3">Для вас</h2>
          <ForYouTiles />
        </section>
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

function Shortcut({ to, title, note, icon, fresh }: { to: string; title: string; note: string; icon: IconName; fresh?: boolean }) {
  return (
    <Link to={to} className="flex min-h-16 items-center gap-2 rounded-lg bg-surface px-2 hover:bg-raised @[25rem]:gap-3 @[25rem]:px-4">
      <Icon name={icon} filled={icon === 'heart'} className="shrink-0 text-accent" size={22} />
      <span className="min-w-0">
        <span className="block text-[15px] font-semibold">{title}</span>
        <span className={fresh ? 'block truncate text-[13px] text-accent' : 'block truncate text-[13px] text-muted'}>{note}</span>
      </span>
    </Link>
  );
}

/** The search of «Библиотека» (`/library/search`): through what the listener keeps and nothing else — the artists
 * they follow and the tracks of their playlists and «Любимое» (`/api/search/mine`). No releases: a release is not
 * kept as such. The field has the cursor at once: the page is opened to type. */
export function LibrarySearchPage() {
  const [q, setQ] = useState('');
  const dq = useDebounced(q.trim(), 100);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => input.current?.focus(), []);
  const res = useHubQuery({
    queryKey: qk.search.mine(dq),
    queryFn: (s) => api.searchMine(dq, s),
    enabled: !!dq,
  });
  const d = dq ? res.data : null;
  const tracks = d?.tracks ?? [];
  return (
    <div className="pb-4">
      <PageHeader title="Поиск по библиотеке" back="/library" toolbar={
        <div className="px-4 pb-2 lg:px-6">
          <input ref={input} className="input" type="search" placeholder="Трек из плейлистов или исполнитель" aria-label="Поиск по библиотеке" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
      } />
      {!dq ? (
        <p className="px-4 py-8 text-center text-sm text-muted lg:px-6">Ищет среди треков ваших плейлистов и «Любимого» и среди исполнителей, на которых вы подписаны.</p>
      ) : res.loading && !d ? (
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
                <SectionTitle>Исполнители</SectionTitle>
                <div className="no-scrollbar flex gap-3 overflow-x-auto px-4 pb-1">
                  {d.artists.map((a) => (
                    <ArtistBubble key={a.ref} artist={a} />
                  ))}
                </div>
              </section>
            )}
            {tracks.length > 0 && (
              <section aria-label="Треки">
                <SectionTitle>Треки</SectionTitle>
                <TrackTable tracks={tracks} numbered album>
                  <TrackTableHeader numbered album />
                  {tracks.map((t, i) => (
                    <TrackRow key={`${t.ref}:${i}`} track={t} showAlbum queue={tracks.filter((x) => !x.unknown)} rows={tracks} index={i + 1} />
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
