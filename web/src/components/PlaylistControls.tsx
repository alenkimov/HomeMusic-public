import { useMemo, useRef, useState, type MouseEvent } from 'react';
import { createPortal } from 'react-dom';
import { tracksWord } from '../lib/format';
import { useDesktop } from '../lib/desktop';
import { usePlaylistLayoutMode, type PlaylistLayoutMode } from '../lib/playlistLayoutMode';
import { useSelectionCount } from '../lib/selection';
import { filterActive, useTags, type TagFilter } from '../lib/tags';
import type { ListSort } from './catalog';
import { ContextMenu, type MenuAt } from './ContextMenu';
import { FloatingPanel, placeFloatingPanel, type FloatingPos } from './FloatingPanel';
import { Icon } from './Icon';
import { SearchDockContext, type ListSearch } from './ListSearch';
import { useBlockingOverlayPresent } from './MobileSearchDock';
import { SortPillButton } from './PlaylistOrder';
import { rankQuickTags } from './QuickTagChips';
import { TagFilterBody } from './Tags';
import { Button, IconButton, Sheet, cx } from './ui';

export interface PlaylistMixControl {
  enabled: boolean;
  editable: boolean;
  canHarmonicSort: boolean;
  onToggle: () => Promise<void>;
  onHarmonicSort: () => Promise<void>;
}

/** Compact Mix icon button placed inside `ListBar` in Variant 2 (`layoutMode === 'header'`). */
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
      icon="sliders"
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

/** Overflow `⋯` menu on `LikedPage` with layout mode switching and optional tag-selection saving. */
export function LikedOverflowMenu({
  at,
  title,
  sub,
  canSaveSelection,
  onSaveSelection,
  onClose,
}: {
  at: MenuAt | null;
  title: string;
  sub: string;
  canSaveSelection: boolean;
  onSaveSelection: () => void;
  onClose: () => void;
}) {
  const [layoutMode, setLayoutMode] = usePlaylistLayoutMode();
  return (
    <ContextMenu
      at={at}
      head={{ title, sub }}
      onClose={onClose}
      entries={[
        canSaveSelection && { icon: 'filter', label: 'Сохранить фильтр в подборку', onSelect: onSaveSelection },
        canSaveSelection && 'sep',
        {
          icon: 'sliders',
          active: layoutMode === 'pills',
          done: layoutMode === 'pills',
          label: 'Вид: пилюли под обложкой',
          onSelect: () => setLayoutMode('pills'),
        },
        {
          icon: 'sliders',
          active: layoutMode === 'header',
          done: layoutMode === 'header',
          label: 'Вид: настройки в шапке',
          onSelect: () => setLayoutMode('header'),
        },
      ]}
    />
  );
}

