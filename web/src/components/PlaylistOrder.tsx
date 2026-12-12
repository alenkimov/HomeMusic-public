import { useMemo, useState } from 'react';
import type { NdSongOut } from '../api/types';
import type { ListSort } from './catalog';
import { Button, Sheet } from './ui';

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
    if (!draft || !picked.size) return;
    const group = draft.filter((t) => picked.has(t.library_track_id!));
    const rest = (rows: NdSongOut[]) => rows.filter((t) => !picked.has(t.library_track_id!));
    setDraft([...rest(draft.slice(0, at)), ...group, ...rest(draft.slice(at))]);
  };
  return <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm">
    <select aria-label="Сортировка" className="min-h-11 bg-bg text-muted" value={sort ?? ''} onChange={(e) => setSort((e.target.value || null) as ListSort)}>
      {choices.map(([value, name]) => <option key={value ?? ''} value={value ?? ''}>{name}</option>)}
    </select>
    {editable && <button className="min-h-11 text-accent" disabled={busy || tracks.some((t) => !t.library_track_id)}
      onClick={() => { setOriginal(identity); setDraft(tracks); select(new Set()); }}>Изменить порядок</button>}
    {draft && <Sheet open title="Мой порядок" onClose={() => setDraft(undefined)}
      footer={<div className="flex flex-wrap items-center justify-between gap-2">
        <Button small disabled={!selected.size} onClick={() => move(0)}>В начало</Button>
        <Button small disabled={!selected.size} onClick={() => move(draft.length)}>В конец</Button>
        <Button variant="primary" disabled={changed} onClick={() => {
          setDraft(undefined);
          setSort(null);
          setBusy(true);
          void save(draft).finally(() => setBusy(false));
        }}>Сохранить</Button>
      </div>}>
      {changed && <p role="alert">Список изменился. Откройте редактор заново.</p>}
      <p className="mb-3 text-sm text-muted">Отметьте треки, затем выберите, перед каким треком их поставить.</p>
      {draft.map((t, i) => {
        const id = t.library_track_id!;
        return <div key={id} className="flex min-h-14 items-center gap-2" data-order-index={i}
          onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); move(i); }}>
          <label className="flex min-h-11 min-w-0 flex-1 items-center gap-3">
            <input type="checkbox" className="size-5 shrink-0 accent-accent" checked={selected.has(id)} onChange={() => {
              const next = new Set(selected);
              if (!next.delete(id)) next.add(id);
              select(next);
            }} />
            <span className="truncate">{t.title}<span className="block truncate text-xs text-muted">{t.artist}</span></span>
          </label>
          {selected.size > 0 && !selected.has(id) && <button className="min-h-11 text-sm text-accent" onClick={() => move(i)}>Сюда</button>}
          <button type="button" className="size-11 touch-none cursor-grab text-muted" aria-label={'Перетащить ' + t.title}
            draggable onDragStart={(e) => { e.dataTransfer.setData('text/plain', String(id)); if (!selected.has(id)) select(new Set([id])); }}
            onPointerDown={(e) => {
              if (e.pointerType === 'mouse') return;
              e.currentTarget.setPointerCapture(e.pointerId);
              if (!selected.has(id)) select(new Set([id]));
            }}
            onPointerMove={(e) => {
              if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
              const pane = e.currentTarget.closest('.overflow-y-auto');
              const box = pane?.getBoundingClientRect();
              if (box) pane?.scrollBy(0, e.clientY < box.top + 44 ? -12 : e.clientY > box.bottom - 44 ? 12 : 0);
            }}
            onPointerUp={(e) => {
              if (e.pointerType === 'mouse') return;
              const at = document.elementFromPoint(e.clientX, e.clientY)?.closest<HTMLElement>('[data-order-index]')?.dataset.orderIndex;
              if (at != null && Number(at) !== i) move(Number(at));
            }}>☰</button>
        </div>;
      })}
    </Sheet>}
  </div>;
}
