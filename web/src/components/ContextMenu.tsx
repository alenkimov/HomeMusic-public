import { menuLayout } from '../lib/menuLayout';
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { autoUpdate, computePosition, flip, offset, shift, type Placement, type VirtualElement } from '@floating-ui/dom';
import { useBackDismiss } from '../lib/backDismiss';
import { useDesktop } from '../lib/desktop';
import { useSheetSwipeDismiss } from '../lib/topPull';
import { Icon, type IconName } from './Icon';
import { cx } from './ui';

/** One line of a menu: its icon (none — an empty place, so the names stay in one column), its name, the key that
 * does it while the menu is open, and its state — on (the icon is green), done (a ✓ at the end), not possible now
 * (grey, does nothing). No explanations under the names. */
export interface MenuItemSpec {
  children?: (MenuItemSpec | 'sep')[];
  priority?: 'title' | 'cover';
  icon?: IconName;
  /** a picture of its own in place of the icon (a service's logo) */
  glyph?: ReactNode;
  label: string;
  detail?: ReactNode;
  /** what the menu shows and the keyboard presses while it is open: a letter ('Q'), 'Alt+A', 'Del', 'F2' */
  shortcut?: string;
  active?: boolean;
  done?: boolean;
  disabled?: boolean;
  danger?: boolean;
  /** a blue dot after the name: something here wants a look (the artist's ⋯ wears it too) */
  dot?: boolean;
  /** A computer's menu opens this beside the line (under the mouse, a click, →) instead of `onSelect`; a phone's
   * sheet does `onSelect` (a sheet of its own for the same choice). `close` closes the whole menu. */
  submenu?: (close: () => void) => ReactNode;
  onSelect: () => void;
}

/** 'sep' — a line between groups; empty values are skipped, so a menu is written with conditions inline. */
export type MenuEntry = MenuItemSpec | 'sep' | null | false | undefined | '' | 0;

/** What the menu is of: the head of the sheet on a phone (a computer's menu has none — it opens at the thing). */
interface MenuHead {
  title: string;
  sub?: string;
  cover?: ReactNode;
}

/** Where a computer's menu opens: at the mouse (a right click), or under a button (`right`: its right edge). */
export interface MenuAt {
  x: number;
  y: number;
  touch?: boolean;
  right?: boolean;
  focus?: 'title' | 'cover';
}

export function menuPoint(e: Pick<MouseEvent, 'clientX' | 'clientY' | 'target'>): MenuAt {
  const el = e.target instanceof Element ? e.target : null;
  const cover = el?.closest('img, [role="img"], [data-menu-cover], .hm-art, .hm-record-art, .hm-portrait');
  const title = el?.closest('[data-menu-title], h1, h2, h3, .truncate, a') || el?.childElementCount === 0 && el.textContent?.trim();
  return { x: e.clientX, y: e.clientY, focus: cover ? 'cover' : title ? 'title' : undefined };
}

export const menuAtButton = (el: Element): MenuAt => {
  const r = el.getBoundingClientRect();
  return { x: r.right, y: r.bottom + 4, right: true };
};

/** A menu of a page or a card: `open` is drawn while `shown`. `fromButton` — the ⋯ (under it on a computer),
 * `fromMouse` — a right click (at the mouse; a field keeps its own menu). */
export function useContextMenu() {
  // undefined — closed; null — open as a sheet
  const [at, setAt] = useState<MenuAt | null | undefined>(undefined);
  return {
    shown: at !== undefined,
    at: at ?? null,
    fromButton: (e: { currentTarget: Element }) => setAt(menuAtButton(e.currentTarget)),
    fromMouse: (e: ReactMouseEvent) => {
      if (typing(e.target)) return;
      e.preventDefault();
      e.stopPropagation();
      setAt(menuPoint(e));
    },
    /** from `menuPressProps`: at the mouse, or a sheet (a finger held) */
    openAt: (where?: MenuAt) => setAt(where ?? null),
    close: () => setAt(undefined),
  };
}

/** Does this key press a shortcut? By the key's place, not its letter: the same with a Russian layout. */
function pressed(shortcut: string, e: KeyboardEvent): boolean {
  const parts = shortcut.split('+');
  const key = parts[parts.length - 1];
  const alt = parts.includes('Alt');
  if (alt !== e.altKey || e.ctrlKey || e.metaKey) return false;
  if (key === 'Del') return e.key === 'Delete' || e.key === 'Backspace';
  if (/^F\d+$/.test(key)) return e.key === key;
  return key.length === 1 && e.code === `Key${key.toUpperCase()}`;
}

