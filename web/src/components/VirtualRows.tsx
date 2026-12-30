import { useEffect, useImperativeHandle, useLayoutEffect, useReducer, useRef, useState, type ReactNode, type Ref } from 'react';
import { cascadeProps, useCascadeOnce } from './Skeletons';
import {
  Virtualizer,
  elementScroll,
  observeElementOffset,
  observeElementRect,
  observeWindowOffset,
  observeWindowRect,
  windowScroll,
  type VirtualizerOptions,
} from '@tanstack/virtual-core';

/** Long-list virtualization backed by `@tanstack/virtual-core`.
 * Renders only visible rows plus overscan inside a `<ul>` with `paddingTop`/`paddingBottom` spacers so normal flow,
 * variable row heights, and drag hit-testing keep working across desktop and iOS Safari. */

export function scrollContainer(element: HTMLElement): HTMLElement | null {
  for (let parent = element.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
    if (/^(auto|scroll|overlay)$/.test(getComputedStyle(parent).overflowY)) return parent;
  }
  return null;
}

export interface VirtualRowsHandle {
  scrollToIndex: (index: number) => void;
  getTopIndex?: () => number;
  subscribeTopIndex?: (cb: (index: number) => void) => () => void;
}

export interface VirtualRowsProps<T> {
  items: readonly T[];
  rowKey: (item: T, index: number) => string;
  render: (item: T, index: number) => ReactNode;
  /** px: a row's height before it is measured */
  estimate?: number;
  /** px: exact height when the layout already defines it */
  rowHeight?: (item: T) => number;
  /** screens' worth of overscan above and below the viewport */
  overscan?: number;
  nested?: boolean;
  className?: string;
  handleRef?: Ref<VirtualRowsHandle>;
  onTopIndexChange?: (index: number) => void;
}

const isCoarsePointer = () =>
  typeof window !== 'undefined' && Boolean(window.matchMedia?.('(pointer: coarse)').matches);

const overscanCount = (screens: number) =>
  isCoarsePointer()
    ? Math.max(4, Math.round(screens * 3))
    : Math.max(8, Math.round(screens * 10));

function useCoreVirtualizer<TScroll extends Element | Window>(
  options: VirtualizerOptions<TScroll, HTMLLIElement>,
): Virtualizer<TScroll, HTMLLIElement> {
  const [, rerender] = useReducer((n: number) => n + 1, 0);
  const resolved: VirtualizerOptions<TScroll, HTMLLIElement> = {
    ...options,
    onChange: (instance, sync) => {
      rerender();
      options.onChange?.(instance, sync);
    },
  };
  const [instance] = useState(() => new Virtualizer(resolved));
  instance.setOptions(resolved);

  useLayoutEffect(() => instance._didMount(), [instance]);
  useLayoutEffect(() => {
    instance._willUpdate();
  });

  return instance;
}

function useVirtualRowsBridge<TScroll extends Element | Window>(
  virtualizer: Virtualizer<TScroll, HTMLLIElement>,
  vItems: ReturnType<Virtualizer<TScroll, HTMLLIElement>['getVirtualItems']>,
  handleRef: Ref<VirtualRowsHandle> | undefined,
  onTopIndexChange: ((index: number) => void) | undefined,
) {
  const topIndexRef = useRef(0);
  const topSubsRef = useRef(new Set<(index: number) => void>());

  useImperativeHandle(
    handleRef,
    () => ({
      scrollToIndex: (index: number) => {
        virtualizer.scrollToIndex(index, { align: 'start' });
      },
      getTopIndex: () => topIndexRef.current,
      subscribeTopIndex: (cb: (index: number) => void) => {
        topSubsRef.current.add(cb);
        return () => {
          topSubsRef.current.delete(cb);
        };
      },
    }),
    [virtualizer],
  );

  const onTopRef = useRef(onTopIndexChange);
  useLayoutEffect(() => {
    onTopRef.current = onTopIndexChange;
  }, [onTopIndexChange]);

  const prevTopRef = useRef<number | undefined>(undefined);
  const offset = virtualizer.scrollOffset ?? 0;
  const topIndex = vItems.find((v) => v.end > offset)?.index ?? vItems[0]?.index;

  useEffect(() => {
    if (topIndex === undefined) {
      prevTopRef.current = undefined;
      return;
    }
    if (prevTopRef.current === topIndex) return;
    prevTopRef.current = topIndex;
    topIndexRef.current = topIndex;
    onTopRef.current?.(topIndex);
    for (const cb of topSubsRef.current) cb(topIndex);
  }, [topIndex]);
}

