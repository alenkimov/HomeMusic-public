import { useMutation, useMutationState } from '@tanstack/react-query';
import { useMemo } from 'react';
import { request } from '../api/http';
import type { PlaylistOut } from '../api/types';
import { applyMark, PIN_LIMIT, type LibraryMark, type MarkChange, type MarkTarget } from '../lib/libraryMarks';
import { useHubQuery } from '../lib/query';
import { coalesceInvalidate, queryClient, rememberSnapshot } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { useSession } from '../lib/session';
import { Link } from '../lib/router';
import { toast, toastError } from '../lib/ui';
import { Icon } from './Icon';
import { MusicShelf } from './MusicShelf';
import { Cover, IconButton } from './ui';

const endpoint = '/api/library/marks';
const empty: LibraryMark[] = [];

function useMarks() {
  const { me } = useSession();
  const key = [...qk.library.marks, me.id];
  const keep = 'library-marks:' + me.id;
  const { data = empty } = useHubQuery({
    queryKey: key, keep, staleTime: 120_000,
    queryFn: (signal) => request<LibraryMark[]>('GET', endpoint, { signal }),
  });
  // Pending switches are layered over the last server state. A failed operation drops just its own change.
  const pending = useMutationState<MarkChange>({
    filters: { mutationKey: key, status: 'pending' },
    select: (mutation) => mutation.state.variables as MarkChange,
  });
  const marks = useMemo(() => pending.reduce(applyMark, data), [data, pending]);
  return { marks, key, keep };
}

export function MarkButtons({ target }: { target: MarkTarget }) {
  const { marks, key, keep } = useMarks();
  const row = marks.find((m) => m.path === target.path);
  const { mutate } = useMutation({
    mutationKey: key, scope: { id: keep },
    mutationFn: (json: MarkChange) => request('PUT', endpoint, { json }),
    onSuccess: (_, change) => {
      const updated = queryClient.setQueryData<LibraryMark[]>(key, (rows) => applyMark(rows ?? [], change));
      if (updated) rememberSnapshot(keep, updated);
    },
    onError: toastError,
    onSettled: () => coalesceInvalidate('library:marks', qk.library.marks),
  });
  const toggle = (action: MarkChange['action'], enabled: boolean) => {
    const { path, title, artist, cover, kind } = target;
    if (action === 'pin' && enabled && marks.filter((m) => m.kind === kind && m.pinned).length >= PIN_LIMIT) {
      toast('Можно закрепить до ' + PIN_LIMIT + (kind === 'album' ? ' альбомов' : ' плейлистов') + '. Сначала открепите один.', 'info');
      return;
    }
    mutate({ path, title, artist, cover, action, enabled });
  };
  return <>
    {target.kind === 'playlist' && <IconButton icon={row?.liked ? 'check' : 'plus'} size={23}
      label={row?.liked ? 'Убрать плейлист из любимых' : 'Добавить плейлист в любимые'} aria-pressed={!!row?.liked}
      className={row?.liked ? '!text-accent' : 'text-muted'} onClick={() => toggle('like', !row?.liked)} />}
    <IconButton icon="pin" filled={!!row?.pinned} size={21}
      label={(row?.pinned ? 'Открепить ' : 'Закрепить ') + (target.kind === 'album' ? 'альбом' : 'плейлист')}
      aria-pressed={!!row?.pinned} className={row?.pinned ? '!text-accent' : 'text-muted'}
      onClick={() => toggle('pin', !row?.pinned)} />
  </>;
}

export function useLibraryLinks(lists: PlaylistOut[] | undefined) {
  const { marks } = useMarks();
  return useMemo(() => {
    const current = new Map(lists?.map((p) => ['/playlist/' + p.id, p]));
    const links = marks.map((m) => {
      const p = current.get(m.path);
      return p ? { ...m, title: p.name, cover: p.cover_url ?? m.cover } : m;
    });
    return { pins: links.filter((m) => m.pinned), liked: links.filter((m) => m.liked) };
  }, [marks, lists]);
}

export function PinnedShelf({ pins, compact = false }: { pins: LibraryMark[]; compact?: boolean }) {
  if (!pins.length) return null;
  return <section aria-label="Закреплено" className={compact ? 'hm-pinned-compact px-3 pt-1' : 'hm-pinned'}>
    <MusicShelf layout="pins" title="Закреплено" storageKey={compact ? 'dock:pins' : 'library:pins'}>
      {pins.map((m) => <Link key={m.path} to={m.path} className="group min-w-0" title={m.title}>
        <Cover src={m.cover} icon={m.kind === 'album' ? 'disc' : 'playlist'} alt="" className="aspect-square w-full" />
        <span className="mt-1.5 block truncate text-xs font-medium group-hover:underline">{m.title}</span>
      </Link>)}
    </MusicShelf>
  </section>;
}

export function FavoritePlaylistLinks({ rows }: { rows: LibraryMark[] }) {
  return <ul aria-label="Любимые плейлисты">
    {rows.map((m) => <li key={m.path}>
      <Link to={m.path} className="flex min-h-12 items-center gap-3 rounded-lg px-3 py-1.5 text-sm hover:bg-fg/5">
        <Cover src={m.cover} icon="playlist" size={36} />
        <span className="min-w-0 flex-1 truncate">{m.title}</span>
        {m.pinned && <Icon name="pin" size={15} className="shrink-0 text-accent" filled />}
      </Link>
    </li>)}
  </ul>;
}