/** Variant 1 setting pills row rendered directly under `PlaylistHero`. */
export function PlaylistSettingPills({
  filterBarVisible,
  onToggleFilterBar,
  hasAnyFilter,
  onFocusSearch,
  sort,
  onSort,
  allowCustomOrder,
  ranked = false,
  mix,
  canReorder = false,
  reorderDisabled = false,
  reorderTitle,
  onEditOrder,
  canSaveSelection = false,
  onSaveSelection,
}: {
  filterBarVisible: boolean;
  onToggleFilterBar: () => void;
  hasAnyFilter: boolean;
  onFocusSearch: () => void;
  sort: ListSort;
  onSort: (next: ListSort) => void;
  allowCustomOrder: boolean;
  ranked?: boolean;
  mix?: PlaylistMixControl;
  canReorder?: boolean;
  reorderDisabled?: boolean;
  reorderTitle?: string;
  onEditOrder?: () => void;
  canSaveSelection?: boolean;
  onSaveSelection?: () => void;
}) {
  const [busyMix, setBusyMix] = useState(false);
  const [busySort, setBusySort] = useState(false);
  const filterActiveVisual = filterBarVisible || hasAnyFilter;

  const handleToggleMix = async () => {
    if (!mix || !mix.editable || busyMix) return;
    setBusyMix(true);
    try {
      await mix.onToggle();
    } finally {
      setBusyMix(false);
    }
  };

  const handleHarmonicSort = async () => {
    if (!mix || !mix.canHarmonicSort || busySort) return;
    setBusySort(true);
    try {
      await mix.onHarmonicSort();
    } finally {
      setBusySort(false);
    }
  };

  return (
    <div
      role="region"
      aria-label="Настройки списка"
      className="no-scrollbar flex items-center gap-2 overflow-x-auto px-4 pb-3 lg:px-6"
    >
      <button
        type="button"
        aria-pressed={filterActiveVisual}
        onClick={() => {
          if (hasAnyFilter && filterBarVisible) onFocusSearch();
          else onToggleFilterBar();
        }}
        className={cx(
          'inline-flex min-h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border px-3.5 text-[13px] font-medium transition duration-150 active:scale-[0.97]',
          filterActiveVisual
            ? 'border-accent/45 bg-accent/20 text-accent hover:bg-accent/26'
            : 'border-fg/14 bg-surface text-fg/90 hover:bg-raised',
        )}
      >
        <Icon name="filter" size={14} />
        <span>Фильтр</span>
      </button>

      <SortPillButton
        allowCustomOrder={allowCustomOrder}
        sort={sort}
        setSort={onSort}
        ranked={ranked}
      />

      {mix && (
        <button
          type="button"
          disabled={!mix.editable || busyMix}
          aria-pressed={mix.enabled}
          onClick={() => void handleToggleMix()}
          className={cx(
            'inline-flex min-h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border px-3.5 text-[13px] font-semibold transition duration-150 active:scale-[0.97]',
            mix.enabled
              ? 'border-accent/40 bg-accent/18 text-accent hover:bg-accent/25'
              : 'border-fg/14 bg-surface text-fg/90 hover:bg-raised',
            !mix.editable && 'cursor-default opacity-90',
          )}
        >
          <Icon name="sliders" size={14} />
          <span>Микс</span>
          {mix.enabled && <span className="h-1.5 w-1.5 rounded-full bg-accent" />}
        </button>
      )}

      {mix?.enabled && mix.canHarmonicSort && (
        <button
          type="button"
          disabled={busySort}
          onClick={() => void handleHarmonicSort()}
          className="inline-flex min-h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-fg/14 bg-surface px-3.5 text-[13px] font-medium text-muted transition duration-150 hover:bg-raised hover:text-fg active:scale-[0.97] disabled:opacity-50"
        >
          <Icon name="sparkle" size={14} className="text-accent" />
          <span>{busySort ? 'Выстраиваем…' : 'По BPM'}</span>
        </button>
      )}

      {canReorder && onEditOrder && (
        <button
          type="button"
          disabled={reorderDisabled}
          title={reorderTitle}
          onClick={() => {
            if (sort !== null) onSort(null);
            onEditOrder();
          }}
          className="inline-flex min-h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-fg/14 bg-surface px-3.5 text-[13px] font-medium text-fg/90 transition duration-150 hover:bg-raised active:scale-[0.97] disabled:opacity-45"
        >
          <Icon name="grip" size={14} />
          <span>Порядок</span>
        </button>
      )}

      {canSaveSelection && onSaveSelection && (
        <button
          type="button"
          onClick={onSaveSelection}
          className="inline-flex min-h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-accent/40 bg-accent/14 px-3.5 text-[13px] font-semibold text-accent transition duration-150 hover:bg-accent/22 active:scale-[0.97]"
        >
          <Icon name="filter" size={13} />
          <span>В подборку</span>
        </button>
      )}
    </div>
  );
}

const FROSTED_PILL =
  'border border-white/12 bg-[#222227]/88 text-fg/90 shadow-md backdrop-blur-xl hover:bg-[#2c2c33]';

