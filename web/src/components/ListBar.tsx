import { useEffect, useRef, useState, type ReactNode, type RefObject } from 'react';
import { OfflineButton } from './Offline';
import { createPortal } from 'react-dom';
import type { TrackOut } from '../api/types';
import { useDesktop } from '../lib/desktop';
import { useClaimMobileSearch, useMobileKeyboardOpen } from '../lib/mobileSearch';
import { isNativeIos } from '../lib/nativeIos';
import { goBack } from '../lib/router';
import { filterActive } from '../lib/tags';
import { Icon, type IconName } from './Icon';
import { SearchDockContext, type ListSearch } from './ListSearch';
import { PlayPair } from './PageHero';
import { TagFilterBody, type ListTags } from './Tags';
import { Button, IconButton, PageBar, Sheet, cx, iconButtonClass } from './ui';

/** The list's head has gone up under the bar: its name (`data-list-title` of `Hero`) is not seen any more. */
function useHeadGone(bar: RefObject<HTMLElement | null>): boolean {
  const [gone, setGone] = useState(false);
  useEffect(() => {
    const look = () => {
      const header = bar.current;
      if (!header) return;
      const name = header.closest('main')?.querySelector('[data-list-title]');
      setGone(!!name && name.getBoundingClientRect().bottom < header.getBoundingClientRect().bottom);
    };
    look();
    window.addEventListener('scroll', look, { passive: true });
    window.addEventListener('resize', look);
    return () => {
      window.removeEventListener('scroll', look);
      window.removeEventListener('resize', look);
    };
  }, [bar]);
  return gone;
}

/** How much of the layout viewport's bottom sits below the visual viewport (Safari browser keyboard offset; 0 on
 * Android `resizes-content` and native iOS `WKWebView` where `webBottomConstraint` resizes the view directly). */
function useKeyboard(): number {
  const [h, setH] = useState(0);
  useEffect(() => {
    if (isNativeIos()) return;
    const vv = window.visualViewport;
    if (!vv) return;
    const look = () => setH(Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop)));
    look();
    vv.addEventListener('resize', look);
    vv.addEventListener('scroll', look);
    window.addEventListener('scroll', look, { passive: true });
    return () => {
      vv.removeEventListener('resize', look);
      vv.removeEventListener('scroll', look);
      window.removeEventListener('scroll', look);
    };
  }, []);
  return h;
}

/** Bottom search bar for phones: pill input + circular close button right above the keyboard (or docked at the
 * bottom edge once the keyboard collapses). Automatically blurs the input as soon as the user starts scrolling the
 * results list so the keyboard folds away cleanly. */
function SearchDock({ onClose, children }: { onClose: () => void; children: ReactNode }) {
  const keyboard = useKeyboard();
  const kbOpen = useMobileKeyboardOpen();
  const nativeIos = isNativeIos();
  const dockRef = useRef<HTMLDivElement>(null);

  // Collapse the keyboard as soon as the user drags/scrolls the results list outside the dock.
  useEffect(() => {
    let startY: number | null = null;
    const blurIfFocused = () => {
      const active = document.activeElement;
      if (active instanceof HTMLElement && dockRef.current?.contains(active)) active.blur();
    };
    const onTouchStart = (e: TouchEvent) => {
      const target = e.target;
      if (target instanceof Node && dockRef.current?.contains(target)) {
        startY = null;
        return;
      }
      startY = e.touches[0]?.clientY ?? null;
    };
    const onTouchMove = (e: TouchEvent) => {
      if (startY === null) return;
      const y = e.touches[0]?.clientY;
      if (y !== undefined && Math.abs(y - startY) >= 10) {
        startY = null;
        blurIfFocused();
      }
    };
    const onTouchEnd = () => { startY = null; };
    const onWheel = (e: WheelEvent) => {
      const target = e.target;
      if (target instanceof Node && dockRef.current?.contains(target)) return;
      blurIfFocused();
    };
    window.addEventListener('touchstart', onTouchStart, { passive: true });
    window.addEventListener('touchmove', onTouchMove, { passive: true });
    window.addEventListener('touchend', onTouchEnd, { passive: true });
    window.addEventListener('touchcancel', onTouchEnd, { passive: true });
    window.addEventListener('wheel', onWheel, { passive: true });
    return () => {
      window.removeEventListener('touchstart', onTouchStart);
      window.removeEventListener('touchmove', onTouchMove);
      window.removeEventListener('touchend', onTouchEnd);
      window.removeEventListener('touchcancel', onTouchEnd);
      window.removeEventListener('wheel', onWheel);
    };
  }, []);

  const translateY = nativeIos ? 0 : keyboard;
  const raised = nativeIos ? kbOpen : keyboard > 40;
  return createPortal(
    <div
      ref={dockRef}
      style={translateY > 40 ? { transform: `translate3d(0, -${translateY}px, 0)` } : undefined}
      className={cx(
        'pointer-events-none fixed inset-x-0 bottom-0 z-40 px-3 pt-3',
        raised ? 'pb-2' : 'pb-[max(12px,var(--hm-safe-bottom,env(safe-area-inset-bottom)))]',
      )}
    >
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 bottom-0 -z-10 h-24 bg-gradient-to-t from-bg via-bg/85 to-transparent"
      />
      <div className="pointer-events-auto mx-auto flex max-w-(--app-w) items-center gap-2">
        <SearchDockContext.Provider value={true}>{children}</SearchDockContext.Provider>
        <button
          type="button"
          aria-label="Закрыть поиск"
          title="Закрыть поиск"
          onClick={onClose}
          className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full border border-fg/12 bg-raised/92 text-fg shadow-[0_8px_28px_rgba(0,0,0,0.45)] backdrop-blur-2xl transition active:scale-95"
        >
          <Icon name="x" size={19} />
        </button>
      </div>
    </div>,
    document.body,
  );
}

