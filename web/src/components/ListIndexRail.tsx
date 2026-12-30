import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
  type RefObject,
} from 'react';
import { createPortal } from 'react-dom';
import { useListRailStyle } from '../lib/appearance';
import { useDesktop } from '../lib/desktop';
import {
  activeBucketIndex,
  sampleRailTicks,
  type IndexRailBucket,
  type ListIndexModel,
  type RailTick,
} from '../lib/listIndexRail';
import { setRailScrubbing } from '../lib/scrollVelocity';
import { Cover, cx } from './ui';
import type { VirtualRowsHandle } from './VirtualRows';

const RAIL_VERTICAL_PAD = 6;
const MIN_TICK_HEIGHT = 14;
const MIN_VISIBLE_RAIL_HEIGHT = 80;
const SCRUB_COMMIT_THROTTLE_MS = 32;

function nextBucketFromKey(key: string, current: number, count: number): number | null {
  if (!count) return null;
  const pageStep = Math.max(1, Math.floor(count / 5));
  switch (key) {
    case 'ArrowDown':
    case 'ArrowRight':
      return Math.min(count - 1, current + 1);
    case 'ArrowUp':
    case 'ArrowLeft':
      return Math.max(0, current - 1);
    case 'PageDown':
      return Math.min(count - 1, current + pageStep);
    case 'PageUp':
      return Math.max(0, current - pageStep);
    case 'Home':
      return 0;
    case 'End':
      return count - 1;
    default:
      return null;
  }
}

function RailTicks({
  ticks,
  activeTickPos,
  scrubbing,
}: {
  ticks: RailTick[];
  activeTickPos: number;
  scrubbing: boolean;
}) {
  return (
    <>
      {ticks.map((tick, idx) => {
        const isActive = idx === activeTickPos;
        const isDot = tick.label === '•';
        const isWide = tick.label.length >= 3;
        return (
          <span
            key={`${tick.bucketIndex}:${idx}`}
            aria-hidden="true"
            className={cx(
              'pointer-events-none flex items-center justify-center leading-none tabular-nums transition-[color,transform] duration-75',
              isDot ? 'text-[8px]' : isWide ? 'text-[9px] tracking-tighter drop-shadow-[0_1px_2px_rgba(0,0,0,0.9)]' : 'text-[10px] drop-shadow-[0_1px_2px_rgba(0,0,0,0.9)]',
              isActive
                ? scrubbing
                  ? 'scale-125 font-bold text-accent'
                  : 'scale-110 font-semibold text-accent'
                : isDot
                  ? 'text-dim/55'
                  : 'font-medium text-muted/85',
            )}
          >
            {tick.label}
          </span>
        );
      })}
    </>
  );
}

function resolvePointerBucket(
  el: HTMLDivElement,
  clientY: number,
  bucketCount: number,
): number {
  const rect = el.getBoundingClientRect();
  const usable = Math.max(1, rect.height - RAIL_VERTICAL_PAD * 2);
  const ratio = Math.min(1, Math.max(0, (clientY - (rect.top + RAIL_VERTICAL_PAD)) / usable));
  return Math.min(
    bucketCount - 1,
    Math.max(0, Math.round(ratio * (bucketCount - 1))),
  );
}

function useRailScrub(
  railRef: RefObject<HTMLDivElement | null>,
  railHeight: number,
  buckets: readonly IndexRailBucket[],
  handleRef: RefObject<VirtualRowsHandle | null>,
) {
  const [scrubBucketIdx, setScrubBucketIdx] = useState<number | null>(null);
  const activePointerId = useRef<number | null>(null);
  const timerRef = useRef<number | undefined>(undefined);
  const lastCommitAtRef = useRef(0);
  const pendingBucketIdx = useRef<number | null>(null);
  const lastScrolledIndex = useRef<number | null>(null);

  useEffect(() => () => {
    if (timerRef.current !== undefined) window.clearTimeout(timerRef.current);
    setRailScrubbing(false);
  }, []);

  const commitScroll = (bucketIdx: number) => {
    const targetIndex = buckets[bucketIdx]?.index;
    if (targetIndex === undefined || lastScrolledIndex.current === targetIndex) return;
    lastScrolledIndex.current = targetIndex;
    handleRef.current?.scrollToIndex(targetIndex);
  };

  const flushPending = () => {
    if (pendingBucketIdx.current === null) return;
    const idx = pendingBucketIdx.current;
    pendingBucketIdx.current = null;
    lastCommitAtRef.current = performance.now();
    commitScroll(idx);
  };

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    const el = railRef.current;
    if (e.button !== 0 || railHeight < MIN_VISIBLE_RAIL_HEIGHT || !el || !buckets.length) return;
    e.preventDefault();
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    activePointerId.current = e.pointerId;
    if (timerRef.current !== undefined) {
      window.clearTimeout(timerRef.current);
      timerRef.current = undefined;
    }
    pendingBucketIdx.current = null;
    lastScrolledIndex.current = null;
    setRailScrubbing(true);
    const bucketIdx = resolvePointerBucket(el, e.clientY, buckets.length);
    setScrubBucketIdx(bucketIdx);
    lastCommitAtRef.current = performance.now();
    commitScroll(bucketIdx);
  };

  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    const el = railRef.current;
    if (activePointerId.current !== e.pointerId || !el || !buckets.length) return;
    const bucketIdx = resolvePointerBucket(el, e.clientY, buckets.length);
    setScrubBucketIdx(bucketIdx);
    pendingBucketIdx.current = bucketIdx;
    const elapsed = performance.now() - lastCommitAtRef.current;
    if (elapsed >= SCRUB_COMMIT_THROTTLE_MS) {
      if (timerRef.current !== undefined) {
        window.clearTimeout(timerRef.current);
        timerRef.current = undefined;
      }
      flushPending();
    } else if (timerRef.current === undefined) {
      timerRef.current = window.setTimeout(() => {
        timerRef.current = undefined;
        flushPending();
      }, Math.max(1, SCRUB_COMMIT_THROTTLE_MS - elapsed));
    }
  };

  const finishScrub = (e: PointerEvent<HTMLDivElement>) => {
    if (activePointerId.current !== e.pointerId) return;
    activePointerId.current = null;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    if (timerRef.current !== undefined) {
      window.clearTimeout(timerRef.current);
      timerRef.current = undefined;
    }
    if (pendingBucketIdx.current !== null) {
      const idx = pendingBucketIdx.current;
      pendingBucketIdx.current = null;
      commitScroll(idx);
    }
    setRailScrubbing(false);
    setScrubBucketIdx(null);
  };

  return { scrubBucketIdx, commitScroll, onPointerDown, onPointerMove, finishScrub };
}