const typing = (el: EventTarget | null) => el instanceof HTMLElement && !!el.closest('input, textarea, [contenteditable=true]');

/** The lines of a panel that the arrows walk. */
const walkable = (el: HTMLElement | null) => [...(el?.querySelectorAll<HTMLElement>('[role=menuitem]:not([aria-disabled=true])') ?? [])];

function walk(panel: HTMLElement | null, down: boolean) {
  const buttons = walkable(panel);
  if (!buttons.length) return;
  const now = buttons.indexOf(document.activeElement as HTMLElement);
  const next = now < 0 ? (down ? 0 : buttons.length - 1) : (now + (down ? 1 : -1) + buttons.length) % buttons.length;
  buttons[next].focus();
}

/** A menu of a thing (a track, an album, a playlist): at the mouse on a computer, a sheet from below elsewhere. The
 * same lines both ways. Escape, a click outside or the choice itself close it; the arrows and Enter walk it, → and ←
 * go into a submenu and out of it, and the shortcuts shown work while it is open. */
export function ContextMenu({ at, head, entries, onClose }: { at?: MenuAt | null; head: MenuHead; entries: readonly MenuEntry[]; onClose: () => void }) {
  const desktop = useDesktop();
  const popover = desktop && !!at && !at.touch;
  const { items, commands } = menuLayout(entries, at?.focus);
  const box = useRef<HTMLDivElement>(null);
  const subBox = useRef<HTMLDivElement>(null);
  const mobileList = useRef<HTMLDivElement>(null);
  const mobileBackdrop = useRef<HTMLButtonElement>(null);
  useSheetSwipeDismiss({ enabled: !popover, sheetRef: box, scrollRef: mobileList, backdropRef: mobileBackdrop, onClose });
  // the line whose submenu is open, and where that line is
  const [sub, setSub] = useState<{ label: string; row: Element } | null>(null);
  const subItem = sub ? items.find((it): it is MenuItemSpec => it !== 'sep' && it.label === sub.label) : undefined;
  const mobileGroup = !popover && subItem?.children ? subItem : null;
  const hoverTimer = useRef<number | undefined>(undefined);
  const cancelHover = () => window.clearTimeout(hoverTimer.current);
  useEffect(() => cancelHover, []);
  useBackDismiss(true, onClose, mobileGroup ? () => setSub(null) : undefined);
  const openSub = (it: MenuItemSpec, row: Element | null, focus = false) => {
    cancelHover();
    if (!row) return;
    setSub({ label: it.label, row });
    if (focus) requestAnimationFrame(() => walkable(subBox.current)[0]?.focus());
  };
  const run = (it: MenuItemSpec, row?: Element | null) => {
    if (it.disabled) return;
    cancelHover();
    if (it.children || (popover && it.submenu)) return openSub(it, row ?? box.current?.querySelector(`[data-label="${CSS.escape(it.label)}"]`) ?? null, !row || row.matches(':focus-visible'));
    onClose();
    it.onSelect();
  };

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing) return;
      if (e.key === 'Escape' || e.key.startsWith('Arrow') || e.key === 'Home' || e.key === 'End') cancelHover();
      if (e.key === 'Escape' || (e.key === 'ArrowLeft' && mobileGroup)) {
        e.preventDefault();
        if (sub) {
          setSub(null);
          (box.current?.querySelector<HTMLElement>(`[data-label="${CSS.escape(sub.label)}"]`))?.focus();
        } else onClose();
        return;
      }
      if (typing(e.target) && (box.current?.contains(e.target as Node) || subBox.current?.contains(e.target as Node))) return; // a field of a submenu (the search of playlists) takes the keys
      const inSub = !!sub && !!subBox.current?.contains(document.activeElement);
      if (sub && !inSub && !mobileGroup && ['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) setSub(null);
      if (e.key === 'Home' || e.key === 'End') {
        e.preventDefault();
        walkable(inSub ? subBox.current : box.current).at(e.key === 'Home' ? 0 : -1)?.focus();
        return;
      }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        walk(inSub ? subBox.current : box.current, e.key === 'ArrowDown');
        return;
      }
      if (e.key === 'ArrowLeft' && sub) {
        e.preventDefault();
        (box.current?.querySelector<HTMLElement>(`[data-label="${CSS.escape(sub!.label)}"]`))?.focus();
        setSub(null);
        return;
      }
      if (e.key === 'ArrowRight' && !inSub) {
        const focused = document.activeElement as HTMLElement | null;
        const it = items.find((x): x is MenuItemSpec => x !== 'sep' && x.label === focused?.dataset.label);
        if (it?.children || (it?.submenu && popover)) {
          e.preventDefault();
          openSub(it, focused, true);
        }
        return;
      }
      if (inSub && !subItem?.children) return;
      const hit = commands.find((it) => !!it.shortcut && !it.disabled && pressed(it.shortcut, e));
      if (hit) {
        e.preventDefault();
        run(hit);
      }
    };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  });

  const renderLines = (rows: typeof items, nested = false) => rows.map((it, i) =>
    it === 'sep' ? (
      <div key={`sep${i}`} role="separator" className={cx('h-px bg-line', popover ? 'mx-2 my-1' : 'mx-4 my-1')} />
    ) : (
      <MenuLine
        key={it.label}
        item={it}
        big={!popover}
        open={sub?.label === it.label}
        onRun={(row) => run(it, row)}
        onHover={popover && !nested ? (row) => {
          cancelHover();
          if (sub?.row === row) return;
          const show = (it.children || it.submenu) && !it.disabled;
          if (!show && !sub) return;
          hoverTimer.current = window.setTimeout(() => {
            if (!row.isConnected) return;
            if (show) openSub(it, row);
            else setSub(null);
          }, show ? 110 : 200);
        } : undefined}
      />
    ),
  );

  const list = renderLines(mobileGroup?.children ?? items);
  if (popover) {
    return (
      <Popover at={at!} label={head.title} box={box} onClose={onClose}
        wide={items.some((item) => item !== 'sep' && !!item.detail)}
        submenu={sub?.row.isConnected && subItem ? {
          row: sub.row, label: subItem.label, box: subBox,
          content: subItem.children
            ? <div className="min-h-0 overflow-y-auto overscroll-contain">{renderLines(subItem.children, true)}</div>
            : subItem.submenu?.(onClose),
          onEnter: cancelHover,
        } : null}>
        {list}
      </Popover>
    );
  }

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-end justify-center overflow-hidden overscroll-contain" role="dialog" aria-modal="true" aria-label={head.title}>
      <button ref={mobileBackdrop} type="button" aria-label="Закрыть" className="absolute inset-0 touch-none overflow-hidden overscroll-contain bg-black/70" onClick={onClose} />
      <div ref={box} role="menu" className="anim-up pb-safe relative flex max-h-[85dvh] w-full max-w-lg flex-col overflow-hidden overscroll-contain rounded-t-2xl bg-surface">
        <div className="touch-none">
          <div className="flex justify-center pb-1 pt-2" aria-hidden="true">
            <span className="h-1 w-9 rounded-full bg-line" />
          </div>
          <div className="flex items-center gap-3 border-b border-line px-4 pb-3 pt-1">
            {mobileGroup ? <button type="button" className="-ml-2 grid size-11 place-items-center" aria-label="Назад" onClick={() => setSub(null)}>
              <Icon name="back" size={22} />
            </button> : head.cover}
            <span className="min-w-0">
              <span className="block truncate font-semibold">{mobileGroup?.label ?? head.title}</span>
              {(mobileGroup || head.sub) && <span className="block truncate text-[13px] text-muted">{mobileGroup ? head.title : head.sub}</span>}
            </span>
          </div>
        </div>
        <div ref={mobileList} key={mobileGroup?.label ?? "root"} className="min-h-0 flex-1 overflow-y-auto overscroll-contain py-1">{list}</div>
      </div>
    </div>,
    document.body,
  );
}

