import { moveTracks } from '../lib/playlistOrder';
import { scrollContainer, VirtualRows } from './VirtualRows';
import { Icon } from './Icon';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { NdSongOut } from '../api/types';
import type { ListSort } from './catalog';
import { Button, Sheet } from './ui';

const ROW = 56;
const choices: [ListSort, string][] = [
  [null, 'Мой порядок'], ['new', 'Сначала новые'], ['old', 'Сначала старые'],
  ['title', 'Название ↑'], ['-title', 'Название ↓'], ['artist', 'Исполнитель ↑'], ['-artist', 'Исполнитель ↓'],
  ['album', 'Альбом ↑'], ['-album', 'Альбом ↓'], ['duration', 'Сначала короткие'], ['-duration', 'Сначала длинные'],
  ['most', 'Чаще слушаю'], ['least', 'Реже слушаю'],
];

export function PlaylistOrder({ tracks, editable, sort, setSort, save }: {
  tracks: NdSongOut[]; editable: boolean; sort: ListSort; setSort: (s: ListSort) => void; save: (tracks: NdSongOut[]) => Promise<void>;
}) {
  const [draft, setDraft] = useState<NdSongOut[]>();
  const [original, setOriginal] = useState('');
  const [selected, select] = useState(new Set<number>());
  const [busy, setBusy] = useState(false);
  const identity = useMemo(() => tracks.map((t) => t.library_track_id).join(','), [tracks]);
  const changed = original !== identity;
  const move = (at: number, picked = selected) => {
    if (draft && picked.size) setDraft(moveTracks(draft, picked, at));
  };
  const drag = useRef<{ pointer: number; picked: Set<number>; y: number; from: number; frame: number; gap?: number } | null>(null);
  const [marker, mark] = useState<number>();
  const cancel = () => {
    if (drag.current) cancelAnimationFrame(drag.current.frame);
    drag.current = null;
    mark(undefined);
  };
  useEffect(() => () => {
    if (drag.current) cancelAnimationFrame(drag.current.frame);
  }, []);
  const locate = (list: HTMLElement, y: number) => {
    const active = drag.current;
    if (!active || !draft) return;
    if (active.gap == null && Math.abs(y - active.from) < 4) return;
    const rect = list.getBoundingClientRect();
    const gap = Math.max(0, Math.min(draft.length, Math.round((y - rect.top) / ROW)));
    active.gap = gap;
    mark(gap);
  };
  return <div className="flex items-center justify-between gap-x-2 px-4 pb-1 text-sm lg:px-6">
    <select aria-label="Сортировка" className="min-h-11 min-w-0 max-w-[55%] bg-bg text-muted hover:text-fg" value={sort ?? ''} onChange={(e) => setSort((e.target.value || null) as ListSort)}>
      {choices.map(([value, name]) => <option key={value ?? ''} value={value ?? ''}>{name}</option>)}
    </select>
    {editable && <button className="min-h-11 shrink-0 font-medium text-muted hover:text-fg disabled:opacity-50" disabled={busy || tracks.some((t) => !t.library_track_id)}
      onClick={() => { setOriginal(identity); setDraft(tracks); select(new Set()); }}>Изменить порядок</button>}
    {draft && <Sheet open title="Мой порядок" onClose={() => { cancel(); setDraft(undefined); }}
      footer={<div className="flex flex-wrap items-center justify-between gap-2">
        <Button small disabled={!selected.size} onClick={() => move(0)}>В начало</Button>
        <Button small disabled={!selected.size} onClick={() => move(draft.length)}>В конец</Button>
        <Button variant="primary" disabled={changed || draft === tracks} onClick={() => {
          cancel();
          setDraft(undefined);
          setSort(null);
          setBusy(true);
          void save(draft).finally(() => setBusy(false));
        }}>Сохранить</Button>
      </div>}>
      {changed && <p role="alert">Список изменился. Откройте редактор заново.</p>}
      <p className="mb-3 text-sm text-muted">Отметьте треки, затем выберите, перед каким треком их поставить.</p>
      <div className="relative" onPointerCancel={cancel} onLostPointerCapture={(e) => {
        if (e.target === e.currentTarget) cancel();
      }} onPointerMove={(e) => {
        if (drag.current?.pointer !== e.pointerId) return;
        drag.current.y = e.clientY;
        locate(e.currentTarget, e.clientY);
      }} onPointerUp={(e) => {
        const active = drag.current;
        if (active?.pointer !== e.pointerId) return;
        locate(e.currentTarget, e.clientY);
        if (active.gap != null) move(active.gap, active.picked);
        cancel();
      }}>
      {marker != null && <div aria-hidden className="pointer-events-none absolute inset-x-0 z-10 h-0.5 bg-accent" style={{ top: marker * ROW }} />}
      <VirtualRows nested items={draft} rowHeight={() => ROW} rowKey={(t) => String(t.library_track_id)} render={(t, i) => {
        const id = t.library_track_id!;
        return <div className="flex h-full items-center gap-2">
          <label className="flex min-h-11 min-w-0 flex-1 items-center gap-3">
            <input type="checkbox" className="size-5 shrink-0 accent-accent" checked={selected.has(id)} onChange={() => {
              const next = new Set(selected);
              if (!next.delete(id)) next.add(id);
              select(next);
            }} />
            <span className="truncate">{t.title}<span className="block truncate text-xs text-muted">{t.artist}</span></span>
          </label>
          {selected.size > 0 && !selected.has(id) && <button className="min-h-11 text-sm text-accent" onClick={() => move(i)}>Сюда</button>}
          <button type="button" className="grid size-11 shrink-0 touch-none cursor-grab place-items-center text-muted" aria-label={'Перетащить ' + t.title}
            onKeyDown={(e) => {
              if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
              e.preventDefault();
              move(e.key === 'ArrowUp' ? i - 1 : i + 2, new Set([id]));
            }}
            onPointerDown={(e) => {
              if (e.button !== 0 || !e.isPrimary || drag.current) return;
              const list = e.currentTarget.closest('ul')?.parentElement;
              if (!list) return;
              // The handle itself may disappear when scrolling beyond the virtual window.
              list.setPointerCapture(e.pointerId);
              const picked = selected.has(id) ? selected : new Set([id]);
              select(picked);
              drag.current = { pointer: e.pointerId, picked, from: e.clientY, y: e.clientY, frame: 0 };
              const pane = scrollContainer(list);
              const tick = () => {
                const active = drag.current;
                if (!active || !pane || !list.isConnected) return;
                const box = pane.getBoundingClientRect();
                const step = active.y < box.top + 44 ? -10 : active.y > box.bottom - 44 ? 10 : 0;
                if (step && active.gap != null) {
                  pane.scrollBy(0, step);
                  locate(list, active.y);
                }
                active.frame = requestAnimationFrame(tick);
              };
              tick();
            }}><Icon name="grip" size={20} /></button>
        </div>;
      }} />
      </div>
    </Sheet>}
  </div>;
}
