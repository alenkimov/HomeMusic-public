import { edgeSpeed } from '../lib/playlistOrder';
import { mediaMenuProps } from '../lib/mediaMenu';
import type { TrackOut } from '../api/types';
import { playAll } from './catalog';
import { type FormEvent, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { api } from '../api/client';
import type { PlaylistOut } from '../api/types';
import { useAlbumLinks } from '../lib/favoriteAlbums';
import { tracksWord } from '../lib/format';
import type { MarkTarget } from '../lib/libraryMarks';
import { openPlaylistMenu, playlistMenuProps } from '../lib/playlistMenu';
import { useSession } from '../lib/session';
import { Link, matchPath, navigate, useRoute } from '../lib/router';
import { useMarkActions } from './LibraryMarks';
import { Icon } from './Icon';
import { Button, Cover, cx, IconButton, Sheet } from './ui';
import { menuAtButton } from './ContextMenu';
import { scrollContainer } from './VirtualRows';
import { attempt } from '../lib/ui';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { queryClient } from '../lib/queryClient';
import { playlistListId } from '../lib/playbackModes';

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

type Row = MarkTarget & { playlist?: PlaylistOut; pinned?: boolean };
export function LibraryList({ kind, lists, editing, compact, pinnedOnly }: {
  kind: Row['kind']; lists?: PlaylistOut[]; editing: boolean; compact?: boolean; pinnedOnly?: boolean;
}) {
  const { marks, toggle, reorder } = useMarkActions();
  const { me } = useSession();
  const key = 'library:visits:' + me.id;
  const { path } = useRoute();
  const albums = useAlbumLinks();
  const places = useHubQuery({
    queryKey: qk.library.recent(), queryFn: (s) => api.recentPlaces(s), keep: 'home-recent',
    enabled: kind === 'album' && !!compact && !albums.length,
  });
  const history = useSyncExternalStore(subscribe, () => {
    try { return localStorage.getItem(key); } catch { return null; }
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
  const rest = pinnedOnly && !editing ? [] : [...rows.values()].filter((m) => !m.pinned)
    .sort((a, b) => (rank.get(a.path) ?? Infinity) - (rank.get(b.path) ?? Infinity));
  const [drag, setDrag] = useState<{ path: string; to: number; dy: number }>();
  const root = useRef<HTMLDivElement>(null);
  const gesture = useRef<{ pointer: number; path: string; y: number; frame: number; to: number; update: () => void } | null>(null);
  const endDrag = () => {
    if (gesture.current) cancelAnimationFrame(gesture.current.frame);
    gesture.current = null;
    setDrag(undefined);
  };
  const signature = JSON.stringify(pins);
  useEffect(() => {
    setDrag(undefined);
    return () => {
      if (gesture.current) cancelAnimationFrame(gesture.current.frame);
      gesture.current = null;
    };
  }, [editing, signature]);
  const move = (from: number, to: number) => {
    if (from < 0 || from === to || to < 0 || to >= pins.length) return;
    const paths = [...pins];
    paths.splice(to, 0, ...paths.splice(from, 1));
    reorder({ kind, previous: pins, paths });
  };
  const height = compact ? 52 : 60;
  const from = drag ? pins.indexOf(drag.path) : -1;
  if (!rows.size && !compact && !pinnedOnly && lists && kind === 'playlist')
    return <p className="p-4 text-sm text-muted">Здесь появятся созданные и любимые плейлисты.</p>;
  return <div ref={root}>
    {[...pins.map((p) => rows.get(p)!), ...rest].map((row, i) => {
      const p = row.playlist;
      const active = path === row.path;
      const detail = p ? tracksWord(p.song_count + (p.pending_count ?? 0)) : row.artist;
      const offset = !drag || from < 0 ? 0 : i === from ? drag.dy :
        i > from && i <= drag.to ? -height : i < from && i >= drag.to ? height : 0;
      const label = (row.pinned ? 'Открепить ' : 'Закрепить ') + row.title;
      const body = <>
        <Cover src={row.cover || null} size={compact ? 36 : 44} icon={kind === 'album' ? 'disc' : 'playlist'} />
        <span className="min-w-0 flex-1">
          <span data-menu-title className={cx('block truncate font-medium', active && 'text-accent')}>{row.title}</span>
          <span className="flex items-center gap-1 text-xs text-muted">
            {!editing && row.pinned && <Icon name="pin" size={13} filled className="shrink-0 text-accent" />}
            <span className="truncate">{detail}</span>
          </span>
        </span>
      </>;
      const layout = cx('flex min-w-0 flex-1 items-center self-stretch', editing && compact ? 'gap-2' : 'gap-3 px-3');
      return <div key={row.path} {...(p && !editing ? playlistMenuProps(p) : {})}
        style={{ height, transform: offset ? 'translateY(' + offset + 'px)' : undefined }}
        className={cx('group relative flex select-none items-center rounded-lg text-sm',
          editing && i === pins.length && pins.length > 0 && 'mt-2',
          i === from ? 'z-10 bg-raised shadow-lg' : 'motion-safe:transition-transform hover:bg-fg/5', active && 'bg-fg/5')}>
        {editing ? <>
          <div className={cx(layout, compact && (!row.pinned || pins.length < 2) && 'pl-3')}>{body}</div>
          <button type="button" className={cx('grid size-11 shrink-0 place-items-center', row.pinned ? 'text-accent' : 'text-muted hover:text-fg')}
            title={label} aria-label={label} aria-pressed={!!row.pinned}
            onClick={() => { visit(key, row.path); toggle(row, 'pin', !row.pinned); }}>
            <Icon name="pin" size={18} filled={row.pinned} />
          </button>
          {row.pinned && pins.length > 1 && <button className={cx('grid size-11 shrink-0 touch-none cursor-grab place-items-center text-muted hover:text-fg active:cursor-grabbing', compact && 'order-first -ml-1')}
            aria-label={'Перетащить ' + row.title} title="Перетащите или используйте стрелки ↑ ↓"
            onKeyDown={(e) => {
              if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
              e.preventDefault();
              move(i, i + (e.key === 'ArrowUp' ? -1 : 1));
            }}
            onPointerDown={(e) => {
              const list = root.current;
              if (e.button !== 0 || !e.isPrimary || !list || gesture.current) return;
              e.currentTarget.setPointerCapture(e.pointerId);
              const start = e.clientY;
              const pane = scrollContainer(list);
              const chrome = pane ? 0 : parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--tabbar-h')) || 0;
              const offset = e.clientY - e.currentTarget.getBoundingClientRect().top + (height - e.currentTarget.offsetHeight) / 2;
              const active = {
                pointer: e.pointerId, path: row.path, y: e.clientY, frame: 0, to: i,
                update: () => {
                  const y = Math.max(0, Math.min((pins.length - 1) * height, active.y - list.getBoundingClientRect().top - offset));
                  active.to = Math.round(y / height);
                  const dy = Math.round(y - i * height);
                  setDrag((prev) => prev?.dy === dy && prev.to === active.to ? prev : { path: active.path, to: active.to, dy });
                },
              };
              gesture.current = active;
              let last = performance.now();
              const tick = (now: number) => {
                if (gesture.current !== active || !list.isConnected) return;
                const rect = pane?.getBoundingClientRect();
                const speed = Math.abs(active.y - start) < 4 ? 0 :
                  edgeSpeed(active.y, rect?.top ?? 0, rect?.bottom ?? innerHeight - chrome);
                if (speed) {
                  (pane ?? window).scrollBy(0, speed * Math.min(now - last, 32));
                  active.update();
                }
                last = now;
                active.frame = requestAnimationFrame(tick);
              };
              active.update();
              active.frame = requestAnimationFrame(tick);
            }}
            onPointerMove={(e) => {
              const active = gesture.current;
              if (active?.pointer !== e.pointerId) return;
              active.y = e.clientY;
              active.update();
            }}
            onPointerUp={(e) => {
              const active = gesture.current;
              if (active?.pointer !== e.pointerId) return;
              active.y = e.clientY;
              active.update();
              move(pins.indexOf(active.path), active.to);
              endDrag();
            }}
            onPointerCancel={endDrag} onLostPointerCapture={endDrag}
            onKeyDownCapture={(e) => { if (e.key === 'Escape') endDrag(); }}>
            <Icon name="grip" size={19} />
          </button>}
        </> : <>
          <Link {...(!p ? mediaMenuProps(row) : {})} className={layout} to={row.path} aria-current={active ? 'page' : undefined}>{body}</Link>
          {p && !compact && <IconButton icon="more" size={20} label={'Меню ' + row.title} onClick={(e) => openPlaylistMenu(p, menuAtButton(e.currentTarget))} />}
          {compact && p && p.song_count > 0 && <PlayOver name={p.name} context="playlist" listId={playlistListId(p.id)} page={row.path}
            load={async () => {
              visit(key, row.path);
              return (await queryClient.ensureQueryData({ queryKey: qk.library.playlist(p.id), queryFn: ({ signal }) => api.playlist(p.id, signal), revalidateIfStale: true })).tracks;
            }} />}
        </>}
      </div>;
    })}
  </div>;
}

/** ▶ over a list's picture while the pointer is on its row: plays the list from the top without opening it. */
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
      data-menu-cover onClick={() => void play()}
      aria-label={`Слушать: ${name}`}
      title={`Слушать: ${name}`}
      className={cx('absolute left-3 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-md bg-black/60 text-white transition focus-visible:opacity-100', busy ? 'opacity-100' : 'opacity-0 group-hover:opacity-100')}
    >
      <Icon name="play" size={20} filled className="translate-x-px" />
    </button>
  );
}

export function CreatePlaylist() {
  const [open, show] = useState(false);
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const create = async (e: FormEvent) => {
    e.preventDefault();
    if (busy || !name.trim()) return;
    setBusy(true);
    const p = await attempt(() => api.createPlaylist(name.trim()), 'Плейлист создан');
    setBusy(false);
    if (p) {
      show(false);
      navigate('/playlist/' + p.id);
      setName('');
      queryClient.setQueryData<PlaylistOut[]>(qk.library.playlists(), (prev) => prev && [...prev.filter((x) => x.id !== p.id), p]);
      void queryClient.invalidateQueries({ queryKey: qk.library.playlists() });
    }
  };

  return <>
    <IconButton icon="plus" size={22} label="Создать плейлист" onClick={() => show(true)} />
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

export function EditPins({ editing, toggle }: { editing: boolean; toggle: () => void }) {
  return <IconButton icon="grip" size={21} aria-pressed={editing} className={editing ? '!bg-accent/15 !text-accent' : ''}
    label={editing ? 'Завершить редактирование' : 'Закрепить и изменить порядок'} onClick={toggle} />;
}