/** A mark of the bar with a window of the list's own behind it (`extra` of `ListBar`: «Режим микса», the issues of
 * «Открытия недели»): a sheet on a phone, a small window by the mark on a computer. */
export function BarWindow({ icon, label, children }: { icon: IconName; label: string; children: ReactNode }) {
  const desktop = useDesktop();
  const [open, setOpen] = useState(false);
  return (
    <>
      <IconButton icon={icon} label={label} aria-pressed={open} onClick={() => setOpen((v) => !v)} />
      {open && desktop && (
        <div data-scroll-lock className="contents">
          <button type="button" aria-label="Закрыть" className="fixed inset-0 z-10 cursor-default overflow-hidden overscroll-contain" onClick={() => setOpen(false)} />
          <div className="anim-up absolute right-4 top-full z-20 w-96 max-w-[calc(100vw-2rem)] overflow-hidden overscroll-contain rounded-xl bg-raised p-4 shadow-2xl" role="dialog" aria-label={label}>
            <div className="pb-2 font-bold">{label}</div>
            {children}
          </div>
        </div>
      )}
      {/* beside the page, not in the bar: the bar is a layer of its own, under the player and the tabs */}
      {!desktop &&
        createPortal(
          <Sheet open={open} onClose={() => setOpen(false)} title={label}>
            {children}
          </Sheet>,
          document.body,
        )}
    </>
  );
}

/** Inline desktop tags panel rendered directly beside the playlist cover inside `Hero`. */
export function InlineTagsPanel({ tags, onClose }: { tags: ListTags; onClose: () => void }) {
  const narrowed = filterActive(tags.filter);
  return (
    <div className="rounded-xl border border-line/70 bg-surface/90 p-4" role="region" aria-label="Фильтр по тегам">
      <div className="mb-3 flex items-center justify-between gap-2">
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
          <span className="text-sm font-semibold">Теги</span>
          <span className="text-xs text-dim">1 клик — включить · 2 — исключить</span>
        </div>
        <IconButton
          icon="x"
          size={16}
          label="Свернуть панель тегов"
          onClick={onClose}
          className="!h-8 !w-8 text-muted hover:text-fg"
        />
      </div>
      <div className="max-h-60 overflow-y-auto pr-1">
        <TagFilterBody {...tags} wrap />
      </div>
      <div className="mt-3 flex items-center justify-between border-t border-line/60 pt-2.5 text-xs text-muted">
        <span className="tabular-nums">{tags.count} из {tags.songIds.length}</span>
        {narrowed && (
          <button type="button" className="text-fg hover:underline" onClick={() => tags.onChange({})}>
            Сбросить
          </button>
        )}
      </div>
    </div>
  );
}

/** Unified sticky top bar for media pages (Artist, Album, Playlist, Liked, Selection, For You).
 * Renders a single full-width translucent backdrop instead of per-button circular pills,
 * shows the screen type (`kind`) beside Back (and smoothly reveals `title` on scroll),
 * and keeps controls in a consistent order:
 * `before · menu (⋯) · extra · pin (📌) · offline (⬇) · tags (🏷) · search (🔍) · like (♡) · shuffle (🔀) · play (▶) · end`. */