function useRailVisibility(enabled: boolean, scrubbing: boolean, desktop: boolean) {
  const [scrolling, setScrolling] = useState(false);
  const [hovered, setHovered] = useState(false);

  useEffect(() => {
    if (!enabled) return;
    let anchorY = window.scrollY;
    let active = false;
    let timer: number | undefined;
    const delay = desktop ? 1100 : 900;

    const onScroll = () => {
      const y = window.scrollY;
      if (!active && Math.abs(y - anchorY) < 10) return;
      anchorY = y;
      active = true;
      setScrolling(true);
      if (timer !== undefined) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        timer = undefined;
        active = false;
        anchorY = window.scrollY;
        setScrolling(false);
      }, delay);
    };

    window.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      window.removeEventListener('scroll', onScroll);
      if (timer !== undefined) window.clearTimeout(timer);
      setScrolling(false);
      setHovered(false);
    };
  }, [enabled, desktop]);

  const visible = enabled && (scrolling || scrubbing || (desktop && hovered));
  const showMobileRail = visible && !desktop;

  useEffect(() => {
    if (!showMobileRail) return;
    document.documentElement.dataset.indexRail = '1';
    return () => {
      delete document.documentElement.dataset.indexRail;
    };
  }, [showMobileRail]);

  return {
    visible,
    onPointerEnter: () => {
      if (desktop && (scrolling || scrubbing)) setHovered(true);
    },
    onPointerLeave: () => setHovered(false),
  };
}

export interface ListIndexRailProps {
  model: ListIndexModel;
  topIndex?: number;
  handleRef: RefObject<VirtualRowsHandle | null>;
  styleMode?: 'labels' | 'tracks';
}

