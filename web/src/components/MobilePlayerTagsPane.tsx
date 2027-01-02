import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react';
import { api } from '../api/client';
import type { ListenOut } from '../api/types';
import { isUpload, type ListenTrack } from '../lib/listenTrack';
import { useHubReachable } from '../lib/reach';
import { assignTrackTags, openTagsSheet, setTagsData, tagKey, tagLabel, useTags, type Tag } from '../lib/tags';
import { attempt, toast } from '../lib/ui';
import { Icon } from './Icon';
import { Loading, Spinner, cx } from './ui';

export type MobilePlayerStagePane = 'tags' | 'cover' | 'lyrics';

const SWIPE_EDGE_PX = 24;
const TAP_CANCEL_PX = 10;

const STAGE_PANES: ReadonlyArray<readonly [MobilePlayerStagePane, string]> = [
  ['tags', 'Теги'],
  ['cover', 'Обложка'],
  ['lyrics', 'Текст'],
];

const PANE_OFFSET: Record<MobilePlayerStagePane, string> = {
  tags: '0%',
  cover: '-100%',
  lyrics: '-200%',
};

function resolveNeighbor(pane: MobilePlayerStagePane, mx: number): MobilePlayerStagePane | null {
  if (pane === 'cover') return mx > 0 ? 'tags' : mx < 0 ? 'lyrics' : null;
  if (pane === 'tags' && mx < 0) return 'cover';
  if (pane === 'lyrics' && mx > 0) return 'cover';
  return null;
}

function clampDragDx(pane: MobilePlayerStagePane, mx: number, width: number): number {
  if (pane === 'tags') return mx < 0 ? Math.max(-width, mx) : Math.min(44, mx * 0.2);
  if (pane === 'lyrics') return mx > 0 ? Math.min(width, mx) : Math.max(-44, mx * 0.2);
  return Math.max(-width, Math.min(width, mx));
}

function resolveSwipedPane(
  pane: MobilePlayerStagePane,
  dx: number,
  velocity: number,
  threshold: number,
): MobilePlayerStagePane {
  const goRight = dx >= threshold || (dx >= 24 && velocity >= 0.35);
  const goLeft = dx <= -threshold || (dx <= -24 && velocity <= -0.35);
  if (pane === 'cover') return goRight ? 'tags' : goLeft ? 'lyrics' : 'cover';
  if (pane === 'tags') return goLeft ? 'cover' : 'tags';
  return goRight ? 'cover' : 'lyrics';
}