type MenuPosition = { left: number; top: number };
const MENU_GAP = 8;
const UNMEASURED: MenuPosition = { left: -9999, top: 0 };

function useFloatingPosition(
  box: RefObject<HTMLDivElement | null>,
  reference: VirtualElement,
  placement: Placement,
  mainOffset = 0,
  crossOffset = 0,
  watch?: Element | null,
) {
  const [place, setPlace] = useState<MenuPosition>(UNMEASURED);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    let active = true;
    const update = () => {
      void computePosition(reference, el, {
        strategy: 'fixed',
        placement,
        middleware: [
          ...(mainOffset || crossOffset ? [offset({ mainAxis: mainOffset, crossAxis: crossOffset })] : []),
          flip({ padding: MENU_GAP }),
          shift({ padding: MENU_GAP, crossAxis: true }),
        ],
      }).then(({ x, y }) => {
        if (!active) return;
        const left = Math.round(x);
        const top = Math.round(y);
        setPlace((old) => (old.left === left && old.top === top ? old : { left, top }));
      });
    };
    const cleanup = autoUpdate(watch ?? reference, el, update);
    return () => {
      active = false;
      cleanup();
    };
  }, [box, reference, placement, mainOffset, crossOffset, watch]);
  return place;
}

/** A computer's menu: at the point, kept inside the window via Floating UI, scrolled when taller than viewport. */
function Popover({ at, label, box, onClose, children, wide, submenu }: {
  at: MenuAt;
  label: string;
  box: RefObject<HTMLDivElement | null>;
  onClose: () => void;
  children: ReactNode;
  wide: boolean;
  submenu: { row: Element; box: RefObject<HTMLDivElement | null>; label: string; onEnter: () => void; content: ReactNode } | null;
}) {
  const reference = useMemo<VirtualElement>(() => ({
    getBoundingClientRect: () => ({ width: 0, height: 0, x: at.x, y: at.y, top: at.y, left: at.x, right: at.x, bottom: at.y }),
  }), [at.x, at.y]);
  const style = useFloatingPosition(box, reference, at.right ? 'bottom-end' : 'bottom-start');
  return createPortal(
    <div data-scroll-lock className="contents">
      <div
        className="fixed inset-0 z-50 overflow-hidden overscroll-contain"
        onMouseDown={onClose}
        onContextMenu={(e) => {
          e.preventDefault();
          onClose();
        }}
      />
      <div
        ref={box}
        role="menu"
        aria-label={label}
        className={cx('fixed z-50 max-h-[calc(100dvh-16px)] max-w-[calc(100vw-1rem)] overflow-y-auto overscroll-contain rounded-xl bg-raised p-1 text-sm shadow-lg',
          wide ? 'w-[22rem]' : 'w-72')}
        style={style}
        onContextMenu={(e) => e.preventDefault()}
      >
        {children}
      </div>
      {submenu && <SubPanel row={submenu.row} parent={box} box={submenu.box} label={submenu.label} onEnter={submenu.onEnter}>
        {submenu.content}
      </SubPanel>}
    </div>,
    document.body,
  );
}

