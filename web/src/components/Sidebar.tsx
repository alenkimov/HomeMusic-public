import { FavoritePlaylistLinks, PinnedShelf, useLibraryLinks } from './LibraryMarks';
import { PlaylistPositions } from './PlaylistOrder';
import { useLikedCount } from '../lib/stars';
import { queryClient } from '../lib/queryClient';
import { Fragment, useState } from 'react';
import { useAlbumLinks } from '../lib/favoriteAlbums';
import { likedListId, playlistListId } from '../lib/playbackModes';
import { playlistMenuProps } from '../lib/playlistMenu';
import { api } from '../api/client';
import type { TrackOut } from '../api/types';
import { tracksWord } from '../lib/format';
import { useActiveDownloads } from '../lib/activeDownloads';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useUnseenReleases } from '../lib/releases';
import { attempt } from '../lib/ui';
import { playAll } from './catalog';
import { Link, enc, useRoute } from '../lib/router';
import { Icon, type IconName } from './Icon';
import type { Tab } from './TabBar';
import { Cover, cx } from './ui';

const NAV: Array<{ id: Tab; to: string; label: string; icon: IconName }> = [
  { id: 'home', to: '/home', label: 'Главная', icon: 'home' },
  { id: 'search', to: '/search', label: 'Поиск', icon: 'search' },
  { id: 'more', to: '/more', label: 'Меню', icon: 'menu' },
];

export function Sidebar({ active, last }: { active: Tab | null; last: Partial<Record<Tab, string>> }) {
  const route = useRoute();
  const activeDownloads = useActiveDownloads();
  const [editing, setEditing] = useState(false);
  const lists = useHubQuery({
    queryKey: qk.library.playlists(),
    queryFn: (s) => api.playlists(s),
    keep: 'playlists',
  });
  const { pins, liked } = useLibraryLinks(lists.data);
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const filtered = favoritesOnly && liked.length > 0;

  const albums = useAlbumLinks();
  const recent = useHubQuery({
    queryKey: qk.library.recent(), queryFn: (s) => api.recentPlaces(s), keep: 'home-recent',
    enabled: !albums.length,
  });
  const links = albums.length ? albums : (recent.data ?? [])
    .filter((p) => /^\/(lib\/)?album\//.test(p.to))
    .map((p) => ({ to: p.to, title: p.title, artist: '', cover: p.cover_url }));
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
        <Link to="/playlists" aria-label="Плейлисты" title="Плейлисты" className={cx(item, 'min-[1100px]:hidden', at('/playlists') ? 'text-accent' : 'text-muted')}><Icon name="playlist" size={20} /></Link>
      </nav>
      <div className="flex min-h-0 flex-1 flex-col rounded-2xl bg-surface">
      <PinnedShelf pins={pins} compact />
      <div className="flex items-center gap-1 px-3 pb-1 pt-3 text-xs text-dim">
        {/* the page of playlists: all of them, and a new one is made there */}
        <Link to="/playlists" className="flex h-7 flex-1 items-center font-semibold uppercase tracking-wide hover:text-fg">Плейлисты</Link>
        {!!liked.length && !editing && <button aria-pressed={filtered} aria-label="Любимые плейлисты" title="Любимые плейлисты"
          className={cx('grid size-8 shrink-0 place-items-center', filtered ? 'text-accent' : 'hover:text-fg')} onClick={() => setFavoritesOnly(!filtered)}>
          <Icon name="heart" size={16} filled={filtered} />
        </button>}
        {!editing && !filtered && (lists.data?.length ?? 0) > 1 && <button onClick={() => setEditing(true)} className="grid size-9 place-items-center hover:text-fg" title="Изменить порядок плейлистов" aria-label="Изменить порядок плейлистов"><Icon name="grip" size={18} /></button>}
        <Link to="/library/search" className="grid size-9 place-items-center hover:text-fg" title="Поиск по библиотеке" aria-label="Поиск по библиотеке"><Icon name="search" size={17} /></Link>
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
        {filtered ? <FavoritePlaylistLinks rows={liked} /> : editing ? <PlaylistPositions nested lists={lists} close={() => setEditing(false)} /> : (lists.data ?? []).map((p) => {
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
        {!filtered && lists.data && !lists.data.length && <p className="px-3 py-2 text-xs text-dim">Плейлистов пока нет</p>}
        {!!links.length && <>
          <h2 className="px-3 pb-1 pt-4 text-xs font-semibold uppercase tracking-wide text-dim">{albums.length ? 'Любимые альбомы' : 'Недавние альбомы'}</h2>
          {links.map((a) => (
            <Link key={a.to} to={a.to} aria-current={at(a.to) ? 'page' : undefined} className={cx(item, 'py-1.5', at(a.to) ? 'bg-fg/10 text-accent' : 'hover:bg-fg/5')}>
              <Cover src={a.cover} size={36} icon="disc" />
              <span className="min-w-0">
                <span className="block truncate">{a.title}</span>
                {a.artist && <span className="block truncate text-xs text-muted">{a.artist}</span>}
              </span>
            </Link>
          ))}
        </>}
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
