import { moveRows, stepRows } from '../lib/playlistOrder';
import { scrollContainer, VirtualRows } from './VirtualRows';
import { Icon } from './Icon';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { NdSongOut } from '../api/types';
import type { ListSort } from './catalog';
import { Cover, cx } from './ui';
import type { api } from '../api/client';
import { request } from '../api/http';
import { tracksWord } from '../lib/format';
import { toastError } from '../lib/ui';

const ROW = 56;
const choices: [ListSort, string][] = [
  [null, 'Мой порядок'], ['new', 'Сначала новые'], ['old', 'Сначала старые'],
  ['title', 'Название ↑'], ['-title', 'Название ↓'], ['artist', 'Исполнитель ↑'], ['-artist', 'Исполнитель ↓'],
  ['album', 'Альбом ↑'], ['-album', 'Альбом ↓'], ['duration', 'Сначала короткие'], ['-duration', 'Сначала длинные'],
  ['most', 'Чаще слушаю'], ['least', 'Реже слушаю'],
];

/** Restore the reading position after the inline rows have reverted to their ordinary heights. */
export function useOrderMode() {
  const [editing, setEditing] = useState(false);
  const position = useRef<number | null>(null);
  useLayoutEffect(() => {
    if (!editing && position.current !== null) {
      window.scrollTo(0, position.current);
      position.current = null;
    }
  }, [editing]);
  return {
    editing,
    edit: () => { position.current = window.scrollY; setEditing(true); },
    close: () => setEditing(false),
  };
}

export function PlaylistOrder({ tracks, editable, sort, setSort, edit }: {
  tracks: NdSongOut[]; editable: boolean; sort: ListSort; setSort: (s: ListSort) => void; edit: () => void;
}) {
  return <div className="flex items-center justify-between gap-x-2 px-4 pb-1 text-sm lg:px-6">
    <select aria-label="Сортировка" className="min-h-11 min-w-0 max-w-[55%] bg-bg text-muted hover:text-fg" value={sort ?? ''} onChange={(e) => setSort((e.target.value || null) as ListSort)}>
      {choices.map(([value, name]) => <option key={value ?? ''} value={value ?? ''}>{name}</option>)}
    </select>
    {editable && <button className="min-h-11 shrink-0 font-medium text-muted hover:text-fg disabled:opacity-50"
      disabled={tracks.some((t) => !t.library_track_id)} onClick={edit}>Изменить порядок</button>}
  </div>;
}

type Playlists = Awaited<ReturnType<typeof api.playlists>>;

export function PlaylistPositions({ lists, close, nested }: {
  lists: { data?: Playlists; setData: (data: Playlists) => void; reload: (quiet?: boolean) => void };
  close: () => void; nested?: boolean;
}) {
  const rows = lists.data ?? [];
  return <OrderEditor rows={rows} close={close} nested={nested}
    identify={(p) => p.id}
    describe={(p) => ({ title: p.name, cover: p.cover_url, subtitle: tracksWord(p.song_count + (p.pending_count ?? 0)) })}
    save={async (ordered) => {
      const previous = rows.map((p) => p.id);
      const playlist_ids = ordered.map((p) => p.id);
      lists.setData(ordered);
      try {
        await request('PUT', '/api/playlists/order', { json: { previous, playlist_ids } });
      } catch (e) {
        lists.setData(rows);
        throw e;
      } finally { lists.reload(true); }
    }} />;
}