function useThreePaneSwipe(
  pane: MobilePlayerStagePane,
  onChangePane: (next: MobilePlayerStagePane) => void,
  disabled: boolean,
) {
  const stageRef = useRef<HTMLDivElement>(null);
  const [dx, setDx] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [peekPane, setPeekPane] = useState<MobilePlayerStagePane | null>(null);
  const unmountTimer = useRef<number | undefined>(undefined);
  const movedRef = useRef(false);
  const suppressUntilRef = useRef(0);
  const drag = useRef<{
    pointerId: number;
    x: number;
    y: number;
    lock: 'x' | 'y' | null;
    moved: boolean;
    dx: number;
    lastX: number;
    lastTime: number;
    velocity: number;
    width: number;
  } | null>(null);

  useEffect(() => {
    window.clearTimeout(unmountTimer.current);
    if (pane !== 'cover') {
      queueMicrotask(() => setPeekPane(pane));
      return;
    }
    unmountTimer.current = window.setTimeout(() => setPeekPane(null), 320);
    return () => window.clearTimeout(unmountTimer.current);
  }, [pane]);

  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (disabled || !e.isPrimary || (e.pointerType === 'mouse' && e.button !== 0)) return;
    if ((e.target as Element | null)?.closest('input, textarea, select')) return;
    if (e.clientX < SWIPE_EDGE_PX || e.clientX > window.innerWidth - SWIPE_EDGE_PX) return;
    const width = stageRef.current?.offsetWidth || window.innerWidth || 360;
    movedRef.current = false;
    drag.current = {
      pointerId: e.pointerId,
      x: e.clientX,
      y: e.clientY,
      lock: null,
      moved: false,
      dx: 0,
      lastX: e.clientX,
      lastTime: performance.now(),
      velocity: 0,
      width,
    };
  };

  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d || e.pointerId !== d.pointerId) return;
    const mx = e.clientX - d.x;
    const my = e.clientY - d.y;
    if (Math.hypot(mx, my) > TAP_CANCEL_PX) {
      d.moved = true;
      movedRef.current = true;
    }
    if (!d.lock) {
      if (Math.abs(mx) < TAP_CANCEL_PX && Math.abs(my) < TAP_CANCEL_PX) return;
      d.lock = Math.abs(mx) > Math.abs(my) * 1.2 ? 'x' : 'y';
      if (d.lock === 'x') {
        setDragging(true);
        const neighbor = resolveNeighbor(pane, mx);
        if (neighbor) setPeekPane(neighbor);
        try {
          e.currentTarget.setPointerCapture(e.pointerId);
        } catch {
          /* pointer already ended */
        }
      }
    }
    if (d.lock !== 'x') return;
    const now = performance.now();
    const dt = now - d.lastTime;
    if (dt > 0) {
      d.velocity = d.velocity * 0.4 + ((e.clientX - d.lastX) / dt) * 0.6;
      d.lastX = e.clientX;
      d.lastTime = now;
    }
    const neighbor = resolveNeighbor(pane, mx);
    if (neighbor && neighbor !== peekPane) setPeekPane(neighbor);
    d.dx = clampDragDx(pane, mx, d.width);
    setDx(d.dx);
  };

  const finish = (commit: boolean, pointerId?: number) => {
    const d = drag.current;
    if (!d || (pointerId !== undefined && pointerId !== d.pointerId)) return;
    drag.current = null;
    if (d.moved) {
      movedRef.current = true;
      suppressUntilRef.current = performance.now() + 300;
    }
    if (d.lock !== 'x') return;
    const threshold = Math.min(72, d.width * 0.22);
    const nextPane = commit ? resolveSwipedPane(pane, d.dx, d.velocity, threshold) : pane;
    setDragging(false);
    setDx(0);
    if (nextPane !== pane) {
      navigator.vibrate?.(8);
      onChangePane(nextPane);
    } else if (pane === 'cover') {
      window.clearTimeout(unmountTimer.current);
      unmountTimer.current = window.setTimeout(() => setPeekPane(null), 320);
    }
  };

  return { stageRef, dx, dragging, peekPane, movedRef, suppressUntilRef, onPointerDown, onPointerMove, finish };
}

/**
 * 3-pane swipe stage (`Теги ← Обложка → Текст`) for the mobile player.
 * The center cover determines intrinsic height so swiping keeps lower controls locked at 0px shift.
 */