/** Unified floating bottom filter strip (mobile) / sticky top filter strip (desktop) for Playlist & «Любимое». */
export function PlaylistFilterBar({
  search,
  songIds,
  filter,
  onFilterChange,
  shownCount,
  layoutMode,
  filterBarVisible,
  editing = false,
  onSaveSelection,
}: {
  search: ListSearch;
  songIds: readonly (string | null | undefined)[];
  filter: TagFilter;
  onFilterChange: (next: TagFilter) => void;
  shownCount: number;
  layoutMode: PlaylistLayoutMode;
  filterBarVisible: boolean;
  editing?: boolean;
  onSaveSelection?: () => void;
}) {
  const desktop = useDesktop();
  const selectionCount = useSelectionCount();
  const overlayPresent = useBlockingOverlayPresent();
  const tags = useTags();

  const [allTagsOpen, setAllTagsOpen] = useState(false);
  const [tagsPanelPos, setTagsPanelPos] = useState<FloatingPos | null>(null);
  const tagsAnchorRef = useRef<HTMLButtonElement>(null);

  const query = search.q?.trim() ?? '';
  const hasQuery = Boolean(query);
  const hasTagFilter = filterActive(filter);
  const hasAnyFilter = hasQuery || hasTagFilter;

  const quickTags = useMemo(
    () => (tags.loaded ? rankQuickTags(songIds, tags.map, tags.byId, filter) : []),
    [songIds, tags.loaded, tags.map, tags.byId, filter],
  );

  // On mobile, mount MobileSearchDock whenever `search.open` is active and hide the floating pill strip.
  if (!desktop && search.open) {
    return (
      <SearchDockContext.Provider value={true}>
        {search.renderField ? search.renderField(shownCount) : search.field}
      </SearchDockContext.Provider>
    );
  }

  const toggleTag = (key: string) => {
    const next = { ...filter };
    if (next[key]) delete next[key];
    else next[key] = 'yes';
    onFilterChange(next);
  };

  const resetAll = () => {
    search.clear?.();
    onFilterChange({});
  };

  const openAllTags = (e: MouseEvent<HTMLButtonElement>) => {
    if (desktop) {
      setTagsPanelPos(placeFloatingPanel(e.currentTarget.getBoundingClientRect(), 384, 380, 'left'));
    }
    setAllTagsOpen(true);
  };

  const pills = (
    <>
      {hasAnyFilter && (
        <button
          type="button"
          onClick={resetAll}
          aria-label="Сбросить все фильтры"
          title="Сбросить все фильтры"
          className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-white/14 bg-[#222227]/88 text-fg shadow-md backdrop-blur-xl transition hover:bg-[#2c2c33] active:scale-[0.96]"
        >
          <Icon name="x" size={14} />
        </button>
      )}

      {!(desktop && search.open) && (
        hasQuery ? (
          <div className="inline-flex h-9 shrink-0 items-center gap-1 rounded-full bg-accent pl-3 pr-1.5 text-[13px] font-semibold text-on-accent shadow-md">
            <button
              type="button"
              onClick={() => search.show()}
              title={`Изменить запрос «${query}»`}
              className="inline-flex min-w-0 max-w-[170px] items-center gap-1.5 truncate"
            >
              <Icon name="search" size={14} className="shrink-0" />
              <span className="truncate">{query}</span>
            </button>
            <button
              type="button"
              onClick={() => search.clear?.()}
              aria-label="Сбросить текстовый поиск"
              title="Сбросить текстовый поиск"
              className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full transition hover:bg-black/15"
            >
              <Icon name="x" size={13} stroke={2.4} />
            </button>
          </div>
        ) : (
          <button
            type="button"
            onClick={() => search.show()}
            className={cx(
              'inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3.5 text-[13px] font-medium transition active:scale-[0.97]',
              FROSTED_PILL,
            )}
          >
            <Icon name="search" size={14} />
            <span>Поиск</span>
          </button>
        )
      )}

      {quickTags.map((item) => {
        const isYes = item.mode === 'yes';
        const isNo = item.mode === 'no';
        return (
          <button
            key={item.key}
            type="button"
            aria-pressed={Boolean(item.mode)}
            onClick={() => toggleTag(item.key)}
            title={
              isYes
                ? `Убрать фильтр «${item.label}»`
                : isNo
                  ? `Снять исключение «${item.label}»`
                  : `${item.label} (${tracksWord(item.count)})`
            }
            className={cx(
              'inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3.5 text-[13px] transition active:scale-[0.97]',
              isYes
                ? 'bg-accent font-semibold text-on-accent shadow-md'
                : isNo
                  ? 'border border-danger/40 bg-danger/22 font-medium text-danger line-through shadow-md'
                  : cx('font-medium', FROSTED_PILL),
            )}
          >
            <span>{item.label}</span>
            {isYes && <Icon name="x" size={12} className="opacity-75" />}
          </button>
        );
      })}

      <button
        ref={tagsAnchorRef}
        type="button"
        aria-expanded={allTagsOpen}
        onClick={openAllTags}
        className={cx(
          'inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-white/12 bg-[#222227]/88 px-3.5 text-[13px] font-medium text-muted shadow-md backdrop-blur-xl transition hover:bg-[#2c2c33] hover:text-fg active:scale-[0.97]',
          hasTagFilter && 'border-accent/40 text-accent hover:text-accent',
        )}
      >
        <Icon name="tag" size={14} />
        <span>Все теги</span>
      </button>

      {(layoutMode === 'header' || desktop) && hasTagFilter && onSaveSelection && (
        <button
          type="button"
          onClick={onSaveSelection}
          className="inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-accent/40 bg-accent/14 px-3.5 text-[13px] font-semibold text-accent shadow-md backdrop-blur-xl transition hover:bg-accent/22 active:scale-[0.97]"
        >
          <Icon name="filter" size={13} />
          <span>В подборку</span>
        </button>
      )}
    </>
  );

  if (desktop) {
    const visibleDesktop = layoutMode === 'header' || filterBarVisible || hasAnyFilter || search.open;
    if (!visibleDesktop) return null;
    return (
      <>
        <div
          role="region"
          aria-label="Поиск и фильтры"
          className="sticky top-[calc(var(--hm-page-bar-height)+var(--page-top))] z-10 flex items-center gap-2 bg-bg/95 px-4 py-2 backdrop-blur-md lg:px-6"
        >
          <div className="no-scrollbar flex min-w-0 flex-1 items-center gap-2 overflow-x-auto">
            {search.open && (
              <div className="w-60 shrink-0 lg:w-72">
                {search.renderField ? search.renderField(shownCount) : search.field}
              </div>
            )}
            {pills}
          </div>
          {hasAnyFilter && (
            <span className="shrink-0 text-xs tabular-nums text-muted">{tracksWord(shownCount)}</span>
          )}
        </div>
        <FloatingPanel
          open={allTagsOpen}
          at={tagsPanelPos}
          onClose={() => setAllTagsOpen(false)}
          anchorRef={tagsAnchorRef}
          label="Все теги"
          className="max-h-[70dvh] w-96 overflow-y-auto p-4"
        >
          <div className="mb-3 flex items-baseline justify-between gap-2">
            <span className="text-sm font-semibold">Теги</span>
            <span className="text-xs text-dim">1 клик — включить · 2 — исключить</span>
          </div>
          <TagFilterBody
            songIds={songIds}
            filter={filter}
            onChange={onFilterChange}
            onSave={onSaveSelection ? () => { setAllTagsOpen(false); onSaveSelection(); } : undefined}
            count={shownCount}
            wrap
          />
          <div className="mt-3 flex items-center justify-between border-t border-line/60 pt-2.5 text-xs text-muted">
            <span className="tabular-nums">{shownCount} из {songIds.length}</span>
            {hasTagFilter && (
              <button type="button" className="text-fg hover:underline" onClick={() => onFilterChange({})}>
                Сбросить
              </button>
            )}
          </div>
        </FloatingPanel>
      </>
    );
  }

  const hiddenByOverlay = Boolean(editing || selectionCount > 0 || overlayPresent || allTagsOpen);
  const hiddenByMode = layoutMode === 'pills' && !filterBarVisible && !hasAnyFilter;

  return (
    <>
      <Sheet
        open={allTagsOpen}
        onClose={() => setAllTagsOpen(false)}
        title="Теги"
        footer={
          <div className="flex gap-2">
            <Button className="flex-1" disabled={!hasTagFilter} onClick={() => onFilterChange({})}>
              Сбросить
            </Button>
            <Button variant="primary" className="flex-[2]" onClick={() => setAllTagsOpen(false)}>
              Показать {shownCount}
            </Button>
          </div>
        }
      >
        <div className="mb-2 text-xs text-dim">1 клик — включить · 2 — исключить</div>
        <TagFilterBody
          songIds={songIds}
          filter={filter}
          onChange={onFilterChange}
          onSave={onSaveSelection ? () => { setAllTagsOpen(false); onSaveSelection(); } : undefined}
          count={shownCount}
          wrap={false}
        />
      </Sheet>

      {!hiddenByOverlay && !hiddenByMode && typeof document !== 'undefined' && createPortal(
        <div
          role="region"
          aria-label="Поиск и фильтры"
          className="pointer-events-none fixed inset-x-0 bottom-[calc(var(--tabbar-h)+var(--player-h,0px)+env(safe-area-inset-bottom)+6px)] z-30"
        >
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-x-0 -bottom-2 -top-3 -z-10 bg-gradient-to-t from-bg/85 via-bg/40 to-transparent"
          />
          <div className="pointer-events-auto no-scrollbar mx-auto flex max-w-(--app-w) items-center gap-2 overflow-x-auto px-3 py-1">
            {pills}
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}