export function ListIndexRail({ model, topIndex = 0, handleRef, styleMode }: ListIndexRailProps) {
  const desktop = useDesktop();
  const accountRailStyle = useListRailStyle();
  const effectiveMode = styleMode ?? accountRailStyle;
  const enabled = effectiveMode !== 'off';
  const railRef = useRef<HTMLDivElement>(null);
  const [railHeight, setRailHeight] = useState(400);
  const [subscribed, setSubscribed] = useState<{ buckets: readonly IndexRailBucket[]; bucketIdx: number } | null>(null);
  const { scrubBucketIdx, commitScroll, onPointerDown, onPointerMove, finishScrub } = useRailScrub(
    railRef,
    railHeight,
    model.buckets,
    handleRef,
  );
  const hiddenByHeight = railHeight < MIN_VISIBLE_RAIL_HEIGHT;
  const { visible, onPointerEnter, onPointerLeave } = useRailVisibility(
    enabled && !hiddenByHeight,
    scrubBucketIdx !== null,
    desktop,
  );
  const shown = enabled && visible && !hiddenByHeight;

  useLayoutEffect(() => {
    const el = railRef.current;
    if (!el) return;
    const measure = () => {
      const next = el.clientHeight;
      setRailHeight((prev) => (prev === next ? prev : next));
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const obs = new ResizeObserver(measure);
    obs.observe(el);
    return () => obs.disconnect();
  }, []);

  useEffect(() => {
    const handle = handleRef.current;
    if (!handle?.subscribeTopIndex) {
      setSubscribed(null);
      return;
    }
    const sync = (rowIdx: number) => {
      const next = activeBucketIndex(model.buckets, rowIdx);
      setSubscribed((prev) => (prev && prev.buckets === model.buckets && prev.bucketIdx === next
        ? prev
        : { buckets: model.buckets, bucketIdx: next }));
    };
    sync(handle.getTopIndex ? handle.getTopIndex() : 0);
    return handle.subscribeTopIndex(sync);
  }, [model.buckets, handleRef]);

  const maxSlots = Math.max(3, Math.floor((railHeight - RAIL_VERTICAL_PAD * 2) / MIN_TICK_HEIGHT));
  const ticks = useMemo(() => sampleRailTicks(model.buckets, maxSlots), [model.buckets, maxSlots]);
  const propBucketIdx = useMemo(() => activeBucketIndex(model.buckets, topIndex), [model.buckets, topIndex]);
  const activeFromScroll = subscribed && subscribed.buckets === model.buckets ? subscribed.bucketIdx : propBucketIdx;
  const currentBucketIdx = Math.min(
    model.buckets.length - 1,
    Math.max(0, scrubBucketIdx !== null ? scrubBucketIdx : activeFromScroll),
  );
  const activeBucket = model.buckets[currentBucketIdx];

  const activeTickPos = useMemo(() => {
    let best = 0;
    for (let i = 0; i < ticks.length; i += 1) {
      if (ticks[i].bucketIndex <= currentBucketIdx) best = i;
      else break;
    }
    return best;
  }, [ticks, currentBucketIdx]);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const nextIdx = nextBucketFromKey(e.key, currentBucketIdx, model.buckets.length);
    if (nextIdx === null) return;
    e.preventDefault();
    commitScroll(nextIdx);
  };

  if (!enabled) return null;

  const scrubHud = scrubBucketIdx !== null && activeBucket ? (
    <div
      aria-hidden="true"
      className="pointer-events-none fixed top-[calc(var(--page-top,0px)+var(--hm-page-bar-height,56px)+10px)] left-[calc(50%+var(--side-w,0px)/2)] z-40 -translate-x-1/2"
    >
      {effectiveMode === 'tracks' && activeBucket.landmark ? (
        <div className="flex w-[min(calc(100vw-5.5rem),21rem)] items-center gap-3 rounded-2xl border border-white/14 bg-surface/96 p-2.5 pr-3.5 shadow-2xl backdrop-blur-md">
          <Cover eager src={activeBucket.landmark.cover} size={44} />
          <div className="flex min-w-0 flex-1 flex-col">
            <span className="text-xs font-bold leading-tight text-accent tabular-nums">
              {activeBucket.previewLabel}
            </span>
            <span className="truncate text-[13px] font-semibold leading-snug text-fg">
              {activeBucket.landmark.title}
            </span>
            {activeBucket.landmark.subtitle && (
              <span className="truncate text-xs leading-tight text-muted">
                {activeBucket.landmark.subtitle}
              </span>
            )}
          </div>
        </div>
      ) : (
        <div className="whitespace-nowrap rounded-full border border-white/14 bg-surface/96 px-4 py-1.5 text-sm font-semibold text-fg tabular-nums shadow-2xl backdrop-blur-md">
          {activeBucket.previewLabel}
        </div>
      )}
    </div>
  ) : null;

  return (
    <div
      ref={railRef}
      role="slider"
      tabIndex={shown ? 0 : -1}
      aria-hidden={!shown || undefined}
      aria-label="Быстрый переход по списку"
      aria-orientation="vertical"
      aria-valuemin={0}
      aria-valuemax={Math.max(0, model.buckets.length - 1)}
      aria-valuenow={currentBucketIdx}
      aria-valuetext={activeBucket?.previewLabel}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={finishScrub}
      onPointerCancel={finishScrub}
      onLostPointerCapture={finishScrub}
      onPointerEnter={onPointerEnter}
      onPointerLeave={onPointerLeave}
      onKeyDown={onKeyDown}
      className={cx(
        'group fixed flex flex-col select-none touch-none transition-opacity duration-150',
        scrubBucketIdx !== null ? 'z-30' : 'z-[15]',
        desktop
          ? 'top-[calc(var(--page-top,0px)+var(--hm-page-bar-height,56px)+48px)] bottom-[calc(var(--tabbar-h,0px)+var(--player-h,0px)+16px)] right-[22px] w-6 cursor-pointer items-center'
          : 'top-[calc(var(--page-top,0px)+var(--hm-page-bar-height,56px)+10px)] bottom-[calc(var(--tabbar-h,0px)+var(--player-h,0px)+var(--filter-bar-h,52px)+env(safe-area-inset-bottom,0px)+10px)] right-1 w-11 items-center',
        shown ? 'pointer-events-auto opacity-100' : 'pointer-events-none opacity-0',
      )}
    >
      {scrubHud && (typeof document !== 'undefined' ? createPortal(scrubHud, document.body) : scrubHud)}
      <div
        className={cx(
          'flex h-full flex-col items-center justify-between py-1.5',
          desktop ? 'w-5' : 'w-9 px-1',
        )}
      >
        {!hiddenByHeight && <RailTicks ticks={ticks} activeTickPos={activeTickPos} scrubbing={scrubBucketIdx !== null} />}
      </div>
    </div>
  );
}
