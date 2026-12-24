import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
} from 'react';
import { Icon } from './Icon';
import { IconButton, cx } from './ui';

export type SortDirection = 'asc' | 'desc';

export interface SortState {
  colId: string;
  dir: SortDirection;
}

export interface DataColumn<T> {
  id: string;
  header: string;
  /** CSS width token for `<col>` in `table-fixed` (e.g. `'180px'`, `'120px'`); omit on the fluid primary column. */
  width?: string;
  /** Responsive threshold (`ResizeObserver` container inline-size) below which the column & its `<col>` drop synchronously. */
  hideBelowPx?: number;
  /** Hide technical IDs / hashes by default (`TL-13`); users can enable them via right-click on the table header. */
  defaultHidden?: boolean;
  /** Primary human columns cannot be hidden from the right-click column menu. */
  cannotHide?: boolean;
  /** Sort key extractor (`number` for sizes/timestamps/counts, `string` for Russian collator text). */
  sortValue?: (row: T) => number | string | null | undefined;
  /** Pure action column whose contents reveal on row `:hover` / `:focus-within` (`TL-04`). */
  hoverActions?: boolean;
  numeric?: boolean;
  render: (row: T) => ReactNode;
}

const ruCollator = new Intl.Collator('ru', { numeric: true, sensitivity: 'base' });

export function nextSortState(current: SortState | null, colId: string): SortState | null {
  if (!current || current.colId !== colId) return { colId, dir: 'asc' };
  if (current.dir === 'asc') return { colId, dir: 'desc' };
  return null;
}

export function filterVisibleColumns<T>(
  columns: readonly DataColumn<T>[],
  hiddenIds: ReadonlySet<string>,
  containerWidth: number,
): DataColumn<T>[] {
  return columns.filter((col) => {
    if (!col.cannotHide && hiddenIds.has(col.id)) return false;
    if (col.hideBelowPx != null && containerWidth > 0 && containerWidth < col.hideBelowPx) return false;
    return true;
  });
}

export function sortTableRows<T>(
  rows: readonly T[],
  columns: readonly DataColumn<T>[],
  sort: SortState | null,
): T[] {
  if (!sort) return [...rows];
  const col = columns.find((c) => c.id === sort.colId);
  if (!col?.sortValue) return [...rows];
  const getVal = col.sortValue;
  const factor = sort.dir === 'asc' ? 1 : -1;
  return [...rows].sort((a, b) => {
    const va = getVal(a);
    const vb = getVal(b);
    if (va == null && vb == null) return 0;
    if (va == null) return 1;
    if (vb == null) return -1;
    if (typeof va === 'number' && typeof vb === 'number') {
      return (va - vb) * factor;
    }
    return ruCollator.compare(String(va), String(vb)) * factor;
  });
}