export function MobileCoverThreePaneStage({
  pane,
  onChangePane,
  immersion = false,
  tags,
  cover,
  lyrics,
}: {
  pane: MobilePlayerStagePane;
  onChangePane: (next: MobilePlayerStagePane) => void;
  immersion?: boolean;
  tags: ReactNode;
  cover: ReactNode;
  lyrics: ReactNode;
}) {
  const activePane: MobilePlayerStagePane = immersion ? 'cover' : pane;
  const { stageRef, dx, dragging, peekPane, movedRef, suppressUntilRef, onPointerDown, onPointerMove, finish } = useThreePaneSwipe(
    activePane,
    onChangePane,
    immersion,
  );
  const mountTags = !immersion && (activePane === 'tags' || peekPane === 'tags');
  const mountLyrics = !immersion && (activePane === 'lyrics' || peekPane === 'lyrics');
  const offset = PANE_OFFSET[activePane];

  return (
    <div>
      <div
        ref={stageRef}
        data-mobile-stage
        data-stage-pane={activePane}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={(e) => finish(true, e?.pointerId)}
        onPointerCancel={(e) => finish(false, e?.pointerId)}
        onClickCapture={(e) => {
          if (!movedRef.current && performance.now() >= suppressUntilRef.current) return;
          movedRef.current = false;
          e.preventDefault();
          e.stopPropagation();
        }}
        className="relative touch-pan-y overflow-x-clip pt-2"
      >
        <div
          className={cx(
            'flex w-full items-stretch will-change-transform',
            !dragging && 'transition-transform duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
          )}
          style={{
            transform: dx ? `translateX(calc(${offset} + ${dx}px))` : `translateX(${offset})`,
          }}
        >
          <div
            className="relative w-full shrink-0"
            aria-hidden={activePane !== 'tags' && !dragging}
            inert={activePane !== 'tags' && !dragging}
          >
            <div className="absolute inset-0 px-4">{mountTags ? tags : null}</div>
          </div>
          <div
            className={cx('w-full shrink-0', immersion ? 'px-4' : 'px-6')}
            aria-hidden={activePane !== 'cover' && !dragging}
            inert={activePane !== 'cover' && !dragging}
          >
            {cover}
          </div>
          <div
            className="relative w-full shrink-0"
            aria-hidden={activePane !== 'lyrics' && !dragging}
            inert={activePane !== 'lyrics' && !dragging}
          >
            <div className="absolute inset-0 px-3">{mountLyrics ? lyrics : null}</div>
          </div>
        </div>
      </div>
      {!immersion && (
        <div role="tablist" aria-label="Экран обложки" className="flex items-center justify-center gap-1 px-6 pt-1">
          {STAGE_PANES.map(([id, label]) => {
            const active = activePane === id;
            return (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => onChangePane(id)}
                className="group flex min-h-11 items-center justify-center px-1"
              >
                <span
                  className={cx(
                    'inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium transition-colors duration-150',
                    active ? 'bg-fg/14 text-fg' : 'text-muted group-hover:text-fg',
                  )}
                >
                  <span
                    aria-hidden="true"
                    className={cx('h-1.5 w-1.5 rounded-full transition-colors', active ? 'bg-accent' : 'bg-fg/25')}
                  />
                  {label}
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

function NewTagInlineForm({
  online,
  busy,
  onCreate,
}: {
  online: boolean;
  busy: boolean;
  onCreate: (name: string) => Promise<boolean>;
}) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');

  if (!online) {
    return <p className="pt-1 text-xs text-dim">Новые теги можно создавать, когда есть связь с сервером.</p>;
  }
  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="inline-flex min-h-11 items-center gap-1.5 rounded-full border border-dashed border-line px-3.5 text-xs font-semibold text-accent transition-colors hover:border-accent/60 hover:bg-accent/10 active:scale-[0.97]"
      >
        <Icon name="plus" size={14} />
        <span>Новый тег</span>
      </button>
    );
  }
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        const trimmed = name.trim();
        if (!trimmed || busy) return;
        void onCreate(trimmed).then((ok) => {
          if (ok) {
            setName('');
            setOpen(false);
          }
        });
      }}
      className="flex items-center gap-2 pt-1"
    >
      <input
        type="text"
        value={name}
        onChange={(e) => setName(e.target.value)}
        placeholder="Название тега"
        aria-label="Название нового тега"
        maxLength={64}
        autoFocus
        className="input min-w-0 flex-1 !py-1.5"
      />
      <button
        type="submit"
        disabled={busy || !name.trim()}
        className="inline-flex min-h-11 shrink-0 items-center justify-center rounded-xl bg-accent px-3.5 text-xs font-semibold text-on-accent disabled:opacity-45"
      >
        {busy ? <Spinner size={14} /> : 'Создать'}
      </button>
      <button
        type="button"
        onClick={() => {
          setOpen(false);
          setName('');
        }}
        className="inline-flex min-h-11 shrink-0 items-center justify-center rounded-xl px-2.5 text-xs font-medium text-muted hover:text-fg"
      >
        Отмена
      </button>
    </form>
  );
}

/** Interactive tags pane shown when swiping left-to-right from the mobile player cover. */
export function MobilePlayerTagsPane({ track, info }: { track: ListenTrack; info: ListenOut | null }) {
  const tagsState = useTags();
  const online = useHubReachable();
  const [pendingId, setPendingId] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);

  const libraryId = info?.track_id ?? track.library_track_id ?? null;
  const key = !isUpload(track) ? tagKey({ library_track_id: libraryId }) : null;

  if (!key) {
    return (
      <div
        data-mobile-tags-pane
        className="flex h-full flex-col items-center justify-center rounded-2xl border border-line/60 bg-surface/75 px-6 text-center backdrop-blur-md"
      >
        <Icon name="tag" size={26} className="mb-2 text-dim" />
        <p className="text-sm font-semibold text-fg">Теги недоступны</p>
        <p className="mt-1 text-xs leading-relaxed text-muted">
          {isUpload(track)
            ? 'Загруженные с устройства файлы нельзя отмечать тегами.'
            : 'Трек ещё не в библиотеке — скачайте или добавьте в плейлист, чтобы ставить теги.'}
        </p>
      </div>
    );
  }

  const assignedSet = new Set(tagsState.map[key] ?? []);
  const ownTags = tagsState.groups.find((g) => g.id === 'own')?.tags ?? [];
  const assignedOwn = ownTags.filter((t) => assignedSet.has(t.id));
  const availableOwn = ownTags.filter((t) => !assignedSet.has(t.id));
  const autoGroups = tagsState.groups
    .filter((g) => g.id !== 'own')
    .map((g) => ({ ...g, tags: g.tags.filter((t) => assignedSet.has(t.id)) }))
    .filter((g) => g.tags.length > 0);

  const toggleTag = async (tag: Tag, remove: boolean) => {
    if (pendingId !== null) return;
    setPendingId(tag.id);
    const res = await assignTrackTags([key], remove ? [] : [tag.id], remove ? [tag.id] : []);
    setPendingId(null);
    if (res.ok && res.waits) {
      toast('Сохранено — отправится при подключении', 'info');
    }
  };

  const createTag = async (title: string): Promise<boolean> => {
    if (!online || creating) return false;
    setCreating(true);
    const created = await attempt(() => api.tagCreate(title));
    if (created) {
      const data = await attempt(() => api.tags());
      if (data) setTagsData(data);
      await assignTrackTags([key], [created.id], []);
      toast(`Тег «${created.name}» добавлен`, 'success');
    }
    setCreating(false);
    return Boolean(created);
  };

  return (
    <section
      data-mobile-tags-pane
      data-pull-ignore
      aria-label="Теги трека"
      className="no-scrollbar flex h-full flex-col gap-3 overflow-y-auto overscroll-contain rounded-2xl border border-line/60 bg-surface/75 p-4 backdrop-blur-md"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Icon name="tag" size={16} className="text-accent" />
          <h2 className="text-sm font-bold text-fg">Теги трека</h2>
        </div>
        <button
          type="button"
          onClick={() => openTagsSheet([key], track.title)}
          className="inline-flex min-h-11 items-center rounded-lg px-2.5 text-xs font-medium text-muted hover:text-fg"
        >
          Настроить
        </button>
      </div>

      {!tagsState.loaded ? (
        <Loading text="Загружаем теги…" />
      ) : (
        <>
          <div>
            <div className="pb-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted">Мои теги</div>
            {assignedOwn.length > 0 ? (
              <div className="flex flex-wrap gap-1.5">
                {assignedOwn.map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    disabled={pendingId === t.id}
                    aria-label={`Убрать тег «${t.name}»`}
                    onClick={() => void toggleTag(t, true)}
                    className="inline-flex min-h-11 items-center gap-1.5 rounded-full border border-accent/35 bg-accent/18 px-3.5 text-xs font-semibold text-accent transition-transform active:scale-[0.96] disabled:opacity-50"
                  >
                    <span>{tagLabel(t)}</span>
                    {pendingId === t.id ? <Spinner size={12} /> : <Icon name="x" size={13} />}
                  </button>
                ))}
              </div>
            ) : (
              <p className="text-xs text-dim">
                {availableOwn.length > 0 ? 'Своих тегов пока нет — выберите ниже.' : 'Своих тегов пока нет — создайте новый ниже.'}
              </p>
            )}
          </div>

          {autoGroups.map((g) => (
            <div key={g.id}>
              <div className="pb-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted">{g.title}</div>
              <div className="flex flex-wrap gap-1.5">
                {g.tags.map((t) => (
                  <span
                    key={t.id}
                    className="inline-flex items-center rounded-full bg-fg/8 px-3 py-1.5 text-xs font-medium text-fg/85"
                  >
                    {tagLabel(t)}
                  </span>
                ))}
              </div>
            </div>
          ))}

          <div className="border-t border-line/60 pt-2.5">
            <div className="pb-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted">Добавить тег</div>
            <div className="flex flex-wrap gap-1.5">
              {availableOwn.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  disabled={pendingId === t.id}
                  aria-label={`Добавить тег «${t.name}»`}
                  onClick={() => void toggleTag(t, false)}
                  className="inline-flex min-h-11 items-center gap-1 rounded-full bg-fg/10 px-3.5 text-xs font-medium text-fg transition-colors hover:bg-fg/16 active:scale-[0.96] disabled:opacity-50"
                >
                  {pendingId === t.id ? <Spinner size={12} /> : <Icon name="plus" size={13} className="text-muted" />}
                  <span>{tagLabel(t)}</span>
                </button>
              ))}
              <NewTagInlineForm online={online} busy={creating} onCreate={createTag} />
            </div>
          </div>
        </>
      )}
    </section>
  );
}
