import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fitTrackColumns, trackGridMinWidth, type TrackColumns } from '../lib/trackColumns';

const ALL_COLUMNS: TrackColumns = {
  album: true,
  tagLang: true,
  tagGenre: true,
  tagOwn: true,
  added: true,
  plays: true,
  spotify: true,
  file: true,
  duration: true,
};

describe('trackColumns & narrow desktop layout', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it('drops optional columns progressively from 70rem down to 30rem while staying above trackGridMinWidth', () => {
    expect(trackGridMinWidth(false)).toBeLessThanOrEqual(27);
    expect(trackGridMinWidth(true)).toBeLessThanOrEqual(27);

    const at94 = fitTrackColumns(94, true, ALL_COLUMNS, 'library');
    expect(at94).toEqual(ALL_COLUMNS);

    const at70 = fitTrackColumns(70, true, ALL_COLUMNS, 'library');
    expect(at70.tagOwn).toBe(false);
    expect(at70.tagLang).toBe(false);
    expect(at70.tagGenre).toBe(false);
    expect(at70.spotify).toBe(true);
    expect(at70.plays).toBe(true);
    expect(at70.file).toBe(true);
    expect(at70.added).toBe(true);
    expect(at70.album).toBe(true);
    expect(at70.duration).toBe(true);

    const at56 = fitTrackColumns(56, true, ALL_COLUMNS, 'library');
    expect(at56.spotify).toBe(false);
    expect(at56.plays).toBe(false);
    expect(at56.file).toBe(true);
    expect(at56.added).toBe(true);
    expect(at56.album).toBe(true);

    const at48 = fitTrackColumns(48, true, ALL_COLUMNS, 'library');
    expect(at48.file).toBe(false);
    expect(at48.added).toBe(true);
    expect(at48.album).toBe(true);
    expect(at48.duration).toBe(true);

    // 760px-800px window width (~43rem panel): added drops, album + duration remain, never compact
    const at43 = fitTrackColumns(43, true, ALL_COLUMNS, 'library');
    expect(at43.added).toBe(false);
    expect(at43.album).toBe(true);
    expect(at43.duration).toBe(true);
    expect(43).toBeGreaterThan(trackGridMinWidth(true));

    const at30 = fitTrackColumns(30, true, ALL_COLUMNS, 'library');
    expect(at30.album).toBe(false);
    expect(at30.duration).toBe(true);
    expect(30).toBeGreaterThan(trackGridMinWidth(true));

    const at28 = fitTrackColumns(28, true, ALL_COLUMNS, 'library');
    expect(at28.duration).toBe(false);
    expect(28).toBeGreaterThan(trackGridMinWidth(true));
  });

  it('keeps desktop TrackTableHeader and ListBar scrollbar clearance when window width < 800px', async () => {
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
      documentElement: { style: { setProperty: vi.fn() } },
    });
    vi.stubGlobal('window', {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout,
      clearTimeout,
      setInterval: vi.fn(() => 1),
      clearInterval: vi.fn(),
      matchMedia: vi.fn((query: string) => ({
        matches: query === '(hover: hover) and (pointer: fine)',
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
      location: { hash: '#/home', origin: 'https://music.example.test' },
    });
    vi.resetModules();
    vi.doMock('../lib/desktop', () => ({
      isDesktop: () => true,
      useDesktop: () => true,
      useWideTable: () => false,
    }));

    const { TrackTableHeader } = await import('../components/catalog');
    const { ListBar } = await import('../components/ListBar');

    const headerHtml = renderToStaticMarkup(
      createElement(TrackTableHeader, { numbered: true, album: true }),
    );
    expect(headerHtml).toContain('Название');
    expect(headerHtml).toContain('Альбом');

    const barHtml = renderToStaticMarkup(
      createElement(ListBar, { title: 'Плейлист', kind: 'Плейлист', back: '/library' }),
    );
    expect(barHtml).toContain('pl-3 pr-5 lg:px-6');
  });
});
