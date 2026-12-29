import { useEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { useFilterBarStyle } from '../lib/appearance';
import { tracksWord } from '../lib/format';
import { useDesktop } from '../lib/desktop';
import { primeMobileSearchFocus, useMobileKeyboardOpen } from '../lib/mobileSearch';
import { blurIosSearchBar, supportsIosNativeSearchBar } from '../lib/nativeIos';
import { usePillWaveEnabled, usePillWaveScroll } from '../lib/pillWave';
import { useSelectionCount } from '../lib/selection';
import { filterActive, passes, useTags, type TagFilter } from '../lib/tags';
import { FloatingPanel, placeFloatingPanel, type FloatingPos } from './FloatingPanel';
import { Icon } from './Icon';
import { SearchDockContext, type ListSearch } from './ListSearch';
import { useBlockingOverlayPresent, useVisualViewportKeyboard } from './MobileSearchDock';
import { matchPlaylistTags, rankQuickTags, type QuickTagItem } from './QuickTagChips';
import { TagFilterBody } from './Tags';
import { Button, IconButton, Sheet, cx } from './ui';

/** Compact Search icon button placed next to Sort in `ListBar` when `filter_bar_style === 'icon'`. */
export function FilterSearchHeaderButton({
  search,
  filter,
}: {
  search: ListSearch;
  filter: TagFilter;
}) {
  const filterBarStyle = useFilterBarStyle();
  if (filterBarStyle !== 'icon') return null;

  const hasAnyFilter = Boolean(search.q?.trim()) || filterActive(filter);
  const active = hasAnyFilter || search.open;

  const handleClick = () => {
    if (search.open) {
      (search.dismiss ?? search.close)();
      return;
    }
    primeMobileSearchFocus();
    search.show();
  };

  return (
    <IconButton
      icon="search"
      size={20}
      aria-pressed={search.open}
      label={hasAnyFilter ? 'Поиск и теги (фильтр включён)' : 'Поиск и теги'}
      onClick={handleClick}
      className={cx('relative', active ? '!text-accent' : 'text-muted hover:text-fg', hasAnyFilter && !search.open && "after:content-[''] after:absolute after:right-1.5 after:top-1.5 after:size-1.5 after:rounded-full after:bg-accent")}
    />
  );
}

/** Compact Mix icon button placed inside `ListBar`. */
export function MixHeaderButton({
  enabled,
  editable,
  onToggle,
}: {
  enabled: boolean;
  editable: boolean;
  onToggle: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const handleClick = async () => {
    if (!editable || busy) return;
    setBusy(true);
    try {
      await onToggle();
    } finally {
      setBusy(false);
    }
  };
  return (
    <IconButton
      icon="mix"
      size={20}
      busy={busy}
      disabled={!editable}
      aria-pressed={enabled}
      label={enabled ? 'Выключить режим «Микс»' : 'Включить режим «Микс»'}
      onClick={() => void handleClick()}
      className={enabled ? '!text-accent' : 'text-muted hover:text-fg'}
    />
  );
}

function readCssKbHeight(): number {
  if (typeof document === 'undefined') return 0;
  const raw = document.documentElement.style.getPropertyValue('--hm-kb-height').trim();
  const parsed = raw.endsWith('px') ? Number.parseFloat(raw) : NaN;
  return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : 0;
}

function useIosNativeKeyboardHeight(enabled: boolean): number {
  const [kbHeight, setKbHeight] = useState(() => (enabled ? readCssKbHeight() : 0));
  useEffect(() => {
    if (!enabled || typeof window === 'undefined') return;
    const onKb = (e: Event) => {
      const detail = (e as CustomEvent<{ open?: boolean; height?: number }>).detail;
      if (typeof detail?.height === 'number' && Number.isFinite(detail.height)) {
        setKbHeight(detail.open === false ? 0 : Math.max(0, Math.round(detail.height)));
      } else {
        setKbHeight(readCssKbHeight());
      }
    };
    window.addEventListener('hm:ios-keyboard', onKb);
    return () => window.removeEventListener('hm:ios-keyboard', onKb);
  }, [enabled]);
  return enabled ? kbHeight : 0;
}

const TOUCH_HIT_AREA = "relative after:content-[''] after:absolute after:-inset-y-1.5 after:inset-x-0 pointer-fine:after:hidden";

function MobilePillScroller({
  ariaLabel,
  className,
  style,
  pillWave,
  children,
}: {
  ariaLabel: string;
  className: string;
  style?: CSSProperties;
  pillWave: boolean;
  children: ReactNode;
}) {
  const scrollerRef = useRef<HTMLDivElement>(null);
  usePillWaveScroll(scrollerRef, pillWave);

  return (
    <div role="region" aria-label={ariaLabel} style={style} className={className}>
      <div
        ref={scrollerRef}
        className={cx(
          'pointer-events-auto no-scrollbar mx-auto flex max-w-(--app-w) items-center gap-1.5 overflow-x-auto overflow-y-hidden touch-pan-x overscroll-x-contain px-3',
          pillWave ? 'py-2' : 'py-1.5',
        )}
      >
        {children}
      </div>
    </div>
  );
}

function TagFilterPill({
  item,
  showCount,
  desktop = false,
  onSelect,
  preserveFocus = false,
}: {
  item: QuickTagItem;
  showCount: boolean;
  desktop?: boolean;
  onSelect: () => void;
  preserveFocus?: boolean;
}) {
  const isYes = item.mode === 'yes';
  const isNo = item.mode === 'no';
  return (
    <button
      type="button"
      aria-pressed={Boolean(item.mode)}
      onPointerDown={preserveFocus ? (e) => e.preventDefault() : undefined}
      onMouseDown={preserveFocus ? (e) => e.preventDefault() : undefined}
      onClick={onSelect}
      title={
        isYes
          ? `Убрать фильтр «${item.label}»`
          : isNo
            ? `Снять исключение «${item.label}»`
            : `${item.label} (${tracksWord(item.count)})`
      }
      className={cx(
        'inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-xs font-semibold leading-none transition-[background-color,color,filter,opacity,scale] active:scale-[0.97]',
        desktop ? 'h-[30px]' : 'h-8',
        TOUCH_HIT_AREA,
        isYes
          ? cx('bg-accent text-on-accent hover:brightness-105', !desktop && 'shadow-sm')
          : isNo
            ? cx('bg-danger/20 text-danger line-through hover:bg-danger/28', !desktop && 'shadow-sm backdrop-blur-xl')
            : desktop
              ? 'bg-white/[0.10] text-fg hover:bg-white/[0.16]'
              : 'bg-[#242429]/84 text-fg shadow-sm backdrop-blur-xl hover:bg-[#2e2e35]/90',
      )}
    >
      <span>{item.label}</span>
      {showCount && item.count > 0 && !isYes && (
        <span className="text-[11px] tabular-nums opacity-65">{item.count}</span>
      )}
      {isYes && <Icon name="x" size={11} className="opacity-75" />}
    </button>
  );
}

function TagsChipButton({
  buttonRef,
  expanded,
  hasTagFilter,
  activeTagCount,
  desktop,
  preserveFocus = false,
  onClick,
}: {
  buttonRef?: RefObject<HTMLButtonElement | null>;
  expanded?: boolean;
  hasTagFilter: boolean;
  activeTagCount: number;
  desktop: boolean;
  preserveFocus?: boolean;
  onClick: (e: MouseEvent<HTMLButtonElement>) => void;
}) {
  const inactive = desktop
    ? 'bg-white/[0.10] text-fg hover:bg-white/[0.16]'
    : 'bg-[#242429]/84 text-fg shadow-sm backdrop-blur-xl hover:bg-[#2e2e35]/90';
  return (
    <button
      ref={buttonRef}
      type="button"
      aria-expanded={expanded}
      onPointerDown={preserveFocus ? (e) => e.preventDefault() : undefined}
      onMouseDown={preserveFocus ? (e) => e.preventDefault() : undefined}
      onClick={onClick}
      className={cx(
        'inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-xs font-semibold leading-none transition-[background-color,color,filter,opacity,scale] active:scale-[0.97]',
        desktop ? 'h-[30px]' : 'h-8',
        TOUCH_HIT_AREA,
        hasTagFilter ? cx('bg-accent/18 text-accent hover:bg-accent/26', !desktop && 'shadow-sm backdrop-blur-xl') : inactive,
      )}
    >
      <Icon name="tag" size={13} />
      <span>Теги</span>
      {activeTagCount > 0 && (
        <span className="flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[10px] font-bold leading-none text-on-accent tabular-nums">
          {activeTagCount}
        </span>
      )}
    </button>
  );
}

function MobileTagSheet({
  open,
  onClose,
  hasTagFilter,
  shownCount,
  songIds,
  filter,
  onFilterChange,
}: {
  open: boolean;
  onClose: () => void;
  hasTagFilter: boolean;
  shownCount: number;
  songIds: readonly (string | null | undefined)[];
  filter: TagFilter;
  onFilterChange: (next: TagFilter) => void;
}) {
  return (
    <Sheet
      open={open}
      onClose={onClose}
      title="Теги"
      footer={
        <div className="flex gap-2">
          <Button className="flex-1" disabled={!hasTagFilter} onClick={() => onFilterChange({})}>
            Сбросить
          </Button>
          <Button variant="primary" className="flex-[2]" onClick={onClose}>
            Показать {shownCount}
          </Button>
        </div>
      }
    >
      <div className="mb-2 text-xs text-dim">1 клик — включить · 2 — исключить</div>
      <TagFilterBody songIds={songIds} filter={filter} onChange={onFilterChange} onSave={undefined} count={shownCount} wrap={false} />
    </Sheet>
  );
}

function MobileOpenSearchStrip({
  search,
  shownCount,
  songIds,
  filter,
  onFilterChange,
  hasQuery,
  hasTagFilter,
  activeTagCount,
  matchingTags,
  onSelectTag,
  pillWave,
  overlayPresent,
  allTagsOpen,
  setAllTagsOpen,
}: {
  search: ListSearch;
  shownCount: number;
  songIds: readonly (string | null | undefined)[];
  filter: TagFilter;
  onFilterChange: (next: TagFilter) => void;
  hasQuery: boolean;
  hasTagFilter: boolean;
  activeTagCount: number;
  matchingTags: readonly QuickTagItem[];
  onSelectTag: (key: string) => void;
  pillWave: boolean;
  overlayPresent: boolean;
  allTagsOpen: boolean;
  setAllTagsOpen: (open: boolean) => void;
}) {
  const nativeGlass = supportsIosNativeSearchBar();
  const iosKbHeight = useIosNativeKeyboardHeight(nativeGlass);
  const vvKeyboard = useVisualViewportKeyboard();
  const liveStripBottom = nativeGlass
    ? iosKbHeight > 40
      ? `${iosKbHeight + 58}px`
      : 'calc(max(12px, var(--hm-safe-bottom, env(safe-area-inset-bottom))) + 58px)'
    : vvKeyboard > 40
      ? `${vvKeyboard + 62}px`
      : 'calc(max(12px, var(--hm-safe-bottom, env(safe-area-inset-bottom))) + 58px)';
  const showLiveStrip = !overlayPresent && !allTagsOpen;

  return (
    <>
      <SearchDockContext.Provider value={true}>
        {search.renderField ? search.renderField(shownCount) : search.field}
      </SearchDockContext.Provider>
      <MobileTagSheet
        open={allTagsOpen}
        onClose={() => setAllTagsOpen(false)}
        hasTagFilter={hasTagFilter}
        shownCount={shownCount}
        songIds={songIds}
        filter={filter}
        onFilterChange={onFilterChange}
      />
      {showLiveStrip && typeof document !== 'undefined' && createPortal(
        <MobilePillScroller
          ariaLabel={hasQuery ? 'Подходящие теги' : 'Быстрые теги'}
          style={{ bottom: liveStripBottom }}
          className="pointer-events-none fixed inset-x-0 z-40"
          pillWave={pillWave}
        >
          <TagsChipButton
            hasTagFilter={hasTagFilter}
            activeTagCount={activeTagCount}
            desktop={false}
            preserveFocus
            onClick={() => {
              if (typeof document !== 'undefined' && document.activeElement instanceof HTMLElement) {
                document.activeElement.blur();
              }
              blurIosSearchBar();
              setAllTagsOpen(true);
            }}
          />
          {matchingTags.map((item) => (
            <TagFilterPill key={item.key} item={item} showCount={hasQuery} desktop={false} preserveFocus onSelect={() => onSelectTag(item.key)} />
          ))}
        </MobilePillScroller>,
        document.body,
      )}
    </>
  );
}

function DesktopFilterStrip({
  search,
  songIds,
  filter,
  onFilterChange,
  shownCount,
  matchingTags,
  hasQuery,
  hasTagFilter,
  hasAnyFilter,
  allTagsOpen,
  setAllTagsOpen,
  tagsPanelPos,
  tagsAnchorRef,
  leadingPills,
  onSelectTag,
  onSaveSelection,
}: {
  search: ListSearch;
  songIds: readonly (string | null | undefined)[];
  filter: TagFilter;
  onFilterChange: (next: TagFilter) => void;
  shownCount: number;
  matchingTags: readonly QuickTagItem[];
  hasQuery: boolean;
  hasTagFilter: boolean;
  hasAnyFilter: boolean;
  allTagsOpen: boolean;
  setAllTagsOpen: (open: boolean) => void;
  tagsPanelPos: FloatingPos | null;
  tagsAnchorRef: RefObject<HTMLButtonElement | null>;
  leadingPills: ReactNode;
  onSelectTag: (key: string) => void;
  onSaveSelection?: () => void;
}) {
  const stripRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = stripRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (el.scrollWidth <= el.clientWidth) return;
      e.preventDefault();
      el.scrollLeft += Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, []);

  const handleDesktopTab = () => {
    if (!hasQuery) return false;
    const first = matchingTags.find((item) => !filter[item.key]);
    if (!first) return false;
    onFilterChange({ ...filter, [first.key]: 'yes' });
    search.clear?.();
    return true;
  };

  return (
    <>
      <div role="region" aria-label="Поиск и фильтры" className="sticky top-[calc(var(--hm-page-bar-height)+var(--page-top))] z-10 flex items-center gap-1.5 bg-bg/95 px-4 backdrop-blur-md lg:px-6">
        <div ref={stripRef} className="no-scrollbar flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto overflow-y-hidden touch-pan-x overscroll-x-contain py-1.5">
          {search.open && (
            <div className="w-48 shrink-0 lg:w-56">
              {search.renderField ? search.renderField(shownCount, handleDesktopTab, 'pill') : search.field}
            </div>
          )}
          {leadingPills}
          {matchingTags.map((item) => (
            <TagFilterPill key={item.key} item={item} showCount={hasQuery} desktop preserveFocus={search.open} onSelect={() => onSelectTag(item.key)} />
          ))}
        </div>
        {hasAnyFilter && <span className="shrink-0 text-xs tabular-nums text-muted">{tracksWord(shownCount)}</span>}
      </div>
      <FloatingPanel open={allTagsOpen} at={tagsPanelPos} onClose={() => setAllTagsOpen(false)} anchorRef={tagsAnchorRef} label="Теги" className="flex w-96 flex-col overflow-hidden p-0">
        <div className="flex shrink-0 items-baseline justify-between gap-2 px-4 pb-2 pt-3.5">
          <span className="text-base font-bold">Теги</span>
          <span className="text-xs text-dim">1 клик — включить · 2 — исключить</span>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 pb-4 pt-1">
          <TagFilterBody songIds={songIds} filter={filter} onChange={onFilterChange} onSave={onSaveSelection ? () => { setAllTagsOpen(false); onSaveSelection(); } : undefined} count={shownCount} wrap />
        </div>
        <div className="flex shrink-0 items-center justify-between border-t border-line/60 px-4 py-2.5 text-xs text-muted">
          <span className="tabular-nums">{shownCount} из {songIds.length}</span>
          {hasTagFilter && <button type="button" className="text-fg hover:underline" onClick={() => onFilterChange({})}>Сбросить</button>}
        </div>
      </FloatingPanel>
    </>
  );
}

function FilterLeadingPills({
  search,
  desktop,
  iconMode,
  query,
  hasAnyFilter,
  hasTagFilter,
  activeTagCount,
  allTagsOpen,
  tagsAnchorRef,
  showTags,
  onResetAll,
  onOpenTags,
}: {
  search: ListSearch;
  desktop: boolean;
  iconMode: boolean;
  query: string;
  hasAnyFilter: boolean;
  hasTagFilter: boolean;
  activeTagCount: number;
  allTagsOpen: boolean;
  tagsAnchorRef: RefObject<HTMLButtonElement | null>;
  showTags: boolean;
  onResetAll: () => void;
  onOpenTags: (e: MouseEvent<HTMLButtonElement>) => void;
}) {
  const pillSize = desktop ? 'h-[30px]' : 'h-8';
  const inactivePill = desktop
    ? 'bg-white/[0.10] text-fg hover:bg-white/[0.16]'
    : 'bg-[#242429]/84 text-fg shadow-sm backdrop-blur-xl hover:bg-[#2e2e35]/90';
  const pillCls = cx(
    'inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-xs font-semibold leading-none transition-[background-color,color,filter,opacity,scale] active:scale-[0.97]',
    pillSize,
    TOUCH_HIT_AREA,
    inactivePill,
  );
  const showQuerySlot = !(desktop && search.open);
  const showSearchButton = desktop || !iconMode;

  return (
    <>
      {hasAnyFilter && (
        <button
          type="button"
          onClick={onResetAll}
          aria-label="Сбросить все фильтры"
          title="Сбросить все фильтры"
          className={cx(
            'flex shrink-0 items-center justify-center rounded-full transition-[background-color,color,filter,opacity,scale] active:scale-[0.96]',
            desktop ? 'h-[30px] w-[30px]' : 'h-8 w-8',
            TOUCH_HIT_AREA,
            inactivePill,
          )}
        >
          <Icon name="x" size={13} />
        </button>
      )}
      {showQuerySlot && (
        query ? (
          <div className={cx('inline-flex shrink-0 items-center gap-1 rounded-full bg-accent pl-3 pr-1 text-xs font-semibold leading-none text-on-accent', pillSize, !desktop && 'shadow-sm')}>
            <button type="button" onClick={() => search.show()} title={`Изменить запрос «${query}»`} className={cx('inline-flex min-w-0 max-w-[170px] items-center gap-1.5 truncate', TOUCH_HIT_AREA)}>
              <Icon name="search" size={13} className="shrink-0" />
              <span className="truncate">{query}</span>
            </button>
            <button type="button" onClick={() => search.clear?.()} aria-label="Сбросить текстовый поиск" title="Сбросить текстовый поиск" className={cx('flex h-5 w-5 shrink-0 items-center justify-center rounded-full transition hover:bg-black/15', TOUCH_HIT_AREA)}>
              <Icon name="x" size={12} stroke={2.4} />
            </button>
          </div>
        ) : showSearchButton ? (
          <button type="button" onClick={() => search.show()} className={pillCls}>
            <Icon name="search" size={13} />
            <span>Поиск</span>
          </button>
        ) : null
      )}
      {showTags && (
        <TagsChipButton
          buttonRef={tagsAnchorRef}
          expanded={allTagsOpen}
          hasTagFilter={hasTagFilter}
          activeTagCount={activeTagCount}
          desktop={desktop}
          onClick={onOpenTags}
        />
      )}
    </>
  );
}

function MobileClosedFilterStrip({
  shownCount,
  songIds,
  filter,
  onFilterChange,
  hasQuery,
  hasTagFilter,
  iconMode,
  pillWave,
  hiddenByOverlay,
  allTagsOpen,
  setAllTagsOpen,
  leadingPills,
  shownMobileTags,
  onSelectTag,
}: {
  shownCount: number;
  songIds: readonly (string | null | undefined)[];
  filter: TagFilter;
  onFilterChange: (next: TagFilter) => void;
  hasQuery: boolean;
  hasTagFilter: boolean;
  iconMode: boolean;
  pillWave: boolean;
  hiddenByOverlay: boolean;
  allTagsOpen: boolean;
  setAllTagsOpen: (open: boolean) => void;
  leadingPills: ReactNode;
  shownMobileTags: readonly QuickTagItem[];
  onSelectTag: (key: string) => void;
}) {
  return (
    <>
      <MobileTagSheet
        open={allTagsOpen}
        onClose={() => setAllTagsOpen(false)}
        hasTagFilter={hasTagFilter}
        shownCount={shownCount}
        songIds={songIds}
        filter={filter}
        onFilterChange={onFilterChange}
      />
      {!hiddenByOverlay && typeof document !== 'undefined' && createPortal(
        <MobilePillScroller ariaLabel="Поиск и фильтры" className="pointer-events-none fixed inset-x-0 bottom-[calc(var(--tabbar-h)+var(--player-h,0px)+env(safe-area-inset-bottom)+6px)] z-30" pillWave={pillWave}>
          {leadingPills}
          {shownMobileTags.map((item) => (
            <TagFilterPill key={item.key} item={item} showCount={!iconMode && hasQuery} desktop={false} onSelect={() => onSelectTag(item.key)} />
          ))}
        </MobilePillScroller>,
        document.body,
      )}
    </>
  );
}

export interface PlaylistFilterBarProps {
  search: ListSearch;
  songIds: readonly (string | null | undefined)[];
  shownSongIds?: readonly (string | null | undefined)[];
  filter: TagFilter;
  onFilterChange: (next: TagFilter) => void;
  shownCount: number;
  editing?: boolean;
  onSaveSelection?: () => void;
}

/** Unified floating bottom filter strip (mobile) / sticky top filter strip (desktop) for Playlist & «Любимое». */
export function PlaylistFilterBar({
  search,
  songIds,
  shownSongIds,
  filter,
  onFilterChange,
  shownCount,
  editing = false,
  onSaveSelection,
}: PlaylistFilterBarProps) {
  const desktop = useDesktop();
  const filterBarStyle = useFilterBarStyle();
  const iconMode = filterBarStyle === 'icon';
  const pillWave = usePillWaveEnabled();
  const selectionCount = useSelectionCount();
  const overlayPresent = useBlockingOverlayPresent();
  const tags = useTags();
  useMobileKeyboardOpen();

  const [allTagsOpen, setAllTagsOpen] = useState(false);
  const [tagsPanelPos, setTagsPanelPos] = useState<FloatingPos | null>(null);
  const tagsAnchorRef = useRef<HTMLButtonElement>(null);

  const query = search.q?.trim() ?? '';
  const hasQuery = Boolean(query);
  const activeTagCount = Object.keys(filter).length;
  const hasTagFilter = filterActive(filter);
  const hasAnyFilter = hasQuery || hasTagFilter;
  const hideMobileRibbon = !desktop && !search.open && iconMode && !hasAnyFilter;

  useEffect(() => {
    if (!hideMobileRibbon || typeof document === 'undefined') return;
    const root = document.documentElement;
    root.style.setProperty('--filter-bar-h', '0px');
    return () => {
      root.style.removeProperty('--filter-bar-h');
    };
  }, [hideMobileRibbon]);

  const tagSliceSongIds = useMemo(() => {
    if (!hasTagFilter) return songIds;
    return songIds.filter((id) => passes(id ? tags.map[id] : undefined, filter, tags.byId));
  }, [songIds, hasTagFilter, filter, tags.map, tags.byId]);

  const matchingTags = useMemo(() => {
    if (!tags.loaded) return [];
    const slice = hasQuery ? tagSliceSongIds : (shownSongIds ?? songIds);
    return matchPlaylistTags(query, songIds, slice, tags.map, tags.byId, filter);
  }, [tags.loaded, tags.map, tags.byId, hasQuery, query, songIds, tagSliceSongIds, shownSongIds, filter]);

  const activeTagPills = useMemo(() => {
    if (!tags.loaded || !hasTagFilter) return [];
    return rankQuickTags(songIds, tags.map, tags.byId, filter).filter((item) => Boolean(item.mode));
  }, [tags.loaded, tags.map, tags.byId, songIds, filter, hasTagFilter]);

  const selectTag = (key: string) => {
    const next = { ...filter };
    if (search.open && hasQuery && !next[key]) {
      next[key] = 'yes';
      onFilterChange(next);
      search.clear?.();
      return;
    }
    if (next[key]) delete next[key];
    else next[key] = 'yes';
    onFilterChange(next);
  };

  if (!desktop && search.open) {
    return (
      <MobileOpenSearchStrip
        search={search}
        shownCount={shownCount}
        songIds={songIds}
        filter={filter}
        onFilterChange={onFilterChange}
        hasQuery={hasQuery}
        hasTagFilter={hasTagFilter}
        activeTagCount={activeTagCount}
        matchingTags={matchingTags}
        onSelectTag={selectTag}
        pillWave={pillWave}
        overlayPresent={overlayPresent}
        allTagsOpen={allTagsOpen}
        setAllTagsOpen={setAllTagsOpen}
      />
    );
  }

  const resetAll = () => {
    search.clear?.();
    onFilterChange({});
  };

  const openAllTags = (e: MouseEvent<HTMLButtonElement>) => {
    if (desktop) {
      setTagsPanelPos(placeFloatingPanel(e.currentTarget.getBoundingClientRect(), 384, 440, 'left'));
    }
    setAllTagsOpen(true);
  };

  const leadingPills = (
    <FilterLeadingPills
      search={search}
      desktop={desktop}
      iconMode={iconMode}
      query={query}
      hasAnyFilter={hasAnyFilter}
      hasTagFilter={hasTagFilter}
      activeTagCount={activeTagCount}
      allTagsOpen={allTagsOpen}
      tagsAnchorRef={tagsAnchorRef}
      showTags={desktop || !iconMode || songIds.length > 0}
      onResetAll={resetAll}
      onOpenTags={openAllTags}
    />
  );

  if (desktop) {
    if (iconMode && !search.open && !hasAnyFilter && !allTagsOpen) return null;
    return (
      <DesktopFilterStrip
        search={search}
        songIds={songIds}
        filter={filter}
        onFilterChange={onFilterChange}
        shownCount={shownCount}
        matchingTags={matchingTags}
        hasQuery={hasQuery}
        hasTagFilter={hasTagFilter}
        hasAnyFilter={hasAnyFilter}
        allTagsOpen={allTagsOpen}
        setAllTagsOpen={setAllTagsOpen}
        tagsPanelPos={tagsPanelPos}
        tagsAnchorRef={tagsAnchorRef}
        leadingPills={leadingPills}
        onSelectTag={selectTag}
        onSaveSelection={onSaveSelection}
      />
    );
  }

  return (
    <MobileClosedFilterStrip
      shownCount={shownCount}
      songIds={songIds}
      filter={filter}
      onFilterChange={onFilterChange}
      hasQuery={hasQuery}
      hasTagFilter={hasTagFilter}
      iconMode={iconMode}
      pillWave={pillWave}
      hiddenByOverlay={Boolean(editing || selectionCount > 0 || overlayPresent || allTagsOpen || hideMobileRibbon)}
      allTagsOpen={allTagsOpen}
      setAllTagsOpen={setAllTagsOpen}
      leadingPills={leadingPills}
      shownMobileTags={iconMode ? activeTagPills : matchingTags}
      onSelectTag={selectTag}
    />
  );
}
