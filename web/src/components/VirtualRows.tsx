import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';

/** A long list (thousands of tracks) drawn only where it is seen: the rows on screen and `overscan` screens' worth
 * around them; the rest is the room it takes (padding above and below), so the page scrolls, and is put back where
 * it was, as if every row were there. A row of 4000 on the page cost seconds to mount on a phone, and every change
 * of a store the rows read (a like, the track playing) went through all of them; the page's own layout (the mini
 * player measuring itself) was a layout of all of them.
 *
 * Rows may differ in height: each drawn row is measured unless its height is supplied. The window scrolls
 * by default. A list inside a scrolling panel or sheet can follow that viewport instead. */

/** What a row measured last, on average — the first guess of the next list (back to a page: its height is right at
 * once and the browser puts the scroll back where it was). */
let lastAverage = 0;

export function scrollContainer(element: HTMLElement): HTMLElement | null {
  for (let parent = element.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
    if (/^(auto|scroll|overlay)$/.test(getComputedStyle(parent).overflowY)) return parent;
  }
  return null;
}

export function VirtualRows<T>({ items, rowKey, render, estimate = 56, rowHeight, overscan = 1.5, nested = false, className }: {
  items: readonly T[];
  rowKey: (item: T, index: number) => string;
  render: (item: T, index: number) => ReactNode;
  /** px: a row's height before any was measured */
  estimate?: number;
  /** px: the exact height when the layout already defines it */
  rowHeight?: (item: T) => number;
  /** screens drawn above and below the one seen */
  overscan?: number;
  nested?: boolean;
  className?: string;
}) {
  const list = useRef<HTMLUListElement>(null);
  const [heights, setHeights] = useState<ReadonlyMap<string, number>>(() => new Map());
  const keys = useMemo(() => items.map(rowKey), [items, rowKey]);

  // where each row begins (px from the list's top); the last entry is the list's height
  const { offsets, average } = useMemo(() => {
    const out = new Float64Array(keys.length + 1);
    if (rowHeight) {
      for (let i = 0; i < keys.length; i++) out[i + 1] = out[i] + rowHeight(items[i]);
      return { offsets: out, average: 0 };
    }
    let sum = 0;
    let count = 0;
    for (const k of keys) {
      const h = heights.get(k);
      if (h !== undefined) { sum += h; count++; }
    }
    const guess = count ? sum / count : lastAverage || estimate;
    for (let i = 0; i < keys.length; i++) out[i + 1] = out[i] + (heights.get(keys[i]) ?? guess);
    return { offsets: out, average: count ? guess : 0 };
  }, [keys, heights, estimate, items, rowHeight]);
  useEffect(() => {
    if (average > 0) lastAverage = average;
  }, [average]);

  const [range, setRange] = useState<[number, number]>(() => [0, Math.min(items.length, 30)]);
  const offsetsRef = useRef(offsets);
  const overscanRef = useRef(overscan);
  const placeRef = useRef<() => void>(() => {});

  useLayoutEffect(() => {
    const el = list.current;
    if (!el) return;
    const viewport = nested ? scrollContainer(el) : null;
    const place = () => {
      const screen = viewport?.clientHeight ?? window.innerHeight;
      if (screen <= 0) return;
      const curOffsets = offsetsRef.current;
      const curOverscan = overscanRef.current;
      const viewportTop = viewport ? viewport.getBoundingClientRect().top + viewport.clientTop : 0;
      const top = viewportTop - el.getBoundingClientRect().top - screen * curOverscan;
      const bottom = top + screen * (1 + 2 * curOverscan);
      const n = curOffsets.length - 1;
      const start = Math.max(0, Math.min(n, firstAfter(curOffsets, top) - 1));
      const end = Math.max(start, Math.min(n, firstAfter(curOffsets, bottom)));
      setRange((r) => (r[0] === start && r[1] === end ? r : [start, end]));
    };
    placeRef.current = place;
    place();
    let frame = 0;
    const later = () => {
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; place(); });
    };
    const onVisible = () => {
      if (document.visibilityState === 'visible') later();
    };
    const scroller = viewport ?? window;
    scroller.addEventListener('scroll', later, { passive: true });
    scroller.addEventListener('scrollend', later, { passive: true });
    window.addEventListener('resize', later);
    window.addEventListener('pageshow', later);
    document.addEventListener('visibilitychange', onVisible);
    const resize = viewport && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(later) : null;
    if (viewport) resize?.observe(viewport);
    return () => {
      cancelAnimationFrame(frame);
      resize?.disconnect();
      scroller.removeEventListener('scroll', later);
      scroller.removeEventListener('scrollend', later);
      window.removeEventListener('resize', later);
      window.removeEventListener('pageshow', later);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [nested]);

  // Recompute visible slice when offsets/overscan change without detaching scroll listeners or cancelling rAF.
  useLayoutEffect(() => {
    offsetsRef.current = offsets;
    overscanRef.current = overscan;
    placeRef.current();
  }, [offsets, overscan]);

  // each drawn row tells its height; a change of any is counted once a frame
  const observerRef = useRef<ResizeObserver | null>(null);
  const nodesRef = useRef(new Set<HTMLLIElement>());
  useEffect(() => {
    if (rowHeight || typeof ResizeObserver === 'undefined') return;
    let frame = 0;
    const pending = new Map<string, number>();
    const obs = new ResizeObserver((entries) => {
      for (const e of entries) {
        const key = (e.target as HTMLElement).dataset.rowKey;
        const h = e.borderBoxSize?.[0]?.blockSize ?? (e.target as HTMLElement).offsetHeight;
        if (key !== undefined && h) pending.set(key, h);
      }
      if (pending.size && !frame) {
        frame = requestAnimationFrame(() => {
          frame = 0;
          const batch = new Map(pending);
          pending.clear();
          setHeights((prev) => {
            let changed = false;
            for (const [k, h] of batch) {
              if (prev.get(k) !== h) { changed = true; break; }
            }
            if (!changed) return prev;
            const next = new Map(prev);
            for (const [k, h] of batch) next.set(k, h);
            return next;
          });
        });
      }
    });
    observerRef.current = obs;
    for (const el of nodesRef.current) obs.observe(el);
    return () => {
      cancelAnimationFrame(frame);
      obs.disconnect();
      observerRef.current = null;
    };
  }, [rowHeight]);
  const watch = useCallback((el: HTMLLIElement | null) => {
    if (!el) return;
    nodesRef.current.add(el);
    observerRef.current?.observe(el);
    return () => {
      nodesRef.current.delete(el);
      observerRef.current?.unobserve(el);
    };
  }, []);

  const n = items.length;
  const start = Math.min(range[0], n);
  const end = Math.min(range[1], n);
  const rows: ReactNode[] = [];
  for (let i = start; i < end; i++) {
    rows.push(
      <li key={keys[i]} data-row-key={keys[i]} ref={rowHeight ? undefined : watch} aria-posinset={i + 1} aria-setsize={n}
        style={rowHeight ? { height: offsets[i + 1] - offsets[i] } : undefined}>
        {render(items[i], i)}
      </li>,
    );
  }
  return (
    <ul ref={list} className={className} style={{ paddingTop: offsets[start], paddingBottom: offsets[n] - offsets[end] }}>
      {rows}
    </ul>
  );
}

/** The first index whose offset is beyond `y` (offsets ascending). */
function firstAfter(offsets: Float64Array, y: number): number {
  let lo = 0;
  let hi = offsets.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (offsets[mid] <= y) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}