export function ListBar({
  title,
  kind,
  back,
  tracks,
  context,
  listId,
  onPlay,
  before,
  menu,
  extra,
  pin,
  offline,
  tags,
  tagsOpen: controlledTagsOpen,
  onTagsToggle,
  search,
  searchAction,
  like,
  end,
  plain,
  overBanner,
  toolbar,
}: {
  title: string;
  /** Screen type shown beside Back before scrolling (e.g. «Артист», «Альбом», «Плейлист», «Для вас»). */
  kind?: string;
  back: string;
  tracks?: readonly TrackOut[];
  context?: string;
  listId?: string | null;
  onPlay?: () => void;
  /** Optional status indicator before the action buttons (e.g. `SourceStatuses`). */
  before?: ReactNode;
  /** Overflow ⋯ button. */
  menu?: ReactNode;
  /** Screen-specific control (e.g. mix mode / weekly issues / import). */
  extra?: ReactNode;
  /** Pin button (albums, playlists, selections). */
  pin?: ReactNode;
  /** Keep list offline on device (`components/Offline.tsx`). */
  offline?: { key: string; to: string; tracks: readonly TrackOut[] };
  tags?: ListTags;
  /** Controlled open state for desktop inline tags panel (mobile still opens a bottom Sheet). */
  tagsOpen?: boolean;
  onTagsToggle?: () => void;
  search?: ListSearch;
  /** Custom search icon action (e.g. Artist -> discography search). */
  searchAction?: ReactNode;
  /** Favorite / follow heart button. */
  like?: ReactNode;
  /** Trailing content after play controls (e.g. Discography source marks). */
  end?: ReactNode;
  /** A page with no head of its own («История», «Загрузки», «Файлы»): shows `title` immediately. */
  plain?: boolean;
  /** Full-bleed banner underneath: keep the bar transparent with dark protective control capsules until scrolled. */
  overBanner?: boolean;
  toolbar?: ReactNode;
}) {
  const desktop = useDesktop();
  const bar = useRef<HTMLElement>(null);
  const scrolled = useHeadGone(bar);
  const gone = scrolled || !!plain;
  const [internalTagsOpen, setInternalTagsOpen] = useState(false);
  const isInlineTags = onTagsToggle !== undefined;
  const tagsOpen = isInlineTags ? !!controlledTagsOpen : internalTagsOpen;
  const toggleTags = () => {
    if (desktop && isInlineTags) onTagsToggle();
    else setInternalTagsOpen((v) => !v);
  };
  const closeTags = () => {
    if (desktop && isInlineTags) {
      if (controlledTagsOpen) onTagsToggle();
    } else {
      setInternalTagsOpen(false);
    }
  };

  const activeTagCount = tags ? Object.keys(tags.filter).length : 0;
  const narrowed = !!tags && filterActive(tags.filter);
  const solid = gone || !!search?.alone;
  const floating = Boolean(overBanner && !solid);
  useClaimMobileSearch(!!search?.alone);

  const compactActions = !desktop;
  const showPlay = !plain && !!tracks?.length;

  return (
    <>
      <PageBar
        ref={bar}
        className={cx(
          'pt-bar-safe sticky top-(--page-top) z-20 transition-[background-color,box-shadow] duration-200',
          solid
            ? 'bg-bg/95 backdrop-blur-xl shadow-[inset_0_-1px_0_rgb(245_245_247/0.08)]'
            : floating
              ? 'bg-transparent'
              : 'bg-bg/72 backdrop-blur-xl shadow-[inset_0_-1px_0_rgb(245_245_247/0.06)]',
        )}
        toolbar={toolbar}
      >
        {overBanner && (
          <div
            aria-hidden="true"
            className={cx(
              'pointer-events-none absolute inset-x-0 top-0 -z-10 h-16 bg-gradient-to-b from-black/55 via-black/20 to-transparent transition-opacity duration-200',
              floating ? 'opacity-100' : 'opacity-0',
            )}
          />
        )}
        <div className={cx('relative flex min-h-(--hm-bar-row-h) items-center gap-0.5 sm:gap-1', compactActions ? (floating ? 'px-2.5' : 'px-1.5') : 'px-2 lg:px-5')}>
          {search?.alone ? (
            <>
              <IconButton icon="back" label="Закрыть поиск" onClick={search.close} />
              <h1 className="min-w-0 flex-1 truncate px-1 text-lg font-bold">{title}</h1>
              {end}
            </>
          ) : (
            <>
              <IconButton
                icon="back"
                label="Назад"
                onClick={() => goBack(back)}
                className={cx(
                  compactActions ? '!h-9 !w-9 shrink-0' : '!h-10 !w-10 shrink-0',
                  floating && 'bg-black/52 text-white ring-1 ring-white/14 backdrop-blur-md hover:bg-black/68',
                )}
              />
              {plain ? (
                <h1 className="min-w-0 flex-1 truncate px-1 text-lg font-bold">{title}</h1>
              ) : kind ? (
                gone ? (
                  <div className="min-w-0 flex-1 px-1 leading-tight">
                    <div className="truncate text-[11px] font-medium leading-none text-muted">{kind}</div>
                    <h1 className="mt-0.5 truncate text-sm font-bold leading-tight">{title}</h1>
                  </div>
                ) : floating ? (
                  <span className="min-w-0 flex-1" aria-hidden="true" />
                ) : (
                  <span className="min-w-0 flex-1 truncate px-1 text-sm font-semibold text-fg/90">{kind}</span>
                )
              ) : (
                <h1 className={cx('min-w-0 flex-1 truncate px-1 text-lg font-bold transition-opacity', gone ? 'opacity-100' : 'opacity-0')} aria-hidden={!gone}>
                  {title}
                </h1>
              )}
              <div className={cx(
                'flex shrink-0 items-center transition-[background-color,box-shadow,padding] duration-200',
                compactActions ? 'gap-0.5 [&>button]:!h-9 [&>button]:!w-9 [&>div>.inline-flex]:!h-9 [&>div>.inline-flex]:!w-9' : 'gap-0.5 sm:gap-1',
                floating && 'rounded-full bg-black/52 py-0.5 pl-1.5 pr-1 text-white ring-1 ring-white/14 backdrop-blur-md [&_.text-muted]:text-white/90',
              )}>
                {before}
                {menu}
                {extra}
                {pin}
                {offline && <OfflineButton listKey={offline.key} title={title} to={offline.to} tracks={offline.tracks} />}
                {tags && (
                  <button
                    type="button"
                    aria-label={narrowed ? `Теги: выбрано ${activeTagCount}` : 'Теги'}
                    title={narrowed ? `Теги: выбрано ${activeTagCount}` : 'Теги'}
                    aria-pressed={desktop ? tagsOpen : internalTagsOpen}
                    onClick={toggleTags}
                    className={iconButtonClass(cx(
                      'relative',
                      compactActions ? '!h-9 !w-9' : '!h-10 !w-10',
                      (desktop ? tagsOpen : internalTagsOpen) || narrowed
                        ? '!text-accent'
                        : 'text-muted hover:text-fg',
                    ))}
                  >
                    <Icon name="tag" size={20} />
                    {activeTagCount > 0 && (
                      <span className="pointer-events-none absolute right-0.5 top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[10px] font-bold leading-none text-on-accent tabular-nums">
                        {activeTagCount}
                      </span>
                    )}
                  </button>
                )}
                {search && (search.open ? <div className="flex w-64 pl-1 lg:w-72">{search.field}</div> : <IconButton icon="search" label="Поиск по списку (Ctrl+F)" onClick={search.show} className="text-muted hover:text-fg" />)}
                {!search && searchAction}
                {like}
                {showPlay && <PlayPair tracks={tracks!} context={context} listId={listId} onPlay={onPlay} compact />}
                {end}
              </div>
            </>
          )}
          {tags && !isInlineTags && internalTagsOpen && desktop && (
            <div data-scroll-lock className="contents">
              <button type="button" aria-label="Закрыть теги" className="fixed inset-0 z-10 cursor-default overflow-hidden overscroll-contain" onClick={closeTags} />
              <div className="anim-up absolute right-4 top-full z-20 max-h-[70dvh] w-96 max-w-[calc(100vw-2rem)] overflow-y-auto overscroll-contain rounded-xl bg-raised p-4 shadow-2xl" role="dialog" aria-label="Теги">
                <TagFilterBody {...tags} wrap />
                <div className="flex items-center justify-between pt-3 text-sm text-muted">
                  <span className="tabular-nums">{tags.count} из {tags.songIds.length}</span>
                  {narrowed && (
                    <button type="button" className="text-fg hover:underline" onClick={() => tags.onChange({})}>
                      Сбросить
                    </button>
                  )}
                </div>
              </div>
            </div>
          )}
        </div>
      </PageBar>
      {tags && !desktop && (
        <Sheet
          open={internalTagsOpen}
          onClose={() => setInternalTagsOpen(false)}
          title="Теги"
          footer={
            <div className="flex gap-2">
              <Button className="flex-1" disabled={!narrowed} onClick={() => tags.onChange({})}>
                Сбросить
              </Button>
              <Button variant="primary" className="flex-[2]" onClick={() => setInternalTagsOpen(false)}>
                Показать {tags.count}
              </Button>
            </div>
          }
        >
          <TagFilterBody {...tags} wrap={false} />
        </Sheet>
      )}
      {search?.alone && <SearchDock onClose={search.close}>{search.field}</SearchDock>}
    </>
  );
}