function VirtualList<T, TScroll extends Element | Window>({
  ref,
  className,
  virtualizer,
  vItems,
  scrollMargin,
  items,
  rowHeight,
  render,
  cascade,
}: {
  ref: Ref<HTMLUListElement>;
  className?: string;
  virtualizer: Virtualizer<TScroll, HTMLLIElement>;
  vItems: ReturnType<Virtualizer<TScroll, HTMLLIElement>['getVirtualItems']>;
  scrollMargin: number;
  items: readonly T[];
  rowHeight?: (item: T) => number;
  render: (item: T, index: number) => ReactNode;
  cascade: boolean;
}) {
  const total = virtualizer.getTotalSize();
  const paddingTop = vItems.length ? Math.max(0, vItems[0].start - scrollMargin) : 0;
  const paddingBottom = vItems.length ? Math.max(0, total - (vItems[vItems.length - 1].end - scrollMargin)) : total;
  const n = items.length;

  return (
    <ul ref={ref} className={className} style={{ paddingTop, paddingBottom }}>
      {vItems.map((v) => {
        const i = v.index;
        const key = String(v.key);
        const cp = cascade ? cascadeProps(i) : {};
        const heightStyle = rowHeight ? { height: rowHeight(items[i]) } : undefined;
        return (
          <li
            key={key}
            data-index={i}
            data-row-key={key}
            ref={rowHeight ? undefined : virtualizer.measureElement}
            aria-posinset={i + 1}
            aria-setsize={n}
            className={cp.className}
            style={heightStyle || cp.style ? { ...heightStyle, ...cp.style } : undefined}
          >
            {render(items[i], i)}
          </li>
        );
      })}
    </ul>
  );
}

function WindowVirtualRows<T>({
  items, rowKey, render, estimate = 56, rowHeight, overscan = 1.5, className, handleRef, onTopIndexChange,
}: VirtualRowsProps<T>) {
  const listRef = useRef<HTMLUListElement>(null);
  const [scrollMargin, setScrollMargin] = useState(0);

  useLayoutEffect(() => {
    const el = listRef.current;
    if (!el) return;
    const measure = () => {
      const next = Math.max(0, Math.round(el.getBoundingClientRect().top + window.scrollY));
      setScrollMargin((prev) => (prev === next ? prev : next));
    };
    measure();
    window.addEventListener('resize', measure);
    const obs = typeof ResizeObserver !== 'undefined' && el.parentElement ? new ResizeObserver(measure) : null;
    if (el.parentElement) obs?.observe(el.parentElement);
    return () => {
      window.removeEventListener('resize', measure);
      obs?.disconnect();
    };
  }, []);

  const virtualizer = useCoreVirtualizer<Window>({
    count: items.length,
    getScrollElement: () => (typeof window === 'undefined' ? null : window),
    observeElementRect: observeWindowRect,
    observeElementOffset: observeWindowOffset,
    scrollToFn: windowScroll,
    initialOffset: () => (typeof window === 'undefined' ? 0 : window.scrollY),
    estimateSize: (i) => (rowHeight ? rowHeight(items[i]) : estimate),
    getItemKey: (i) => rowKey(items[i], i),
    overscan: overscanCount(overscan),
    scrollMargin,
  });

  const vItems = virtualizer.getVirtualItems();
  useVirtualRowsBridge(virtualizer, vItems, handleRef, onTopIndexChange);
  const cascade = useCascadeOnce(items.length > 0);

  return (
    <VirtualList
      ref={listRef}
      className={className}
      virtualizer={virtualizer}
      vItems={vItems}
      scrollMargin={scrollMargin}
      items={items}
      rowHeight={rowHeight}
      render={render}
      cascade={cascade}
    />
  );
}

function NestedVirtualRows<T>({
  items, rowKey, render, estimate = 56, rowHeight, overscan = 1.5, className, handleRef, onTopIndexChange,
}: VirtualRowsProps<T>) {
  const listRef = useRef<HTMLUListElement>(null);
  const [scroller, setScroller] = useState<HTMLElement | null>(null);
  const [scrollMargin, setScrollMargin] = useState(0);

  useLayoutEffect(() => {
    const el = listRef.current;
    if (!el) return;
    const found = scrollContainer(el);
    setScroller(found);
    if (!found) return;
    const measure = () => {
      const next = Math.max(
        0,
        Math.round(el.getBoundingClientRect().top - found.getBoundingClientRect().top + found.scrollTop - found.clientTop),
      );
      setScrollMargin((prev) => (prev === next ? prev : next));
    };
    measure();
    const obs = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measure) : null;
    obs?.observe(found);
    return () => obs?.disconnect();
  }, []);

  const virtualizer = useCoreVirtualizer<HTMLElement>({
    count: items.length,
    getScrollElement: () => scroller,
    observeElementRect,
    observeElementOffset,
    scrollToFn: elementScroll,
    estimateSize: (i) => (rowHeight ? rowHeight(items[i]) : estimate),
    getItemKey: (i) => rowKey(items[i], i),
    overscan: overscanCount(overscan),
    scrollMargin,
  });

  const vItems = virtualizer.getVirtualItems();
  useVirtualRowsBridge(virtualizer, vItems, handleRef, onTopIndexChange);
  const cascade = useCascadeOnce(items.length > 0);

  return (
    <VirtualList
      ref={listRef}
      className={className}
      virtualizer={virtualizer}
      vItems={vItems}
      scrollMargin={scrollMargin}
      items={items}
      rowHeight={rowHeight}
      render={render}
      cascade={cascade}
    />
  );
}

export function VirtualRows<T>(props: VirtualRowsProps<T>) {
  return props.nested ? <NestedVirtualRows {...props} /> : <WindowVirtualRows {...props} />;
}
