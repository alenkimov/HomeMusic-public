import { DownloadedPlaylist } from './Offline';
import { createIndexedPlaylist } from '../lib/playlistQueries';
import { usePinDrag } from '../lib/usePinDrag';
import { mediaMenuProps } from '../lib/mediaMenu';
import type { TrackOut } from '../api/types';
import { playAll } from './catalog';
import { type FormEvent, useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { api } from '../api/client';
import type { AlbumOut, NdAlbumOut, NdLikedOut, PlaylistOut, PlaylistPageOut } from '../api/types';
import { readLast } from '../lib/lastStore';
import { keptListTracks } from '../lib/offline';
import { hubReachable } from '../lib/reach';
import { useAlbumLinks } from '../lib/favoriteAlbums';
import { tracksWord } from '../lib/format';
import type { MarkTarget } from '../lib/libraryMarks';
import { openPlaylistMenu, playlistMenuProps } from '../lib/playlistMenu';
import { useSession } from '../lib/session';
import { Link, matchPath, navigate, useRoute } from '../lib/router';
import { useMarkActions } from './LibraryMarks';
import { Icon } from './Icon';
import { Button, Cover, cx, IconButton, PlayingBars, Sheet } from './ui';
import { toggle, useListen } from '../lib/listen';
import { menuAtButton } from './ContextMenu';
import { attempt } from '../lib/ui';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { queryClient } from '../lib/queryClient';
import { useLikedCount } from '../lib/stars';
import { albumListId, likedListId, ndAlbumListId, playlistListId, selectionListId } from '../lib/playbackModes';
import type { TagSelection } from '../lib/tags';
import { withAlbumCover } from '../lib/albumTracks';
import { needsTrackFile } from '../lib/findFile';

const changes = new EventTarget();
function subscribe(fn: () => void) {
  changes.addEventListener('visit', fn);
  return () => changes.removeEventListener('visit', fn);
}
function recent(raw: string | null): string[] {
  try {
    const data = JSON.parse(raw || '[]');
    return Array.isArray(data) ? data : [];
  } catch { return []; }
}
function visit(key: string, path: string) {
  try {
    const paths = recent(localStorage.getItem(key));
    if (paths[0] === path) return;
    localStorage.setItem(key, JSON.stringify([path, ...paths.filter((p) => p !== path)].slice(0, 500)));
    changes.dispatchEvent(new Event('visit'));
  } catch { /* Storage is optional. */ }
}

export function LibraryVisits() {
  const { me } = useSession();
  const { path } = useRoute();
  useEffect(() => {
    if (/^\/(playlist\/|(?:lib\/)?album\/|spotify\/playlist\/|auto\/|mix(?:\/|$)|discoveries$)/.test(path))
      visit('library:visits:' + me.id, path);
  }, [path, me.id]);
  return null;
}

// The history may still point to the provider address after the album opened at /album/:releaseId.
function albumAddress(path: string) {
  const ref = matchPath('/album/:ref', path)?.ref;
  const nd = matchPath('/lib/album/:id', path)?.id;
  const key = ref ? qk.source('album:' + ref, 0) : nd ? qk.library.ndAlbum(nd) : null;
  const release = key && queryClient.getQueryData<{ release_id?: number }>(key)?.release_id;
  return release ? '/album/' + release : path;
}

function albumPlayLoader(path: string, visitKey: string) {
  const ref = matchPath('/album/:ref', path)?.ref;
  if (ref) {
    return async () => {
      visit(visitKey, path);
      let cached = queryClient.getQueryData<AlbumOut>(qk.source('album:' + ref, 0));
      if (!cached && !hubReachable()) {
        cached = (await readLast('album:' + ref)) as AlbumOut | undefined;
      }
      const album: AlbumOut = cached ?? await queryClient.ensureQueryData<AlbumOut>({
        queryKey: qk.source('album:' + ref, 0),
        queryFn: ({ signal }) => api.album(ref, signal),
        revalidateIfStale: true,
      });
      const all = withAlbumCover(album.tracks, album.cover_url);
      const main = all.filter((t) => !t.album_bonus);
      const playableMain = main.filter((t) => !needsTrackFile(t));
      const tracks = playableMain.length ? playableMain : all.filter((t) => !needsTrackFile(t));
      return { tracks, context: 'album', listId: albumListId(album.ref, album.release_id) };
    };
  }
  const ndId = matchPath('/lib/album/:id', path)?.id;
  if (ndId) {
    return async () => {
      visit(visitKey, path);
      let cached = queryClient.getQueryData<NdAlbumOut>(qk.library.ndAlbum(ndId));
      if (!cached && !hubReachable()) {
        cached = (await readLast('nd-album:' + ndId)) as NdAlbumOut | undefined;
      }
      const album: NdAlbumOut = cached ?? await queryClient.ensureQueryData<NdAlbumOut>({
        queryKey: qk.library.ndAlbum(ndId),
        queryFn: ({ signal }) => api.ndAlbum(ndId, signal),
        revalidateIfStale: true,
      });
      const tracks = withAlbumCover(album.tracks, album.cover_url);
      return {
        tracks,
        context: 'album',
        listId: album.release_id ? albumListId(String(album.release_id), album.release_id) : ndAlbumListId(ndId),
      };
    };
  }
  return null;
}

type Row = MarkTarget & { playlist?: PlaylistOut; pinned?: boolean };

function RowDetails({ row }: { row: Row }) {
  const fixed = row.path === '/liked';
  const p = row.playlist;
  const count = p && p.song_count + (p.pending_count ?? 0);
  return <span className="flex items-center gap-1 text-xs text-muted">
    {fixed ? <span role="img" aria-label="Всегда закреплено" title="Всегда закреплено" className="shrink-0 text-muted">
      <Icon name="pin" size={13} filled />
    </span> : row.pinned && <Icon name="pin" size={13} filled className="shrink-0 text-accent" />}
    {row.kind === 'playlist' && <DownloadedPlaylist path={row.path} count={count} />}
    {fixed ? <LikedCount /> : <span className="truncate">{count != null ? tracksWord(count) : row.artist}</span>}
  </span>;
}

function LikedCount() {
  const count = useLikedCount();
  return count == null ? null : <span className="truncate">{tracksWord(count)}</span>;
}

const likedRow: Row = { kind: 'playlist', path: '/liked', title: 'Любимое' };

function rowListId(row: Row): string | null {
  if (row.path === '/liked') return likedListId();
  if (row.playlist) return playlistListId(row.playlist.id);
  const ref = matchPath('/album/:ref', row.path)?.ref;
  if (ref) return albumListId(ref);
  const nd = matchPath('/lib/album/:id', row.path)?.id;
  if (nd) return ndAlbumListId(nd);
  return null;
}

function matchesPlayback(activeListId: string | null, activePage: string, listId: string | null | undefined, page: string) {
  if (!activeListId && !activePage) return false;
  if (listId && activeListId === listId) return true;
  if (activePage === page) return true;
  return (page.startsWith('/album/') || page.startsWith('/lib/album/')) && !!activePage && albumAddress(activePage) === albumAddress(page);
}

// Outside the sortable list so the fixed row never enters pin limits or drag offsets.
function LikedPlaylist({ compact, active }: { compact?: boolean; active: boolean }) {
  const activeListId = useListen((s) => (s.track ? s.listId : null));
  const activePage = useListen((s) => (s.track ? s.page : ''));
  const playingPhase = useListen((s) => s.phase === 'playing');
  const current = matchesPlayback(activeListId, activePage, likedListId(), '/liked');
  return <div {...mediaMenuProps(likedRow)} className={cx('group relative flex select-none items-center rounded-lg text-sm transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11]',
    compact ? 'h-[52px]' : 'h-[60px]', active && 'bg-fg/[0.08]')}>
    <Link draggable={false} to="/liked" aria-current={active ? 'page' : undefined}
      className="flex min-w-0 flex-1 cursor-default items-center gap-3 self-stretch px-3">
      <span data-menu-cover className={cx('grid shrink-0 place-items-center rounded-md bg-accent/15 text-accent', compact ? 'size-9' : 'size-11')}>
        <Icon name="heart" size={compact ? 18 : 22} filled />
      </span>
      <span className="min-w-0 flex-1">
        <span className="flex min-w-0 items-center gap-1.5">
          {current && <PlayingBars on={playingPhase} />}
          <span data-menu-title className={cx('min-w-0 truncate font-medium', current && 'text-accent')}>Любимое</span>
        </span>
        <RowDetails row={likedRow} />
      </span>
    </Link>
    {compact && <PlayOver name="Любимое" context="liked" listId={likedListId()} page="/liked"
      load={async () => {
        if (!hubReachable()) {
          const cached = queryClient.getQueryData<NdLikedOut>(qk.library.liked())?.songs
            ?? ((await readLast('liked')) as NdLikedOut | undefined)?.songs;
          const local = keptListTracks('liked');
          if (local.length) return local;
          if (cached?.length) return cached;
        }
        return (await queryClient.ensureQueryData({ queryKey: qk.library.liked(), queryFn: ({ signal }) => api.ndLiked(signal), revalidateIfStale: true })).songs;
      }} />}
  </div>;
}

function useOrderedLibraryRows({
  kind,
  lists,
  compact,
  pinnedOnly,
}: {
  kind: Row['kind'];
  lists?: PlaylistOut[];
  compact?: boolean;
  pinnedOnly?: boolean;
}) {
  const { marks, reorder } = useMarkActions();
  const { me } = useSession();
  const visitKey = 'library:visits:' + me.id;
  const albums = useAlbumLinks();
  const places = useHubQuery({
    queryKey: qk.library.recent(),
    queryFn: (s) => api.recentPlaces(s),
    keep: 'home-recent',
    enabled: kind === 'album' && !!compact && !albums.length,
  });
  const history = useSyncExternalStore(subscribe, () => {
    try { return localStorage.getItem(visitKey); } catch { return null; }
  });
  const rank = useMemo(() => {
    const order = new Map<string, number>();
    for (const p of recent(history)) order.set(p, order.size);
    for (const p of places.data ?? []) if (!order.has(p.to)) order.set(p.to, order.size);
    return order;
  }, [history, places.data]);
  const rows = new Map<string, Row>();
  const group = marks.filter((m) => m.kind === kind);
  for (const m of group) rows.set(m.path, m);
  if (kind === 'playlist') {
    for (const p of lists ?? []) {
      const path = '/playlist/' + p.id;
      rows.set(path, { ...rows.get(path), path, kind, playlist: p, title: p.name, cover: p.cover_url });
    }
  } else {
    if (compact && !albums.length) for (const a of places.data ?? []) {
      if (!/^\/(lib\/)?album\//.test(a.to)) continue;
      const path = albumAddress(a.to);
      if (!rows.has(path) && !rows.has(a.to))
        rows.set(path, { path, title: a.title, cover: a.cover_url, kind });
    }
    const pinnedByAddress = new Map(group.map((m) => [albumAddress(m.path), m.path]));
    for (const a of albums) {
      const path = pinnedByAddress.get(albumAddress(a.to)) ?? a.to;
      rows.set(path, { ...rows.get(path), path, kind, title: a.title, artist: a.artist, cover: a.cover });
    }
  }
  const pins = group.filter((m) => m.pinned).map((m) => m.path);
  const rest = pinnedOnly ? [] : [...rows.values()].filter((m) => !m.pinned)
    .sort((a, b) => (rank.get(a.path) ?? Infinity) - (rank.get(b.path) ?? Infinity));
  const ordered = [...pins.map((p) => rows.get(p)!), ...rest];
  return { ordered, rows, pins, reorder, visitKey };
}

export function LibraryList({ kind, lists, compact, pinnedOnly }: {
  kind: Row['kind']; lists?: PlaylistOut[]; compact?: boolean; pinnedOnly?: boolean;
}) {
  const { path } = useRoute();
  const activeListId = useListen((s) => (s.track ? s.listId : null));
  const activePage = useListen((s) => (s.track ? s.page : ''));
  const playingPhase = useListen((s) => s.phase === 'playing');
  const { ordered, rows, pins, reorder, visitKey } = useOrderedLibraryRows({ kind, lists, compact, pinnedOnly });
  const move = (from: number, to: number) => {
    if (from < 0 || from === to || to < 0 || to >= pins.length) return;
    const paths = [...pins];
    paths.splice(to, 0, ...paths.splice(from, 1));
    reorder({ kind, previous: pins, paths });
  };
  const height = compact ? 52 : 60;
  const { drag, handlers } = usePinDrag(pins, height, move);
  const albumSection = kind === 'album' && pinnedOnly;
  if (albumSection && !pins.length) return null;
  const from = drag ? pins.indexOf(drag.path) : -1;
  return <div>
    {kind === 'playlist' && <LikedPlaylist compact={compact} active={path === '/liked'} />}
    {!rows.size && !compact && !pinnedOnly && lists && kind === 'playlist' &&
      <p className="p-4 text-sm text-muted">Здесь появятся созданные и любимые плейлисты.</p>}
    {albumSection && <h2 className="hm-section-name mb-3">Закреплённые альбомы</h2>}
    <div {...handlers}>
    {ordered.map((row, i) => {
      const p = row.playlist;
      const active = path === row.path;
      const listId = rowListId(row);
      const current = matchesPlayback(activeListId, activePage, listId, row.path);
      const offset = !drag || from < 0 ? 0 : i === from ? drag.dy :
        i > from && i <= drag.to ? -height : i < from && i >= drag.to ? height : 0;
      const movable = row.pinned && pins.length > 1;
      const body = <>
        <span data-menu-cover className={cx('shrink-0', movable && 'touch-none')}>
          <Cover src={row.cover || null} size={compact ? 36 : 44} icon={kind === 'album' ? 'disc' : 'playlist'} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex min-w-0 items-center gap-1.5">
            {current && <PlayingBars on={playingPhase} />}
            <span data-menu-title className={cx('min-w-0 truncate font-medium', current && 'text-accent')}>{row.title}</span>
          </span>
          <RowDetails row={row} />
        </span>
      </>;
      return <div key={row.path} {...(p ? playlistMenuProps(p) : mediaMenuProps(row))}
        data-pin-index={movable ? i : undefined}
        style={{ height, transform: offset ? `translateY(${offset}px)${i === from ? ' scale(1.015)' : ''}` : i === from ? 'scale(1.015)' : undefined }}
        className={cx('group relative flex select-none items-center rounded-lg text-sm transition-colors duration-150',
          drag ? 'cursor-grabbing [&_*]:cursor-grabbing' : 'cursor-default [&_*]:cursor-default',
          drag && i !== from && 'motion-safe:transition-transform',
          i === from ? 'z-10 bg-raised shadow-xl ring-1 ring-fg/15' : 'hover:bg-fg/[0.06] active:bg-fg/[0.11]', active && 'bg-fg/[0.08]')}>
        <Link draggable={false} to={row.path} aria-current={active ? 'page' : undefined}
          className="flex min-w-0 flex-1 items-center gap-3 self-stretch px-3"
          title={movable ? row.title + ' · Перетащите или используйте Alt + ↑ ↓' : row.title}
          aria-keyshortcuts={movable ? 'Alt+ArrowUp Alt+ArrowDown' : undefined}
          onKeyDown={(e) => {
            if (!movable || !e.altKey || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
            e.preventDefault();
            e.stopPropagation();
            move(i, i + (e.key === 'ArrowUp' ? -1 : 1));
          }}>{body}</Link>
          {p && !compact && <IconButton icon="more" size={20} label={'Меню ' + row.title} onClick={(e) => openPlaylistMenu(p, menuAtButton(e.currentTarget))} />}
          {compact && p && p.song_count > 0 && <PlayOver name={p.name} context="playlist" listId={listId} page={row.path}
            load={async () => {
              visit(visitKey, row.path);
              if (!hubReachable()) {
                const local = keptListTracks(`playlist:${p.id}`);
                if (local.length) return local;
                const cached = queryClient.getQueryData<PlaylistPageOut>(qk.library.playlist(p.id))?.tracks
                  ?? ((await readLast(`playlist:${p.id}`)) as PlaylistPageOut | undefined)?.tracks;
                if (cached?.length) return cached;
              }
              return (await queryClient.ensureQueryData({ queryKey: qk.library.playlist(p.id), queryFn: ({ signal }) => api.playlist(p.id, signal), revalidateIfStale: true })).tracks;
            }} />}
          {compact && kind === 'album' && (() => {
            const load = albumPlayLoader(row.path, visitKey);
            return load ? <PlayOver name={row.title} context="album" listId={listId} page={row.path} load={load} /> : null;
          })()}
      </div>;
    })}
    </div>
  </div>;
}

export function CollapsedLibraryRail({
  lists,
  selections,
}: {
  lists?: PlaylistOut[];
  selections?: TagSelection[];
}) {
  const { path } = useRoute();
  const activeListId = useListen((s) => (s.track ? s.listId : null));
  const activePage = useListen((s) => (s.track ? s.page : ''));
  const playlistRows = useOrderedLibraryRows({ kind: 'playlist', lists, compact: true }).ordered;
  const albumRows = useOrderedLibraryRows({ kind: 'album', compact: true }).ordered;

  const tileCls = (active: boolean) =>
    cx(
      'relative flex size-12 shrink-0 items-center justify-center rounded-lg transition-colors duration-150',
      active ? 'bg-fg/[0.12] ring-1 ring-white/15' : 'hover:bg-fg/[0.08] active:bg-fg/[0.12]',
    );

  const likedCurrent = matchesPlayback(activeListId, activePage, likedListId(), '/liked');

  return (
    <>
      <Link
        {...mediaMenuProps(likedRow)}
        draggable={false}
        to="/liked"
        title="Любимое"
        aria-label="Любимое"
        aria-current={path === '/liked' ? 'page' : undefined}
        className={tileCls(path === '/liked')}
      >
        <span data-menu-cover className="grid size-11 place-items-center rounded-md bg-accent/15 text-accent">
          <Icon name="heart" size={20} filled />
        </span>
        {likedCurrent && (
          <span className="absolute bottom-1 right-1 size-2 rounded-full bg-accent ring-2 ring-[#121212]" aria-hidden="true" />
        )}
      </Link>
      {playlistRows.map((row) => {
        const p = row.playlist;
        const active = path === row.path;
        const current = matchesPlayback(activeListId, activePage, rowListId(row), row.path);
        return (
          <Link
            key={row.path}
            {...(p ? playlistMenuProps(p) : mediaMenuProps(row))}
            draggable={false}
            to={row.path}
            title={row.title}
            aria-label={row.title}
            aria-current={active ? 'page' : undefined}
            className={tileCls(active)}
          >
            <span data-menu-cover className="shrink-0">
              <Cover src={row.cover || null} size={44} icon="playlist" />
            </span>
            {current && (
              <span className="absolute bottom-1 right-1 size-2 rounded-full bg-accent ring-2 ring-[#121212]" aria-hidden="true" />
            )}
          </Link>
        );
      })}
      {albumRows.map((row) => {
        const active = path === row.path;
        const current = matchesPlayback(activeListId, activePage, rowListId(row), row.path);
        return (
          <Link
            key={row.path}
            {...mediaMenuProps(row)}
            draggable={false}
            to={row.path}
            title={row.title}
            aria-label={row.title}
            aria-current={active ? 'page' : undefined}
            className={tileCls(active)}
          >
            <span data-menu-cover className="shrink-0">
              <Cover src={row.cover || null} size={44} icon="disc" />
            </span>
            {current && (
              <span className="absolute bottom-1 right-1 size-2 rounded-full bg-accent ring-2 ring-[#121212]" aria-hidden="true" />
            )}
          </Link>
        );
      })}
      {(selections ?? []).map((x) => {
        const to = `/selection/${x.id}`;
        const active = path === to;
        const selId = selectionListId(String(x.id));
        const current = (Boolean(selId) && activeListId === selId) || activePage === to;
        return (
          <Link
            key={x.id}
            draggable={false}
            to={to}
            title={x.name}
            aria-label={x.name}
            aria-current={active ? 'page' : undefined}
            className={tileCls(active)}
          >
            <span className="flex size-11 items-center justify-center rounded-md bg-raised text-accent">
              <Icon name="filter" size={18} />
            </span>
            {current && (
              <span className="absolute bottom-1 right-1 size-2 rounded-full bg-accent ring-2 ring-[#121212]" aria-hidden="true" />
            )}
          </Link>
        );
      })}
    </>
  );
}

/** ▶/⏸ over a list's picture while the pointer is on its row: plays the list, or pauses/resumes if it is already playing. */
export function PlayOver({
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
  load: () => Promise<readonly TrackOut[] | { tracks: readonly TrackOut[]; context?: string; listId?: string | null }>;
}) {
  const [busy, setBusy] = useState(false);
  const current = useListen((s) => matchesPlayback(s.track ? s.listId : null, s.track ? s.page : '', listId, page));
  const playing = useListen((s) =>
    matchesPlayback(s.track ? s.listId : null, s.track ? s.page : '', listId, page) &&
    (s.phase === 'playing' || s.phase === 'loading' || s.phase === 'resolving'),
  );
  const play = async () => {
    if (current) {
      toggle();
      return;
    }
    if (busy) return;
    setBusy(true);
    const res = await attempt(load);
    setBusy(false);
    if (!res) return;
    const tracks = 'tracks' in res ? res.tracks : res;
    const ctx = 'tracks' in res ? (res.context ?? context) : context;
    const id = 'tracks' in res && 'listId' in res ? res.listId : listId;
    if (tracks.length) playAll(tracks, { context: ctx, listId: id, page });
  };
  const label = playing ? `Пауза: ${name}` : current ? `Продолжить: ${name}` : `Слушать: ${name}`;
  return (
    <button
      type="button"
      data-menu-cover onClick={() => void play()}
      aria-label={label}
      title={label}
      className={cx('group/play absolute left-3 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-md bg-black/60 text-white transition-[opacity,background-color] duration-150 hover:bg-black/75 focus-visible:opacity-100', busy ? 'opacity-100' : 'opacity-0 group-hover:opacity-100')}
    >
      <Icon name={playing ? 'pause' : 'play'} size={20} filled className="transition-transform duration-150 group-active/play:scale-90" />
    </button>
  );
}

export function CreatePlaylist({ compact, buttonClassName }: { compact?: boolean; buttonClassName?: string } = {}) {
  const [open, show] = useState(false);
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const create = async (e: FormEvent) => {
    e.preventDefault();
    if (busy || !name.trim()) return;
    setBusy(true);
    const p = await attempt(() => createIndexedPlaylist(name.trim()), 'Плейлист создан');
    setBusy(false);
    if (p) {
      show(false);
      navigate('/playlist/' + p.id);
      setName('');
    }
  };

  return <>
    <IconButton icon="plus" size={compact ? 19 : 22} label="Создать плейлист" onClick={() => show(true)} className={buttonClassName ?? (compact ? '!h-8 !w-8 text-muted hover:text-fg' : undefined)} />
    {open && <Sheet open title="Новый плейлист" onClose={() => show(false)}>
      <form onSubmit={create} className="flex flex-col gap-4">
        <input autoFocus className="input flex-1" placeholder="Название нового плейлиста" aria-label="Название нового плейлиста" value={name} onChange={(e) => setName(e.target.value)} />
        <Button type="submit" variant="primary" icon="plus" busy={busy} disabled={!name.trim()}>
          Создать
        </Button>
      </form>
    </Sheet>}
  </>;
}
