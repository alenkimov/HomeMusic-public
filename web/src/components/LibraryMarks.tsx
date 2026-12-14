import { useMutation, useMutationState } from '@tanstack/react-query';
import { useMemo } from 'react';
import { request } from '../api/http';
import { applyMark, PIN_LIMIT, type LibraryMark, type LibraryChange, type MarkChange, type MarkTarget } from '../lib/libraryMarks';
import { useHubQuery } from '../lib/query';
import { coalesceInvalidate, queryClient, rememberSnapshot } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { useSession } from '../lib/session';
import { toast, toastError } from '../lib/ui';
import { IconButton } from './ui';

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
  const pending = useMutationState<LibraryChange>({
    filters: { mutationKey: key, status: 'pending' },
    select: (mutation) => mutation.state.variables as LibraryChange,
  });
  const marks = useMemo(() => pending.reduce(applyMark, data), [data, pending]);
  return { marks, key, keep };
}

export function useMarkActions() {
  const { marks, key, keep } = useMarks();
  const { mutate } = useMutation({
    mutationKey: key, scope: { id: keep },
    mutationFn: (json: LibraryChange) => request('PUT', 'paths' in json ? endpoint + '/order' : endpoint, { json }),
    onSuccess: (_, change) => {
      const updated = queryClient.setQueryData<LibraryMark[]>(key, (rows) => applyMark(rows ?? [], change));
      if (updated) rememberSnapshot(keep, updated);
    },
    onError: toastError,
    onSettled: () => coalesceInvalidate('library:marks', qk.library.marks),
  });
  const toggle = (target: MarkTarget, action: MarkChange['action'], enabled: boolean) => {
    const { path, title, artist, cover, kind } = target;
    if (action === 'pin' && enabled && marks.filter((m) => m.kind === kind && m.pinned).length >= PIN_LIMIT) {
      toast('Можно закрепить до ' + PIN_LIMIT + (kind === 'album' ? ' альбомов' : ' плейлистов') + '. Сначала открепите один.', 'info');
      return;
    }
    mutate({ path, title, artist, cover, action, enabled });
  };
  return { marks, toggle, reorder: mutate };
}

export function PinButton({ target, className }: { target: MarkTarget; className?: string }) {
  const { marks, toggle } = useMarkActions();
  const row = marks.find((m) => m.path === target.path);
  const pinned = !!row?.pinned;
  const what = target.kind === 'album' ? 'альбом' : 'плейлист';
  return (
    <IconButton
      icon="pin"
      filled={pinned}
      size={20}
      label={(pinned ? 'Открепить ' : 'Закрепить ') + what}
      aria-pressed={pinned}
      className={pinned ? '!text-accent' : className ?? 'text-muted hover:text-fg'}
      onClick={() => toggle(target, 'pin', !pinned)}
    />
  );
}

export function MarkButtons({ target }: { target: MarkTarget }) {
  const { marks, toggle } = useMarkActions();
  const row = marks.find((m) => m.path === target.path);
  return <>
    {target.kind === 'playlist' && <IconButton icon="heart" filled={!!row?.liked} size={23}
      label={row?.liked ? 'Убрать плейлист из любимых' : 'Добавить плейлист в любимые'} aria-pressed={!!row?.liked}
      className={row?.liked ? '!text-accent' : 'text-muted'} onClick={() => toggle(target, 'like', !row?.liked)} />}
    {target.kind === 'album' && <IconButton icon="pin" filled={!!row?.pinned} size={21}
      label={(row?.pinned ? 'Открепить ' : 'Закрепить ') + 'альбом'}
      aria-pressed={!!row?.pinned} className={row?.pinned ? '!text-accent' : 'text-muted'}
      onClick={() => toggle(target, 'pin', !row?.pinned)} />}
  </>;
}
