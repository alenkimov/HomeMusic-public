import { edgeSpeed, moveRows, recordOrder, selectRange, stepRows } from '../lib/playlistOrder';
import { scrollContainer, VirtualRows } from './VirtualRows';
import { Icon } from './Icon';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { NdSongOut } from '../api/types';
import type { ListSort } from './catalog';
import { Cover, cx } from './ui';
import { toastError } from '../lib/ui';

const ROW = 56;
function hapticTap(ms: number): void {
  try {
    navigator.vibrate?.(ms);
  } catch {
    /* Vibration API blocked or unsupported. */
  }
}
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

export function PlaylistOrder({ tracks, editable, pending, sort, setSort, edit }: {
  tracks: NdSongOut[]; editable: boolean; pending?: boolean; sort: ListSort; setSort: (s: ListSort) => void; edit: () => void;
}) {
  return <div className="flex items-center justify-between gap-x-2 px-4 pb-1 text-sm lg:px-6">
    <label className="relative flex min-w-0 max-w-[55%] items-center text-muted hover:text-fg">
    <select aria-label="Сортировка" className="min-h-11 min-w-0 cursor-pointer appearance-none bg-bg pr-6" value={sort ?? ''} onChange={(e) => setSort((e.target.value || null) as ListSort)}>
      {choices.map(([value, name]) => <option key={value ?? ''} value={value ?? ''}>{name}</option>)}
    </select>
    <Icon name="down" size={15} className="pointer-events-none absolute right-0" />
    </label>
    {editable && <button className="flex min-h-11 shrink-0 items-center gap-2 font-medium text-muted hover:text-fg disabled:opacity-50"
      disabled={pending || tracks.some((t) => !t.library_track_id)} onClick={edit}><Icon name="grip" size={18} />Изменить порядок</button>}
  </div>;
}

