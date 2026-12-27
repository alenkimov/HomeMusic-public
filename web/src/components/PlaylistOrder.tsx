import { edgeSpeed, moveRows, recordOrder, selectRange, stepRows } from '../lib/playlistOrder';
import { useDesktop } from '../lib/desktop';
import { useHubReachable } from '../lib/reach';
import { FloatingPanel, placeFloatingPanel, type FloatingPos } from './FloatingPanel';
import { scrollContainer, VirtualRows } from './VirtualRows';
import { Icon } from './Icon';
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent } from 'react';
import type { NdSongOut } from '../api/types';
import type { ListSort } from './catalog';
import { Cover, IconButton, Sheet, cx } from './ui';
import { toastError } from '../lib/ui';

const ROW = 56;
function hapticTap(ms: number): void {
  try {
    navigator.vibrate?.(ms);
  } catch {
    /* Vibration API blocked or unsupported. */
  }
}

interface SortCriterion {
  id: 'custom' | 'added' | 'title' | 'artist' | 'album' | 'duration' | 'plays';
  label: string;
  primary: ListSort;
  reverse?: ListSort;
  primaryDir?: 'asc' | 'desc';
  reverseDir?: 'asc' | 'desc';
  primaryHint?: string;
  reverseHint?: string;
}

const SORT_CRITERIA: readonly SortCriterion[] = [
  { id: 'custom', label: 'Мой порядок', primary: null },
  {
    id: 'added',
    label: 'По дате добавления',
    primary: 'new',
    reverse: 'old',
    primaryDir: 'desc',
    reverseDir: 'asc',
    primaryHint: 'Сначала новые',
    reverseHint: 'Сначала старые',
  },
  {
    id: 'title',
    label: 'По названию',
    primary: 'title',
    reverse: '-title',
    primaryDir: 'asc',
    reverseDir: 'desc',
    primaryHint: 'А–Я',
    reverseHint: 'Я–А',
  },
  {
    id: 'artist',
    label: 'По исполнителю',
    primary: 'artist',
    reverse: '-artist',
    primaryDir: 'asc',
    reverseDir: 'desc',
    primaryHint: 'А–Я',
    reverseHint: 'Я–А',
  },
  {
    id: 'album',
    label: 'По альбому',
    primary: 'album',
    reverse: '-album',
    primaryDir: 'asc',
    reverseDir: 'desc',
    primaryHint: 'А–Я',
    reverseHint: 'Я–А',
  },
  {
    id: 'duration',
    label: 'По длительности',
    primary: 'duration',
    reverse: '-duration',
    primaryDir: 'asc',
    reverseDir: 'desc',
    primaryHint: 'Сначала короткие',
    reverseHint: 'Сначала длинные',
  },
  {
    id: 'plays',
    label: 'По прослушиваниям',
    primary: 'most',
    reverse: 'least',
    primaryDir: 'desc',
    reverseDir: 'asc',
    primaryHint: 'Чаще слушаю',
    reverseHint: 'Реже слушаю',
  },
];

function resolveActiveSort(sort: ListSort, allowCustomOrder: boolean): {
  criterion: SortCriterion;
  dir?: 'asc' | 'desc';
  hint?: string;
} {
  if (sort === null) {
    if (allowCustomOrder) return { criterion: SORT_CRITERIA[0] };
    return { criterion: SORT_CRITERIA[1], dir: 'desc', hint: SORT_CRITERIA[1].primaryHint };
  }
  for (const c of SORT_CRITERIA) {
    if (c.primary === sort) return { criterion: c, dir: c.primaryDir, hint: c.primaryHint };
    if (c.reverse !== undefined && c.reverse === sort) return { criterion: c, dir: c.reverseDir, hint: c.reverseHint };
  }
  return allowCustomOrder
    ? { criterion: SORT_CRITERIA[0] }
    : { criterion: SORT_CRITERIA[1], dir: 'desc', hint: SORT_CRITERIA[1].primaryHint };
}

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