export function DataTable<T>({
  caption,
  rows,
  columns,
  rowKey,
  selectedKey,
  onRowClick,
  emptyState,
  initialSort = null,
}: {
  caption: string;
  rows: readonly T[];
  columns: readonly DataColumn<T>[];
  rowKey: (row: T) => string;
  selectedKey?: string | null;
  onRowClick?: (row: T) => void;
  emptyState?: ReactNode;
  initialSort?: SortState | null;
}) {
  const captionId = useId();
  const wrapperRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const [containerWidth, setContainerWidth] = useState<number>(0);
  const [sort, setSort] = useState<SortState | null>(initialSort);
  const [hiddenIds, setHiddenIds] = useState<Set<string>>(
    () => new Set(columns.filter((c) => c.defaultHidden && !c.cannotHide).map((c) => c.id)),
  );
  const [colMenu, setColMenu] = useState<{ x: number; y: number } | null>(null);
  const [announcement, setAnnouncement] = useState('');

  useEffect(() => {
    const el = wrapperRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    setContainerWidth(el.clientWidth);
    const ro = new ResizeObserver((entries) => {
      const entry = entries[entries.length - 1];
      if (entry) {
        const w = entry.contentBoxSize?.[0]?.inlineSize ?? el.clientWidth;
        setContainerWidth(Math.round(w));
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    if (!colMenu) return;
    const close = (e: MouseEvent) => {
      if (menuRef.current && e.target instanceof Node && menuRef.current.contains(e.target)) return;
      setColMenu(null);
    };
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setColMenu(null);
    };
    window.addEventListener('mousedown', close);
    window.addEventListener('keydown', onEsc);
    return () => {
      window.removeEventListener('mousedown', close);
      window.removeEventListener('keydown', onEsc);
    };
  }, [colMenu]);

  const visibleCols = useMemo(
    () => filterVisibleColumns(columns, hiddenIds, containerWidth),
    [columns, hiddenIds, containerWidth],
  );

  const sortedRows = useMemo(() => sortTableRows(rows, columns, sort), [rows, columns, sort]);

  const handleSort = (col: DataColumn<T>) => {
    if (!col.sortValue) return;
    const next = nextSortState(sort, col.id);
    setSort(next);
    if (!next) {
      setAnnouncement(`Сортировка по столбцу «${col.header}» сброшена`);
    } else {
      const dirWord = next.dir === 'asc' ? 'по возрастанию' : 'по убыванию';
      setAnnouncement(`Отсортировано по столбцу «${col.header}» ${dirWord}`);
    }
  };

  const handleHeaderContext = (e: ReactMouseEvent<HTMLTableSectionElement>) => {
    const toggleable = columns.filter((c) => !c.cannotHide);
    if (toggleable.length === 0) return;
    e.preventDefault();
    const rect = wrapperRef.current?.getBoundingClientRect();
    const x = rect ? Math.min(e.clientX - rect.left, Math.max(0, rect.width - 220)) : 12;
    const y = rect ? Math.max(36, e.clientY - rect.top) : 36;
    setColMenu({ x, y });
  };

  const toggleColumn = (colId: string) => {
    setHiddenIds((prev) => {
      const next = new Set(prev);
      if (next.has(colId)) next.delete(colId);
      else next.add(colId);
      return next;
    });
  };

  const handleRowKeyDown = (e: ReactKeyboardEvent<HTMLTableRowElement>, row: T) => {
    if (!onRowClick) return;
    if (e.key === 'Enter' || e.key === ' ') {
      if (e.target !== e.currentTarget) return;
      e.preventDefault();
      onRowClick(row);
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      const tr = e.currentTarget;
      const sibling = e.key === 'ArrowDown' ? tr.nextElementSibling : tr.previousElementSibling;
      if (sibling instanceof HTMLElement) {
        e.preventDefault();
        sibling.focus();
      }
    }
  };

  if (rows.length === 0 && emptyState) {
    return <div ref={wrapperRef} className="w-full">{emptyState}</div>;
  }

  return (
    <div
      ref={wrapperRef}
      role="region"
      aria-labelledby={captionId}
      className="relative w-full overflow-hidden rounded-xl border border-line/70 bg-surface"
    >
      <div role="status" className="sr-only">{announcement}</div>
      <table className="w-full table-fixed border-collapse text-left text-[13px]">
        <caption id={captionId} className="sr-only">{caption}</caption>
        <colgroup>
          {visibleCols.map((col) => (
            <col key={col.id} style={col.width ? { width: col.width } : undefined} />
          ))}
        </colgroup>
        <thead
          onContextMenu={handleHeaderContext}
          className="sticky top-0 z-10 border-b border-line bg-surface text-[11px] font-semibold tracking-wider text-muted uppercase select-none"
        >
          <tr>
            {visibleCols.map((col) => {
              const isSorted = sort?.colId === col.id;
              const ariaSort = isSorted ? (sort.dir === 'asc' ? 'ascending' : 'descending') : undefined;
              return (
                <th
                  key={col.id}
                  scope="col"
                  aria-sort={ariaSort}
                  className={cx('overflow-hidden', col.sortValue ? 'p-0' : 'px-3 py-2.5')}
                >
                  {col.sortValue ? (
                    <button
                      type="button"
                      aria-description="Сортируемый столбец"
                      onClick={() => handleSort(col)}
                      className="flex min-h-9 w-full items-center gap-1 overflow-hidden px-3 py-2 text-left text-[11px] font-semibold tracking-wider text-muted uppercase transition-colors hover:text-fg focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent"
                    >
                      <span className="truncate">{col.header}</span>
                      {isSorted && (
                        <Icon
                          name="down"
                          size={12}
                          className={cx('shrink-0 text-fg transition-transform', sort.dir === 'asc' && 'rotate-180')}
                        />
                      )}
                    </button>
                  ) : (
                    <span className="block truncate">{col.header}</span>
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {sortedRows.map((row) => {
            const key = rowKey(row);
            const selected = selectedKey != null && selectedKey === key;
            return (
              <tr
                key={key}
                tabIndex={onRowClick ? 0 : undefined}
                onClick={onRowClick ? () => onRowClick(row) : undefined}
                onKeyDown={onRowClick ? (e) => handleRowKeyDown(e, row) : undefined}
                className={cx(
                  'group h-10 border-b border-line/60 transition-colors last:border-b-0',
                  onRowClick && 'cursor-pointer focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent',
                  selected ? 'bg-accent/[0.10]' : 'hover:bg-fg/[0.04]',
                )}
              >
                {visibleCols.map((col) => (
                  <td
                    key={col.id}
                    className={cx(
                      'overflow-hidden px-3 py-2 align-middle',
                      col.numeric && 'tabular-nums whitespace-nowrap',
                    )}
                  >
                    {col.hoverActions ? (
                      <div
                        onClick={(e) => e.stopPropagation()}
                        className="flex items-center justify-end gap-1 opacity-100 transition-opacity sm:opacity-0 sm:group-focus-within:opacity-100 sm:group-hover:opacity-100"
                      >
                        {col.render(row)}
                      </div>
                    ) : (
                      <div className="min-w-0 truncate">{col.render(row)}</div>
                    )}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>

      {colMenu && (
        <div
          ref={menuRef}
          role="menu"
          aria-label="Видимость столбцов"
          style={{ left: colMenu.x, top: colMenu.y }}
          className="absolute z-30 min-w-52 rounded-xl border border-line bg-raised p-1.5 shadow-xl"
        >
          <p className="px-2.5 py-1 text-[11px] font-semibold tracking-wider text-dim uppercase">Столбцы таблицы</p>
          {columns.filter((c) => !c.cannotHide).map((col) => {
            const shown = !hiddenIds.has(col.id);
            return (
              <button
                key={col.id}
                type="button"
                role="menuitemcheckbox"
                aria-checked={shown}
                onClick={() => toggleColumn(col.id)}
                className="flex min-h-9 w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-[13px] text-fg hover:bg-fg/[0.08]"
              >
                <span className="truncate">{col.header}</span>
                {shown && <Icon name="check" size={15} className="shrink-0 text-accent" />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** Right-side slide-over Inspector Drawer (`480–520px`, `TL-05`) built on top-layer native `<dialog>`. */
export function InspectorDrawer({
  open,
  onClose,
  title,
  subtitle,
  children,
  footer,
}: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  subtitle?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
}) {
  const headingId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (open) {
      if (!dlg.open) dlg.showModal();
    } else if (dlg.open) {
      dlg.close();
    }
  }, [open]);

  if (!open) return null;

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={headingId}
      onClose={onClose}
      onClick={(e) => {
        if (panelRef.current && e.target instanceof Node && !panelRef.current.contains(e.target)) {
          onClose();
        }
      }}
      className="fixed inset-0 m-0 h-dvh max-h-none w-dvw max-w-none overflow-hidden border-0 bg-transparent p-0 text-fg overscroll-contain backdrop:bg-black/60 backdrop:overscroll-contain"
    >
      <div className="flex h-full w-full justify-end">
        <div
          ref={panelRef}
          className="flex h-full w-full max-w-[500px] flex-col border-l border-line bg-surface shadow-2xl overscroll-contain"
        >
          <div className="flex items-center gap-2 border-b border-line px-4 py-3">
            <div className="min-w-0 flex-1">
              <h1 id={headingId} className="truncate text-base font-bold">{title}</h1>
              {subtitle && <div className="truncate text-xs text-muted">{subtitle}</div>}
            </div>
            <IconButton icon="x" label="Закрыть панель" onClick={onClose} autoFocus />
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4 overscroll-contain">{children}</div>
          {footer && <div className="border-t border-line px-4 py-3">{footer}</div>}
        </div>
      </div>
    </dialog>
  );
}
