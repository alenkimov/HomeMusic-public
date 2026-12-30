import { createElement, createRef, type ReactElement, type RefObject } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { VirtualRowsHandle } from '../components/VirtualRows';
import { buildAlphaIndex, buildDateIndex } from '../lib/listIndexRail';

function makeAlphaModel() {
  const items = Array.from({ length: 45 }, (_, idx) => ({
    name: `${String.fromCharCode(65 + (idx % 5))} item ${idx}`,
  }));
  const model = buildAlphaIndex(items, (x) => x.name);
  if (!model) throw new Error('Expected non-null alpha model');
  return model;
}

describe('ListIndexRail & row more cross-fade', () => {
  beforeEach(() => {
    const store = new Map<string, string>();
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v); },
      removeItem: (k: string) => { store.delete(k); },
    });
    vi.stubGlobal('document', {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      hidden: true,
      visibilityState: 'hidden',
      body: { dataset: {} },
      documentElement: { dataset: {}, style: { setProperty: vi.fn() } },
    });
    vi.stubGlobal('window', {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      scrollY: 0,
      setTimeout,
      clearTimeout,
      setInterval: vi.fn(() => 1),
      clearInterval: vi.fn(),
      matchMedia: vi.fn(() => ({
        matches: false,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
      location: { hash: '#/library', origin: 'https://music.example.test' },
    });
    vi.doMock('react-dom', async () => {
      const actual = await vi.importActual<typeof import('react-dom')>('react-dom');
      return {
        ...actual,
        createPortal: (node: unknown) => node,
      };
    });
    vi.resetModules();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.doMock('react-dom', async () => {
      const actual = await vi.importActual<typeof import('react-dom')>('react-dom');
      return {
        ...actual,
        createPortal: (node: unknown) => node,
      };
    });
    vi.resetModules();
  });

  it('renders mobile ListIndexRail hidden at rest, below ListBar, and aligned over the more column', async () => {
    vi.doMock('../lib/desktop', () => ({
      isDesktop: () => false,
      useDesktop: () => false,
      useWideTable: () => false,
    }));

    const { ListIndexRail } = await import('../components/ListIndexRail');
    const html = renderToStaticMarkup(
      createElement(ListIndexRail, {
        model: makeAlphaModel(),
        topIndex: 0,
        handleRef: createRef<VirtualRowsHandle | null>(),
      }),
    );

    expect(html).toContain('role="slider"');
    expect(html).toContain('opacity-0');
    expect(html).toContain('pointer-events-none');
    expect(html).toContain('tabindex="-1"');
    expect(html).toContain('aria-hidden="true"');
    expect(html).toContain('z-[15]');
    expect(html).not.toContain('z-30');
    expect(html).toContain('--hm-page-bar-height,56px');
    expect(html).not.toContain('+88px');
    expect(html).toContain('--filter-bar-h,52px');
    expect(html).toContain('right-1 w-11 items-center');
    expect(html).toContain('w-9 px-1');
    expect(html).not.toContain('border-white/8');
    expect(html).not.toContain('bg-bg/88');
    expect(html).not.toContain('backdrop-blur-md');
    expect(html).toContain('drop-shadow-[0_1px_2px_rgba(0,0,0,0.9)]');
  });

  it('renders desktop ListIndexRail hidden at rest with +48px header clearance', async () => {
    vi.doMock('../lib/desktop', () => ({
      isDesktop: () => true,
      useDesktop: () => true,
      useWideTable: () => true,
    }));

    const { ListIndexRail } = await import('../components/ListIndexRail');
    const html = renderToStaticMarkup(
      createElement(ListIndexRail, {
        model: makeAlphaModel(),
        topIndex: 0,
        handleRef: createRef<VirtualRowsHandle | null>(),
      }),
    );

    expect(html).toContain('opacity-0');
    expect(html).toContain('pointer-events-none');
    expect(html).toContain('z-[15]');
    expect(html).toContain('top-[calc(var(--page-top,0px)+var(--hm-page-bar-height,56px)+48px)]');
    expect(html).toContain('right-[22px] w-6');
    expect(html).toContain('w-5');
    expect(html).not.toContain('group-hover:border-line/60');
    expect(html).not.toContain('backdrop-blur-sm');
  });

  it('marks TrackMenuButton and ArtistRow more buttons with data-row-more and opacity transition', async () => {
    const { TrackMenuButton } = await import('../components/TrackMenu');
    const { ArtistRow } = await import('../components/Artist');

    const rowMoreHtml = renderToStaticMarkup(
      createElement(TrackMenuButton, {
        track: { title: 'Track', artist: 'Artist', ref: 'ym:1' },
      }),
    );
    expect(rowMoreHtml).toContain('data-row-more=""');
    expect(rowMoreHtml).toContain('transition-opacity');
    expect(rowMoreHtml).toContain('duration-150');

    const playerMoreHtml = renderToStaticMarkup(
      createElement(TrackMenuButton, {
        track: { title: 'Track', artist: 'Artist', ref: 'ym:1' },
        inPlayer: true,
      }),
    );
    expect(playerMoreHtml).not.toContain('data-row-more');

    const artistMoreHtml = renderToStaticMarkup(
      createElement(ArtistRow, {
        artist: { name: 'Artist', to: '/artist/1' },
        onMenu: vi.fn(),
      }),
    );
    expect(artistMoreHtml).toContain('data-row-more=""');
    expect(artistMoreHtml).toContain('transition-opacity');
    expect(artistMoreHtml).toContain('duration-150');
  });

  it('builds 4-digit year labels in multi-year date index models', () => {
    const items = Array.from({ length: 45 }, (_, idx) => ({
      added_at: `${2024 + (idx % 3)}-0${1 + (idx % 9)}-15T10:00:00Z`,
    }));
    const model = buildDateIndex(items, (x) => x.added_at);
    expect(model?.mode).toBe('date');
    expect(model?.buckets.some((b) => b.railLabel === '2026')).toBe(true);
  });

  it('clears scrub state when pointer capture is lost mid-scrub (onLostPointerCapture)', async () => {
    const states: unknown[] = [];
    const refs: Array<{ current: unknown }> = [];
    let stateIdx = 0;
    let refIdx = 0;

    vi.doMock('react', async () => {
      const actual = await vi.importActual<typeof import('react')>('react');
      return {
        ...actual,
        useState: <T,>(init: T | (() => T)) => {
          const i = stateIdx++;
          if (!(i in states)) states[i] = typeof init === 'function' ? (init as () => T)() : init;
          const set = (next: T | ((prev: T) => T)) => {
            states[i] = typeof next === 'function' ? (next as (prev: T) => T)(states[i] as T) : next;
          };
          return [states[i] as T, set] as const;
        },
        useRef: <T,>(init: T) => {
          const i = refIdx++;
          if (!(i in refs)) refs[i] = { current: init };
          return refs[i] as { current: T };
        },
        useEffect: () => {},
        useLayoutEffect: () => {},
        useMemo: <T,>(fn: () => T) => fn(),
        useSyncExternalStore: <T,>(_sub: (cb: () => void) => () => void, snap: () => T) => snap(),
      };
    });
    vi.doMock('../lib/desktop', () => ({
      isDesktop: () => false,
      useDesktop: () => false,
      useWideTable: () => false,
    }));

    const { ListIndexRail } = await import('../components/ListIndexRail');
    const scrollToIndex = vi.fn<(index: number) => void>();
    const handleRef: RefObject<VirtualRowsHandle | null> = { current: { scrollToIndex } };
    const model = makeAlphaModel();

    interface RailElementProps {
      className: string;
      onPointerDown: (e: unknown) => void;
      onPointerUp: (e: unknown) => void;
      onPointerCancel: (e: unknown) => void;
      onLostPointerCapture: (e: unknown) => void;
    }

    const renderRail = (): ReactElement<RailElementProps> => {
      stateIdx = 0;
      refIdx = 0;
      const el = ListIndexRail({ model, topIndex: 0, handleRef });
      if (!el) throw new Error('Expected ListIndexRail element');
      return el as ReactElement<RailElementProps>;
    };

    const el1 = renderRail();
    expect(typeof el1.props.onLostPointerCapture).toBe('function');
    expect(el1.props.onLostPointerCapture).toBe(el1.props.onPointerUp);
    expect(el1.props.onLostPointerCapture).toBe(el1.props.onPointerCancel);

    // Attach mock DOM element to railRef (first ref created in ListIndexRail).
    refs[0].current = {
      clientHeight: 400,
      getBoundingClientRect: () => ({ top: 0, height: 400 }),
    };

    const releasePointerCapture = vi.fn();
    el1.props.onPointerDown({
      button: 0,
      pointerId: 9,
      clientY: 160,
      preventDefault: vi.fn(),
      stopPropagation: vi.fn(),
      currentTarget: {
        setPointerCapture: vi.fn(),
        hasPointerCapture: () => true,
        releasePointerCapture,
      },
    });

    const el2 = renderRail();
    expect(el2.props.className).toContain('z-30');
    expect(scrollToIndex).toHaveBeenCalled();

    // Dropping OS pointer capture without pointerup must still clear scrub state.
    el2.props.onLostPointerCapture({
      pointerId: 9,
      currentTarget: {
        hasPointerCapture: () => false,
        releasePointerCapture,
      },
    });

    const el3 = renderRail();
    expect(el3.props.className).toContain('z-[15]');
    expect(el3.props.className).not.toContain('z-30');
  });

  it('returns null when list_rail_style is off and renders top-center pill in labels mode vs landmark card in tracks mode', async () => {
    const states: unknown[] = [];
    const refs: Array<{ current: unknown }> = [];
    let stateIdx = 0;
    let refIdx = 0;

    vi.doMock('react', async () => {
      const actual = await vi.importActual<typeof import('react')>('react');
      return {
        ...actual,
        useState: <T,>(init: T | (() => T)) => {
          const i = stateIdx++;
          if (!(i in states)) states[i] = typeof init === 'function' ? (init as () => T)() : init;
          const set = (next: T | ((prev: T) => T)) => {
            states[i] = typeof next === 'function' ? (next as (prev: T) => T)(states[i] as T) : next;
          };
          return [states[i] as T, set] as const;
        },
        useRef: <T,>(init: T) => {
          const i = refIdx++;
          if (!(i in refs)) refs[i] = { current: init };
          return refs[i] as { current: T };
        },
        useEffect: () => {},
        useLayoutEffect: () => {},
        useMemo: <T,>(fn: () => T) => fn(),
        useSyncExternalStore: <T,>(_sub: (cb: () => void) => () => void, snap: () => T) => snap(),
      };
    });
    vi.doMock('../lib/desktop', () => ({
      isDesktop: () => false,
      useDesktop: () => false,
      useWideTable: () => false,
    }));

    const { ListIndexRail } = await import('../components/ListIndexRail');
    const { setListRailStyle } = await import('../lib/appearance');
    const baseModel = makeAlphaModel();
    const landmarkModel = {
      ...baseModel,
      buckets: baseModel.buckets.map((bucket, idx) => ({
        ...bucket,
        landmark: {
          cover: `https://cdn.example.test/cover-${idx}.jpg`,
          title: `Landmark Title ${idx}`,
          subtitle: `Landmark Artist ${idx}`,
        },
      })),
    };
    const handleRef: RefObject<VirtualRowsHandle | null> = { current: { scrollToIndex: vi.fn() } };

    setListRailStyle('off');
    stateIdx = 0;
    refIdx = 0;
    expect(ListIndexRail({ model: landmarkModel, handleRef })).toBeNull();

    setListRailStyle('tracks');
    const renderRail = (styleMode?: 'labels' | 'tracks') => {
      stateIdx = 0;
      refIdx = 0;
      return ListIndexRail({ model: landmarkModel, handleRef, styleMode });
    };

    const el1 = renderRail('tracks') as ReactElement<{ onPointerDown: (e: unknown) => void }>;
    refs[0].current = {
      clientHeight: 400,
      getBoundingClientRect: () => ({ top: 0, height: 400 }),
    };

    el1.props.onPointerDown({
      button: 0,
      pointerId: 3,
      clientY: 160,
      preventDefault: vi.fn(),
      stopPropagation: vi.fn(),
      currentTarget: {
        setPointerCapture: vi.fn(),
        hasPointerCapture: () => true,
        releasePointerCapture: vi.fn(),
      },
    });

    const tracksHtml = renderToStaticMarkup(renderRail('tracks'));
    expect(tracksHtml).toContain('left-[calc(50%+var(--side-w,0px)/2)]');
    expect(tracksHtml).toContain('-translate-x-1/2');
    expect(tracksHtml).toContain('z-40');
    expect(tracksHtml).toContain('w-[min(calc(100vw-5.5rem),21rem)]');
    expect(tracksHtml).toContain('Landmark Title');
    expect(tracksHtml).toContain('Landmark Artist');
    expect(tracksHtml).toContain('width="44" height="44"');
    expect(tracksHtml).toContain('scale-125 font-bold text-accent');
    expect(tracksHtml).not.toContain('max-w-[224px]');

    const labelsHtml = renderToStaticMarkup(renderRail('labels'));
    expect(labelsHtml).toContain('left-[calc(50%+var(--side-w,0px)/2)]');
    expect(labelsHtml).toContain('rounded-full border border-white/14 bg-surface/96 px-4 py-1.5');
    expect(labelsHtml).not.toContain('Landmark Title');
    expect(labelsHtml).not.toContain('<img');
  });
});