function useSortPicker({
  allowCustomOrder,
  sort,
  setSort,
  align = 'left',
}: {
  allowCustomOrder: boolean;
  sort: ListSort;
  setSort: (s: ListSort) => void;
  align?: 'left' | 'right';
}) {
  const desktop = useDesktop();
  const [sheetOpen, setSheetOpen] = useState(false);
  const [panelPos, setPanelPos] = useState<FloatingPos | null>(null);
  const anchorRef = useRef<HTMLDivElement>(null);

  const visibleCriteria = useMemo(
    () => (allowCustomOrder ? SORT_CRITERIA : SORT_CRITERIA.filter((c) => c.id !== 'custom')),
    [allowCustomOrder],
  );
  const active = resolveActiveSort(sort, allowCustomOrder);
  const open = desktop ? panelPos !== null : sheetOpen;

  const closePicker = () => {
    setSheetOpen(false);
    setPanelPos(null);
  };

  const togglePicker = (e: MouseEvent<HTMLButtonElement>) => {
    if (open) {
      closePicker();
      return;
    }
    if (desktop) {
      setPanelPos(placeFloatingPanel(e.currentTarget.getBoundingClientRect(), 268, visibleCriteria.length * 46 + 16, align));
    } else {
      setSheetOpen(true);
    }
  };

  const pickCriterion = (c: SortCriterion) => {
    if (c.id === 'custom') {
      setSort(null);
      closePicker();
      return;
    }
    if (!allowCustomOrder && c.id === 'added') {
      const currentlyNewest = sort === null || sort === 'new';
      setSort(currentlyNewest ? 'old' : null);
      closePicker();
      return;
    }
    if (active.criterion.id === c.id && c.reverse !== undefined) {
      setSort(sort === c.primary ? c.reverse : c.primary);
    } else {
      setSort(c.primary);
    }
    closePicker();
  };

  const optionsList = (
    <div className="space-y-0.5" role="listbox" aria-label="Сортировка треков">
      {visibleCriteria.map((c) => {
        const isCurrent = active.criterion.id === c.id;
        const dir = isCurrent ? active.dir : undefined;
        const hint = isCurrent ? active.hint : c.primaryHint;
        return (
          <button
            key={c.id}
            type="button"
            role="option"
            aria-selected={isCurrent}
            onClick={() => pickCriterion(c)}
            className={cx(
              'flex min-h-11 w-full items-center justify-between gap-3 rounded-xl px-3 py-2 text-left text-sm transition-colors',
              isCurrent ? 'bg-accent/12 font-semibold text-accent' : 'text-fg hover:bg-fg/[0.06] active:bg-fg/[0.10]',
            )}
          >
            <span className="min-w-0 flex-1">
              <span className="block truncate">{c.label}</span>
              {hint && <span className={cx('block truncate text-xs font-normal', isCurrent ? 'text-accent/80' : 'text-muted')}>{hint}</span>}
            </span>
            {isCurrent && (
              <span className="flex h-6 min-w-6 shrink-0 items-center justify-center rounded-full bg-accent/18 px-1.5 text-xs font-bold text-accent">
                {dir === 'asc' ? '↑' : dir === 'desc' ? '↓' : <Icon name="check" size={15} stroke={2.6} />}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );

  const pickerOverlay = desktop ? (
    <FloatingPanel open={open} at={panelPos} onClose={closePicker} anchorRef={anchorRef} className="w-[268px] p-1.5">
      {optionsList}
    </FloatingPanel>
  ) : (
    <Sheet open={sheetOpen} onClose={closePicker} title="Сортировка">
      <div className="-mx-2 -my-1">{optionsList}</div>
    </Sheet>
  );

  const arrow = active.dir === 'asc' ? ' ↑' : active.dir === 'desc' ? ' ↓' : '';
  const isCustomActive = allowCustomOrder ? sort !== null : sort !== null && sort !== 'new';
  return { anchorRef, active, arrow, open, togglePicker, pickerOverlay, isCustomActive };
}

/** Variant 1 pill trigger (`[⇅ <SortLabel>]`) used under the playlist/liked hero. */
export function SortPillButton({
  allowCustomOrder = true,
  sort,
  setSort,
  ranked = false,
}: {
  allowCustomOrder?: boolean;
  sort: ListSort;
  setSort: (s: ListSort) => void;
  ranked?: boolean;
}) {
  const { anchorRef, active, arrow, open, togglePicker, pickerOverlay, isCustomActive } = useSortPicker({
    allowCustomOrder,
    sort,
    setSort,
    align: 'left',
  });
  const label = ranked ? 'По совпадению' : `${active.criterion.label}${arrow}`;
  return (
    <div ref={anchorRef} className="shrink-0">
      <button
        type="button"
        aria-label={`Сортировка: ${label}`}
        aria-expanded={open}
        onClick={togglePicker}
        className={cx(
          'inline-flex min-h-9 items-center gap-1.5 whitespace-nowrap rounded-full border px-3.5 text-[13px] font-medium transition duration-150 active:scale-[0.97]',
          ranked
            ? 'border-fg/14 bg-surface text-muted hover:bg-raised hover:text-fg'
            : isCustomActive
              ? 'border-accent/40 bg-accent/18 text-accent hover:bg-accent/25'
              : 'border-fg/14 bg-surface text-fg/90 hover:bg-raised',
        )}
      >
        <Icon name="arrowsUpDown" size={14} className="shrink-0" />
        <span>{label}</span>
        <Icon name="down" size={13} className={cx('shrink-0 transition-transform duration-150', open && 'rotate-180')} />
      </button>
      {pickerOverlay}
    </div>
  );
}

/** Variant 2 compact header icon button for `ListBar` (`icon="arrowsUpDown"`). */
export function SortHeaderButton({
  allowCustomOrder = true,
  sort,
  setSort,
}: {
  allowCustomOrder?: boolean;
  sort: ListSort;
  setSort: (s: ListSort) => void;
}) {
  const { anchorRef, active, arrow, open, togglePicker, pickerOverlay } = useSortPicker({
    allowCustomOrder,
    sort,
    setSort,
    align: 'right',
  });
  const highlighted = sort !== null;
  return (
    <div ref={anchorRef} className="inline-flex">
      <IconButton
        icon="arrowsUpDown"
        size={20}
        label={`Сортировка: ${active.criterion.label}${arrow}`}
        aria-expanded={open}
        onClick={togglePicker}
        className={highlighted ? '!text-accent' : 'text-muted hover:text-fg'}
      />
      {pickerOverlay}
    </div>
  );
}

export function PlaylistOrder({
  tracks,
  editable,
  allowCustomOrder = true,
  pending,
  sort,
  setSort,
  edit,
}: {
  tracks: NdSongOut[];
  editable: boolean;
  allowCustomOrder?: boolean;
  pending?: boolean;
  sort: ListSort;
  setSort: (s: ListSort) => void;
  edit?: () => void;
}) {
  const online = useHubReachable();
  const { anchorRef, active, arrow, open, togglePicker, pickerOverlay, isCustomActive } = useSortPicker({
    allowCustomOrder,
    sort,
    setSort,
    align: 'left',
  });
  const canReorder = Boolean(editable && edit);

  return (
    <div className="flex items-center justify-between gap-x-2 px-4 pb-1.5 text-sm lg:px-6">
      <div ref={anchorRef} className="min-w-0">
        <button
          type="button"
          aria-label={`Сортировка: ${active.criterion.label}${arrow}`}
          aria-expanded={open}
          onClick={togglePicker}
          className={cx(
            'inline-flex min-h-10 max-w-full items-center gap-1.5 rounded-full px-3 py-1.5 text-sm font-medium transition-colors',
            isCustomActive
              ? 'bg-accent/14 text-accent hover:bg-accent/20'
              : 'bg-surface text-muted hover:bg-raised hover:text-fg',
          )}
        >
          <span className="truncate">{active.criterion.label}{arrow}</span>
          <Icon name="down" size={15} className={cx('shrink-0 transition-transform duration-150', open && 'rotate-180')} />
        </button>
      </div>
      {canReorder && (
        <button
          type="button"
          className="inline-flex min-h-10 shrink-0 items-center gap-1.5 rounded-full px-3 py-1.5 font-medium text-muted transition-colors hover:bg-surface hover:text-fg disabled:opacity-45"
          title={!online ? 'Нужна сеть для изменения порядка' : undefined}
          disabled={!online || pending || tracks.some((t) => !t.library_track_id)}
          onClick={edit}
        >
          <Icon name="grip" size={17} />
          <span>Порядок</span>
        </button>
      )}
      {pickerOverlay}
    </div>
  );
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
    <footer ref={footerRef} className="hm-order-actions sticky z-30 mt-2 rounded-2xl border border-line/70 bg-surface/95 px-3 py-1.5 text-sm shadow-xl backdrop-blur-md">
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
