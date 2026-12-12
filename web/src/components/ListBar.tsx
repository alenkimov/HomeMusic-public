import { useEffect, useRef, useState, type ReactNode, type RefObject } from 'react';
import { OfflineButton } from './Offline';
import { createPortal } from 'react-dom';
import type { TrackOut } from '../api/types';
import { useDesktop } from '../lib/desktop';
import { useClaimMobileSearch } from '../lib/mobileSearch';
import { goBack } from '../lib/router';
import { filterActive } from '../lib/tags';
import { playAll } from '../lib/playList';
import { Icon, type IconName } from './Icon';
import { SearchDockContext, type ListSearch } from './ListSearch';
import { TagFilterBody, type ListTags } from './Tags';
import { Button, IconButton, PageBar, Sheet, cx } from './ui';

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

/** How much of the layout viewport's bottom sits below the visual viewport (iOS keyboard offset; 0 on Android
 * where `interactive-widget=resizes-content` shrinks the layout viewport natively). */
function useKeyboard(): number {
  const [h, setH] = useState(0);
  useEffect(() => {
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

  const raised = keyboard > 40;
  return createPortal(
    <div
      ref={dockRef}
      style={raised ? { transform: `translate3d(0, -${keyboard}px, 0)`, paddingBottom: 10 } : undefined}
      className={cx(
        'pointer-events-none fixed inset-x-0 bottom-0 z-40 px-3 pt-4',
        !raised && 'pb-[max(12px,env(safe-area-inset-bottom))]',
      )}
    >
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 bottom-0 -z-10 h-28 bg-gradient-to-t from-bg via-bg/85 to-transparent"
      />
      <div className="pointer-events-auto mx-auto flex max-w-(--app-w) items-center gap-2">
        <SearchDockContext.Provider value={true}>{children}</SearchDockContext.Provider>
        <button
          type="button"
          aria-label="Закрыть поиск"
          title="Закрыть поиск"
          onClick={onClose}
          className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full border border-fg/15 bg-raised/95 text-fg shadow-2xl backdrop-blur-xl transition active:scale-95"
        >
          <Icon name="x" size={20} />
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
        <>
          <button type="button" aria-label="Закрыть" className="fixed inset-0 z-10 cursor-default" onClick={() => setOpen(false)} />
          <div className="anim-up absolute right-4 top-full z-20 w-96 max-w-[calc(100vw-2rem)] rounded-2xl bg-raised p-4 shadow-2xl" role="dialog" aria-label={label}>
            <div className="pb-2 font-bold">{label}</div>
            {children}
          </div>
        </>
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

/** The bar of a list of tracks (a playlist, «Любимое», a selection): it stays at the top of the screen. Over the
 * list's head it is only «back» and, at the right, the tags and the search; once the head has gone up it gets the
 * list's name and ▶. The search opens in the bar itself; the tags — in a window (`TagFilterBody`); the ones chosen
 * are a line above the tracks (`TagFilterChips`, the page's own). */
export function ListBar({ title, back, tracks, context, listId, onPlay, search, tags, extra, end, offline, plain, toolbar }: { /** what stands at the very end of the bar, after ▶ (an artist's ⋯): there whether the page is scrolled or not */ end?: ReactNode; /** a page with no head of its own («История»): the bar is its title, there from the start */ plain?: boolean; title: string; back: string; tracks?: readonly TrackOut[]; context?: string; listId?: string | null; onPlay?: () => void; search?: ListSearch; tags?: ListTags; /** the list can be kept on the device: its key, its page and all of its tracks (`components/Offline.tsx`) */ offline?: { key: string; to: string; tracks: readonly TrackOut[] }; /** a mark of the list's own, before the tags («Режим микса») */ extra?: ReactNode; toolbar?: ReactNode }) {
  const desktop = useDesktop();
  const bar = useRef<HTMLElement>(null);
  const scrolled = useHeadGone(bar);
  const gone = scrolled || !!plain;
  const [tagsOpen, setTagsOpen] = useState(false);
  const narrowed = !!tags && filterActive(tags.filter);
  const solid = gone || !!search?.alone;
  useClaimMobileSearch(!!search?.alone);
  const play = gone && !!tracks?.length && (
    <button
      type="button"
      aria-label="Слушать"
      title="Слушать"
      onClick={() => (onPlay ? onPlay() : playAll(tracks, { context, listId }))}
      className="ml-1 mr-2 flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-accent text-on-accent transition hover:scale-105 active:scale-95"
    >
      <Icon name="play" size={20} filled className="translate-x-px" />
    </button>
  );
  // the windows are beside the bar, not in it: the bar is a layer of its own, under the player and the tabs
  return (
    <>
    <PageBar ref={bar} className={cx('pt-safe sticky top-(--page-top) z-20 transition-colors', solid ? 'bg-bg' : 'bg-transparent')} toolbar={toolbar}>
      <div className="relative flex min-h-14 items-center gap-1 px-2">
        {search?.alone ? (
          <>
            <IconButton icon="back" label="Закрыть поиск" onClick={search.close} />
            <h1 className="min-w-0 flex-1 truncate px-1 text-lg font-bold">{title}</h1>
            {end}
          </>
        ) : (
          <>
            <IconButton icon="back" label="Назад" onClick={() => goBack(back)} className={solid ? undefined : 'ml-1 bg-bg/40'} />
            <h1 className={cx('min-w-0 flex-1 truncate px-1 text-lg font-bold transition-opacity', gone ? 'opacity-100' : 'opacity-0')} aria-hidden={!gone}>
              {title}
            </h1>
            {extra}
            {offline && <OfflineButton listKey={offline.key} title={title} to={offline.to} tracks={offline.tracks} />}
            {tags && <IconButton icon="tag" label={narrowed ? 'Теги: отбор включён' : 'Теги'} aria-pressed={tagsOpen} onClick={() => setTagsOpen((v) => !v)} className={narrowed ? '!text-accent' : undefined} />}
            {search && (search.open ? <div className="flex w-80 pl-1">{search.field}</div> : <IconButton icon="search" label="Поиск по списку (Ctrl+F)" onClick={search.show} />)}
            {play}
            {end}
          </>
        )}
        {tags && tagsOpen && desktop && (
          <>
            <button type="button" aria-label="Закрыть теги" className="fixed inset-0 z-10 cursor-default" onClick={() => setTagsOpen(false)} />
            <div className="anim-up absolute right-4 top-full z-20 max-h-[70dvh] w-96 max-w-[calc(100vw-2rem)] overflow-y-auto rounded-2xl bg-raised p-4 shadow-2xl" role="dialog" aria-label="Теги">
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
          </>
        )}
      </div>
    </PageBar>
      {tags && !desktop && (
        <Sheet
          open={tagsOpen}
          onClose={() => setTagsOpen(false)}
          title="Теги"
          footer={
            <div className="flex gap-2">
              <Button className="flex-1" disabled={!narrowed} onClick={() => tags.onChange({})}>
                Сбросить
              </Button>
              <Button variant="primary" className="flex-[2]" onClick={() => setTagsOpen(false)}>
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