export function OrderEditor<T>({ rows, close, identify, describe, save }: {
  rows: T[]; close: () => void; identify: (t: T) => string;
  describe: (t: T) => { title: string; subtitle?: string | null; cover?: string | null; album?: string | null };
  save: (rows: T[]) => Promise<void>;
}) {
  const [initial] = useState(() => new Map(rows.map((t) => [identify(t), t])));
  const [original] = useState(() => Array.from(initial.keys()));
  const [{ history, cursor }, update] = useState({ history: [original], cursor: 0 });
  const draft = history[cursor];
  const setDraft = (next: string[]) => update(recordOrder(history, cursor, next));
  const anchor = useRef<string | undefined>(undefined);
  const travel = (by: -1 | 1) => {
    const next = history[cursor + by];
    if (!next || busy || changed || drag.current) return;
    update({ history, cursor: cursor + by });
    const first = next.findIndex((id, i) => id !== draft[i]);
    if (first >= 0) reveal(first);
  };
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
  const changed = rows.length !== original.length || rows.some((t, i) => identify(t) !== original[i]);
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
      const latest = new Map(rows.map((t) => [identify(t), t]));
      await save(draft.map((id) => latest.get(id)!));
      close();
    } catch (e) {
      toastError(e);
      setBusy(false);
    }
  };
  const drag = useRef<{ pointer: number; picked: Set<string>; y: number; from: number; frame: number; gap?: number } | null>(null);
  const frameRef = useRef(0);
  const [marker, mark] = useState<number>();
  const preview = useRef<HTMLDivElement>(null);
  const [moving, setMoving] = useState<string>();
  const canUp = useMemo(() => draft.some((id, i) => selected.has(id) && i > 0 && !selected.has(draft[i - 1])), [draft, selected]);
  const canDown = useMemo(() => draft.some((id, i) => selected.has(id) && i + 1 < draft.length && !selected.has(draft[i + 1])), [draft, selected]);
  const cancel = () => {
    if (drag.current) cancelAnimationFrame(drag.current.frame);
    if (frameRef.current) cancelAnimationFrame(frameRef.current);
    frameRef.current = 0;
    drag.current = null;
    mark(undefined);
    setMoving(undefined);
  };
  useEffect(() => () => {
    if (frameRef.current) cancelAnimationFrame(frameRef.current);
  }, []);
  const locate = (list: HTMLElement, y: number) => {
    const active = drag.current;
    if (!active) return;
    if (active.gap == null && Math.abs(y - active.from) < 4) return;
    const rect = list.getBoundingClientRect();
    const gap = Math.max(0, Math.min(draft.length, Math.round((y - rect.top) / ROW)));
    if (active.gap == null) hapticTap(10);
    else if (gap !== active.gap) hapticTap(6);
    if (preview.current) {
      const top = Math.max(0, Math.min(rect.height - ROW, y - rect.top - ROW / 2));
      preview.current.style.transform = `translateY(${top}px) scale(1.015)`;
    }
    drag.current = { ...active, gap };
    mark(gap);
  };
  const floating = moving ? describe(initial.get(moving)!) : null;
  return <section className="hm-order select-none px-2 sm:px-4" aria-label="Изменить порядок"
    onKeyDown={(e) => {
      if (e.key === 'Escape') {
        if (drag.current) cancel();
        else { select(new Set()); anchor.current = undefined; }
        e.preventDefault();
        e.stopPropagation();
      } else if ((e.ctrlKey || e.metaKey) && (e.code === 'KeyZ' || e.code === 'KeyY')) {
        e.preventDefault();
        travel(e.shiftKey || e.code === 'KeyY' ? 1 : -1);
      }
    }}>
      <div ref={listRef} inert={busy || changed} className="relative" onPointerCancel={cancel} onLostPointerCapture={(e) => {
        if (e.target === e.currentTarget) cancel();
      }} onPointerMove={(e) => {
        if (drag.current?.pointer !== e.pointerId) return;
        drag.current = { ...drag.current, y: e.clientY };
        locate(e.currentTarget, e.clientY);
      }} onPointerUp={(e) => {
        const active = drag.current;
        if (active?.pointer !== e.pointerId) return;
        locate(e.currentTarget, e.clientY);
        if (active.gap != null) move(active.gap, active.picked);
        cancel();
      }}>
      <div ref={preview} aria-hidden hidden={marker == null}
        className="pointer-events-none absolute right-3 top-0 z-30 flex h-12 max-w-[85%] items-center gap-2 rounded-lg bg-raised px-2.5 text-sm font-medium shadow-xl ring-1 ring-fg/15">
        {floating && <><Cover size={34} src={floating.cover} /><span className="truncate">{floating.title}</span>
          {selected.size > 1 && <span className="shrink-0 text-accent">+{selected.size - 1}</span>}</>}
      </div>
      {marker != null && <div aria-hidden className="pointer-events-none absolute inset-x-0 z-10 flex items-center" style={{ top: marker * ROW - 1 }}>
        <span className="size-2 shrink-0 rounded-full border-2 border-accent bg-bg" />
        <span className="h-0.5 flex-1 bg-accent" />
      </div>}
      <VirtualRows items={draft} rowHeight={() => ROW} rowKey={(id) => id} render={(id, index) => {
        const t = describe(initial.get(id)!);
        return <div className={cx('flex h-full items-center gap-2 rounded-lg px-2', selected.has(id) ? 'bg-accent/10' : 'hover:bg-fg/5', selected.has(id) && marker != null && 'opacity-40')}>
          <button type="button" className="flex min-h-11 min-w-0 flex-1 items-center gap-3 text-left text-sm"
            aria-pressed={selected.has(id)} onClick={(e) => {
              if (e.shiftKey && anchor.current) {
                select(selectRange(draft, anchor.current, id));
                return;
              }
              anchor.current = id;
              const next = new Set(selected);
              if (!next.delete(id)) next.add(id);
              select(next);
            }}>
            <span className={cx('hidden w-7 shrink-0 text-center text-xs tabular-nums sm:block', selected.has(id) ? 'text-accent' : 'text-muted')}>{index + 1}</span>
            <Cover size={40} src={t.cover} />
            <span className={cx('min-w-0 truncate font-medium', selected.has(id) && 'text-accent')}>{t.title}<span className="block truncate text-xs text-muted">{t.subtitle}</span></span>
            {t.album && <span className="hidden w-1/3 shrink-0 truncate text-sm text-muted lg:ml-auto lg:block">{t.album}</span>}
          </button>
          <button type="button" className="grid size-11 shrink-0 touch-none cursor-grab place-items-center text-muted hover:text-fg active:cursor-grabbing" aria-label={'Перетащить ' + t.title}
            onKeyDown={(e) => {
              if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
              e.preventDefault();
              step(e.key === 'ArrowUp' ? -1 : 1, selected.has(id) ? selected : new Set([id]));
            }}
            onPointerDown={(e) => {
              if (e.button !== 0 || !e.isPrimary || drag.current) return;
              const list = listRef.current;
              if (!list) return;
              // The handle itself may disappear when scrolling beyond the virtual window.
              list.setPointerCapture(e.pointerId);
              const picked = selected.has(id) ? selected : new Set([id]);
              select(picked);
              setMoving(id);
              anchor.current = id;
              drag.current = { pointer: e.pointerId, picked, from: e.clientY, y: e.clientY, frame: 0 };
              const pane = scrollContainer(list);
              let time = performance.now();
              const tick = (now: number) => {
                const active = drag.current;
                if (!active || !list.isConnected) return;
                const elapsed = Math.min(32, now - time);
                time = now;
                if (active.gap != null) {
                  const box = bounds(pane);
                  const speed = edgeSpeed(active.y, box.top, box.bottom);
                  if (speed) {
                    (pane ?? window).scrollBy(0, speed * elapsed);
                    locate(list, active.y);
                  }
                }
                active.frame = requestAnimationFrame(tick);
                frameRef.current = active.frame;
              };
              tick(time);
            }}><Icon name="grip" size={20} /></button>
        </div>;
      }} />
      </div>
    <footer ref={footerRef} className="hm-order-actions sticky z-30 bg-surface px-2 py-1 text-sm">
      {changed && !busy && <p role="alert" className="py-2 text-warn">Список изменился. Включите редактирование заново.</p>}
      <div className="hm-order-tools">
        <button className="min-h-11 px-2 text-muted hover:text-fg" disabled={busy} onClick={close}>Отмена</button>
        <div className="hm-order-history">
          <button title="Отменить перемещение (Ctrl+Z)" aria-label="Отменить перемещение" disabled={!cursor || busy || changed} onClick={() => travel(-1)}><Icon name="undo" size={19} /></button>
          <button title="Повторить перемещение (Ctrl+Shift+Z)" aria-label="Повторить перемещение" disabled={cursor >= history.length - 1 || busy || changed} onClick={() => travel(1)}><Icon name="undo" size={19} className="-scale-x-100" /></button>
        </div>
        <div className="hm-order-move">
          <button disabled={!selected.size || busy} className="tabular-nums text-accent"
            onClick={() => { select(new Set()); anchor.current = undefined; }} aria-label={'Снять выделение. Выбрано ' + selected.size} title="Снять выделение">
            <span aria-live="polite">{selected.size || ''}</span>{!!selected.size && <Icon name="x" size={14} />}
          </button>
          <button disabled={!canUp || busy || changed} aria-label="В начало" title="В начало" onClick={() => { move(0); reveal(0); }}><Icon name="moveTop" size={20} /></button>
          <button disabled={!canUp || busy || changed} aria-label="Выше" title="Выше" onClick={() => step(-1)}><Icon name="moveUp" size={20} /></button>
          <button disabled={!canDown || busy || changed} aria-label="Ниже" title="Ниже" onClick={() => step(1)}><Icon name="moveUp" className="rotate-180" size={20} /></button>
          <button disabled={!canDown || busy || changed} aria-label="В конец" title="В конец" onClick={() => { move(draft.length); reveal(draft.length - 1); }}><Icon name="moveTop" className="rotate-180" size={20} /></button>
        </div>
        <button className="min-h-11 rounded-full bg-accent px-4 font-semibold text-on-accent disabled:bg-fg/5 disabled:text-muted" disabled={busy || changed || !dirty} onClick={() => void submit()}>{busy ? 'Сохраняем…' : 'Сохранить'}</button>
      </div>
    </footer>
  </section>;
}
