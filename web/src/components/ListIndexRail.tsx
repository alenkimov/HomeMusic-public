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

function RailTicks({ ticks, activeTickPos }: { ticks: RailTick[]; activeTickPos: number }) {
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
                ? 'scale-110 font-semibold text-accent'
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
): { bucketIdx: number; localY: number } {
  const rect = el.getBoundingClientRect();
  const usable = Math.max(1, rect.height - RAIL_VERTICAL_PAD * 2);
  const ratio = Math.min(1, Math.max(0, (clientY - (rect.top + RAIL_VERTICAL_PAD)) / usable));
  const bucketIdx = Math.min(
    bucketCount - 1,
    Math.max(0, Math.round(ratio * (bucketCount - 1))),
  );
  const localY = Math.min(Math.max(18, clientY - rect.top), Math.max(18, rect.height - 18));
  return { bucketIdx, localY };
}

function useRailScrub(
  railRef: RefObject<HTMLDivElement | null>,
  railHeight: number,
  buckets: readonly IndexRailBucket[],
  handleRef: RefObject<VirtualRowsHandle | null>,
) {
  const [scrub, setScrub] = useState<{ bucketIdx: number; localY: number } | null>(null);
  const activePointerId = useRef<number | null>(null);
  const rafRef = useRef(0);
  const pendingBucketIdx = useRef<number | null>(null);
  const lastScrolledIndex = useRef<number | null>(null);

  useEffect(() => () => {
    if (rafRef.current) cancelAnimationFrame(rafRef.current);
    setRailScrubbing(false);
  }, []);

  const commitScroll = (bucketIdx: number) => {
    const targetIndex = buckets[bucketIdx]?.index;
    if (targetIndex === undefined || lastScrolledIndex.current === targetIndex) return;
    lastScrolledIndex.current = targetIndex;
    handleRef.current?.scrollToIndex(targetIndex);
  };

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    const el = railRef.current;
    if (e.button !== 0 || railHeight < MIN_VISIBLE_RAIL_HEIGHT || !el || !buckets.length) return;
    e.preventDefault();
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    activePointerId.current = e.pointerId;
    lastScrolledIndex.current = null;
    setRailScrubbing(true);
    const pos = resolvePointerBucket(el, e.clientY, buckets.length);
    setScrub(pos);
    commitScroll(pos.bucketIdx);
  };

  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    const el = railRef.current;
    if (activePointerId.current !== e.pointerId || !el || !buckets.length) return;
    const pos = resolvePointerBucket(el, e.clientY, buckets.length);
    setScrub(pos);
    pendingBucketIdx.current = pos.bucketIdx;
    if (!rafRef.current) {
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = 0;
        if (pendingBucketIdx.current !== null) {
          const idx = pendingBucketIdx.current;
          pendingBucketIdx.current = null;
          commitScroll(idx);
        }
      });
    }
  };

  const finishScrub = (e: PointerEvent<HTMLDivElement>) => {
    if (activePointerId.current !== e.pointerId) return;
    activePointerId.current = null;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    if (rafRef.current) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = 0;
    }
    if (pendingBucketIdx.current !== null) {
      const idx = pendingBucketIdx.current;
      pendingBucketIdx.current = null;
      commitScroll(idx);
    }
    setRailScrubbing(false);
    setScrub(null);
  };

  return { scrub, commitScroll, onPointerDown, onPointerMove, finishScrub };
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
}

export function ListIndexRail({ model, topIndex = 0, handleRef }: ListIndexRailProps) {
  const desktop = useDesktop();
  const railRef = useRef<HTMLDivElement>(null);
  const [railHeight, setRailHeight] = useState(400);
  const [subscribed, setSubscribed] = useState<{ buckets: readonly IndexRailBucket[]; bucketIdx: number } | null>(null);
  const { scrub, commitScroll, onPointerDown, onPointerMove, finishScrub } = useRailScrub(
    railRef,
    railHeight,
    model.buckets,
    handleRef,
  );
  const hiddenByHeight = railHeight < MIN_VISIBLE_RAIL_HEIGHT;
  const { visible, onPointerEnter, onPointerLeave } = useRailVisibility(
    !hiddenByHeight,
    scrub !== null,
    desktop,
  );
  const shown = visible && !hiddenByHeight;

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
    Math.max(0, scrub ? scrub.bucketIdx : activeFromScroll),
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
        scrub ? 'z-30' : 'z-[15]',
        desktop
          ? 'top-[calc(var(--page-top,0px)+var(--hm-page-bar-height,56px)+48px)] bottom-[calc(var(--tabbar-h,0px)+var(--player-h,0px)+16px)] right-[22px] w-6 cursor-pointer items-center'
          : 'top-[calc(var(--page-top,0px)+var(--hm-page-bar-height,56px)+10px)] bottom-[calc(var(--tabbar-h,0px)+var(--player-h,0px)+var(--filter-bar-h,52px)+env(safe-area-inset-bottom,0px)+10px)] right-1 w-11 items-center',
        shown ? 'pointer-events-auto opacity-100' : 'pointer-events-none opacity-0',
      )}
    >
      {scrub && activeBucket && (
        activeBucket.landmark ? (
          <div
            aria-hidden="true"
            style={{ top: scrub.localY }}
            className={cx(
              'pointer-events-none absolute -translate-y-1/2 flex max-w-[224px] items-center gap-2.5 rounded-2xl border border-white/12 bg-surface/95 p-2 pr-3.5 shadow-2xl backdrop-blur-md',
              desktop ? 'right-8' : 'right-11',
            )}
          >
            <Cover src={activeBucket.landmark.cover} size={36} eager />
            <div className="flex min-w-0 flex-col">
              <span className="text-xs font-bold leading-tight text-accent tabular-nums">
                {activeBucket.previewLabel}
              </span>
              <span className="truncate text-xs font-semibold leading-snug text-fg">
                {activeBucket.landmark.title}
              </span>
              {activeBucket.landmark.subtitle && (
                <span className="truncate text-[11px] leading-tight text-muted">
                  {activeBucket.landmark.subtitle}
                </span>
              )}
            </div>
          </div>
        ) : (
          <div
            aria-hidden="true"
            style={{ top: scrub.localY }}
            className={cx(
              'pointer-events-none absolute -translate-y-1/2 whitespace-nowrap rounded-full border border-line bg-surface/95 px-3 py-1.5 text-sm font-semibold text-fg tabular-nums shadow-lg backdrop-blur-md',
              desktop ? 'right-9' : 'right-12',
            )}
          >
            {activeBucket.previewLabel}
          </div>
        )
      )}
      <div
        className={cx(
          'flex h-full flex-col items-center justify-between py-1.5',
          desktop ? 'w-5' : 'w-9 px-1',
        )}
      >
        {!hiddenByHeight && <RailTicks ticks={ticks} activeTickPos={activeTickPos} />}
      </div>
    </div>
  );
}