/** The submenu beside its line: to the right of the menu, flipped to the left when the window ends there. */
function SubPanel({ row, parent, box, label, children, onEnter }: {
  onEnter: () => void;
  row: Element;
  parent: RefObject<HTMLDivElement | null>;
  box: RefObject<HTMLDivElement | null>;
  label: string;
  children: ReactNode;
}) {
  const reference = useMemo<VirtualElement>(() => ({
    getBoundingClientRect: () => {
      const p = parent.current?.getBoundingClientRect();
      const r = row.getBoundingClientRect();
      if (!p) return r;
      return {
        width: p.width,
        height: r.height,
        x: p.left,
        y: r.top,
        top: r.top,
        left: p.left,
        right: p.right,
        bottom: r.bottom,
      };
    },
    contextElement: row,
  }), [row, parent]);
  const style = useFloatingPosition(box, reference, 'right-start', 4, -4, row);
  return (
    <div
      ref={box}
      role="menu"
      aria-label={label}
      className="fixed z-50 flex max-h-[min(28rem,calc(100dvh-16px))] w-72 max-w-[calc(100vw-1rem)] flex-col overflow-hidden rounded-xl bg-raised p-1 text-sm shadow-lg"
      style={style}
      onMouseEnter={onEnter}
      onMouseDown={(e) => e.stopPropagation()}
      onContextMenu={(e) => e.preventDefault()}
    >
      {children}
    </div>
  );
}

export function MenuDetailBadge({ text, title }: { text?: string | null; title?: string }) {
  return text ? <span title={title} className="min-w-0 truncate rounded-full bg-fg/10 px-2 py-0.5 text-xs text-muted">{text}</span> : null;
}