export function OrderEditor<T>({ rows, nested, close, identify, describe, save }: {
  rows: T[]; nested?: boolean; close: () => void; identify: (t: T) => string;
  describe: (t: T) => { title: string; subtitle?: string | null; cover?: string | null; album?: string | null };
  save: (rows: T[]) => Promise<void>;
}) {
  const byId = useMemo(() => new Map(rows.map((t) => [identify(t), t])), [rows, identify]);
  const [initial] = useState(() => byId);
  const [original] = useState(() => Array.from(initial.keys()));
  const [draft, setDraft] = useState(original);
  const [selected, select] = useState(new Set<string>());
  const [busy, setBusy] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);
  const footerRef = useRef<HTMLElement>(null);
  const bounds = (pane: HTMLElement | null) => {
    const rect = pane?.getBoundingClientRect();
    const bottom = footerRef.current?.getBoundingClientRect().top ?? window.innerHeight;
    const header = document.querySelector('main header')?.getBoundingClientRect();
    return { top: rect?.top ?? Math.max(0, header?.bottom ?? 0), bottom: Math.min(rect?.bottom ?? window.innerHeight, bottom) };
  };
  const reveal = (index: number) => {
    const list = listRef.current;
    if (!list) return;
    const pane = scrollContainer(list);
    const box = bounds(pane);
    const top = list.getBoundingClientRect().top + index * ROW;
    if (top < box.top) (pane ?? window).scrollBy(0, top - box.top);
    else if (top + ROW > box.bottom) (pane ?? window).scrollBy(0, top + ROW - box.bottom);
  };
  const changed = useMemo(() => rows.length !== original.length || rows.some((t, i) => identify(t) !== original[i]), [rows, original, identify]);
  const dirty = useMemo(() => draft.some((id, i) => id !== original[i]), [draft, original]);
  const move = (at: number, picked = selected) => {
    if (picked.size) setDraft(moveRows(draft, picked, at));
  };
  const step = (direction: -1 | 1, picked = selected) => {
    const next = stepRows(draft, picked, direction);
    setDraft(next);
    if (next !== draft) reveal(direction < 0 ? next.findIndex((id) => picked.has(id)) : next.findLastIndex((id) => picked.has(id)));
  };
  const submit = async () => {
    if (busy || changed || !dirty) return;
    setBusy(true);
    try {
      await save(draft.map((id) => byId.get(id)!));
      close();
    } catch (e) {
      toastError(e);
      setBusy(false);
    }
  };
  const drag = useRef<{ pointer: number; picked: Set<string>; y: number; from: number; frame: number; gap?: number } | null>(null);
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
    if (!active) return;
    if (active.gap == null && Math.abs(y - active.from) < 4) return;
    const rect = list.getBoundingClientRect();
    const gap = Math.max(0, Math.min(draft.length, Math.round((y - rect.top) / ROW)));
    active.gap = gap;
    mark(gap);
  };
  return <section className={nested ? 'hm-order hm-order-side' : 'hm-order px-2 sm:px-4'} aria-label="Изменить порядок">
      <div ref={listRef} inert={busy || changed} className="relative" onPointerCancel={cancel} onLostPointerCapture={(e) => {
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
      <VirtualRows nested={nested} items={draft} rowHeight={() => ROW} rowKey={(id) => id} render={(id) => {
        const t = describe(byId.get(id) ?? initial.get(id)!);
        return <div className={cx('flex h-full items-center gap-2 rounded-lg px-2', selected.has(id) ? 'bg-accent/10' : 'hover:bg-fg/5')}>
          <label className="flex min-h-11 min-w-0 flex-1 items-center gap-3">
            <input type="checkbox" className="size-5 shrink-0 accent-accent" checked={selected.has(id)} onChange={() => {
              const next = new Set(selected);
              if (!next.delete(id)) next.add(id);
              select(next);
            }} />
            {!nested && <Cover size={36} src={t.cover} />}
            <span className="min-w-0 truncate">{t.title}<span className="block truncate text-xs text-muted">{t.subtitle}</span></span>
            {t.album && <span className="hidden w-1/3 shrink-0 truncate text-sm text-muted lg:ml-auto lg:block">{t.album}</span>}
          </label>
          <button type="button" className="grid size-11 shrink-0 touch-none cursor-grab place-items-center text-muted" aria-label={'Перетащить ' + t.title}
            onKeyDown={(e) => {
              if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
              e.preventDefault();
              step(e.key === 'ArrowUp' ? -1 : 1, selected.has(id) ? selected : new Set([id]));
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
                if (!active || !list.isConnected) return;
                const box = bounds(pane);
                const step = active.y < box.top + 44 ? -10 : active.y > box.bottom - 44 ? 10 : 0;
                if (step && active.gap != null) {
                  (pane ?? window).scrollBy(0, step);
                  locate(list, active.y);
                }
                active.frame = requestAnimationFrame(tick);
              };
              tick();
            }}><Icon name="grip" size={20} /></button>
        </div>;
      }} />
      </div>
    <footer ref={footerRef} className="hm-order-actions sticky z-35 bg-surface px-2 text-sm">
      {changed && !busy && <p role="alert" className="py-2 text-warn">Список изменился. Включите редактирование заново.</p>}
      <div className="flex items-center justify-between gap-1">
        <button className="min-h-11 px-1 text-muted hover:text-fg" disabled={busy} onClick={close}>Отмена</button>
        <button className="min-h-11 px-1 tabular-nums text-muted enabled:hover:text-fg" disabled={!selected.size || busy}
          onClick={() => select(new Set())} aria-label={'Снять выделение. Выбрано ' + selected.size}>
          {selected.size > 0 && <span className="inline-flex items-center gap-1">{selected.size}<Icon name="x" size={14} /></span>}
        </button>
        <button className="min-h-11 px-1 font-semibold text-accent disabled:text-dim" disabled={busy || changed || !dirty} onClick={() => void submit()}>{busy ? 'Сохраняем…' : 'Сохранить'}</button>
      </div>
      <fieldset disabled={busy || changed || !selected.size} className="grid grid-cols-4 text-[13px] font-medium disabled:text-dim sm:text-sm">
        <button className="min-h-11 enabled:hover:text-accent" onClick={() => { move(0); reveal(0); }}>В начало</button>
        <button className="min-h-11 enabled:hover:text-accent" onClick={() => step(-1)}>Выше</button>
        <button className="min-h-11 enabled:hover:text-accent" onClick={() => step(1)}>Ниже</button>
        <button className="min-h-11 enabled:hover:text-accent" onClick={() => { move(draft.length); reveal(draft.length - 1); }}>В конец</button>
      </fieldset>
    </footer>
  </section>;
}