/** A line of a menu as a submenu draws its own: the same look as the menu's. */
export function MenuLine({ item, big = false, open = false, onRun, onHover }: { item: Omit<MenuItemSpec, 'onSelect'>; big?: boolean; open?: boolean; onRun: (row: HTMLElement) => void; onHover?: (row: HTMLElement) => void }) {
  const tone = item.disabled ? 'text-dim' : item.danger ? 'text-danger' : '';
  const iconTone = item.active ? 'text-accent' : item.disabled ? 'text-dim' : item.danger ? 'text-danger' : 'text-muted';
  const more = !!item.children || (!!item.submenu && !big);
  return (
    <button
      type="button"
      role="menuitem"
      data-label={item.label}
      aria-disabled={item.disabled || undefined}
      aria-checked={item.done || undefined}
      aria-haspopup={more ? 'menu' : undefined}
      aria-expanded={more ? open : undefined}
      onClick={(e) => onRun(e.currentTarget)}
      onMouseEnter={onHover ? (e) => onHover(e.currentTarget) : undefined}
      className={cx(
        'flex w-full shrink-0 items-center text-left outline-none transition-colors duration-150',
        big ? 'min-h-12 gap-4 px-4 text-[15px]' : 'h-9 gap-2.5 rounded-md px-2.5',
        item.disabled
          ? 'cursor-default'
          : item.danger
            ? 'hover:bg-danger/14 focus-visible:bg-danger/14 active:bg-danger/20'
            : 'hover:bg-fg/10 focus-visible:bg-fg/10 active:bg-fg/[0.16]',
        open && 'bg-fg/10',
        tone,
      )}
    >
      {item.glyph ? <span className={cx('flex shrink-0 justify-center', big ? 'w-[22px]' : 'w-[18px]')}>{item.glyph}</span>
        : item.icon ? <Icon name={item.icon} size={big ? 22 : 17} className={cx('shrink-0', iconTone)} /> : <span className={cx('shrink-0', big ? 'w-[22px]' : 'w-[18px]')} />}
      <span className="flex min-w-0 flex-1 items-center gap-2">
        <span className={cx('truncate', !!item.detail && 'shrink-0')}>{item.label}</span>
        {item.dot && <span aria-hidden="true" className="h-2 w-2 shrink-0 rounded-full bg-ai" />}
        {item.detail && <span className="ml-auto flex min-w-0 items-center">{item.detail}</span>}
      </span>
      {item.shortcut && !big && <span className="shrink-0 text-xs text-muted">{item.shortcut}</span>}
      {item.done && <Icon name="check" size={big ? 20 : 18} stroke={3} className="shrink-0 text-accent" />}
      {more && <Icon name="chevron" size={16} className="shrink-0 text-muted" />}
    </button>
  );
}

const HOLD_MS = 500;
let holdTimer = 0;
let holdFrom: { x: number; y: number } | null = null;
let holdTouch = false; // the press under way is a finger's
let held = false; // the press became the menu: the click that ends it does nothing

/** What a thing with a menu gets to open it the other ways: the right button (a menu at the mouse), or a finger held
 * on it for half a second (a sheet; a phone's browser that sends no `contextmenu` for it too). A finger that moves
 * — a scroll, a swipe — opens nothing. */
export function menuPressProps(open: (at?: MenuAt) => void) {
  const drop = () => {
    window.clearTimeout(holdTimer);
    holdFrom = null;
  };
  const moved = (x: number, y: number) => {
    if (holdFrom && Math.hypot(x - holdFrom.x, y - holdFrom.y) > 10) drop();
  };
  return {
    'data-menu-trigger': '',
    onContextMenu: (e: ReactMouseEvent) => {
      if (typing(e.target)) return;
      e.preventDefault();
      e.stopPropagation();
      if (holdTouch && (e.nativeEvent as PointerEvent).pointerType !== 'mouse') return; // a finger: the hold itself opens the menu
      open(menuPoint(e));
    },
    onPointerDown: (e: ReactPointerEvent) => {
      if (typing(e.target) || (e.target as Element).closest('[data-menu-trigger]') !== e.currentTarget) return;
      drop();
      held = false;
      holdTouch = e.pointerType !== 'mouse';
      if (!holdTouch || !e.isPrimary || e.button !== 0) return;
      const element = e.currentTarget;
      const point = { ...menuPoint(e), touch: true };
      holdFrom = point;
      window.clearTimeout(holdTimer);
      holdTimer = window.setTimeout(() => {
        if (!element.isConnected) return;
        held = true;
        holdFrom = null;
        navigator.vibrate?.(10);
        open(point);
      }, HOLD_MS);
    },
    onPointerMove: (e: ReactPointerEvent) => moved(e.clientX, e.clientY),
    onPointerUp: drop,
    onPointerCancel: drop,
    onClickCapture: (e: ReactMouseEvent) => {
      if (!held) return;
      held = false;
      e.preventDefault();
      e.stopPropagation();
    },
  };
}
