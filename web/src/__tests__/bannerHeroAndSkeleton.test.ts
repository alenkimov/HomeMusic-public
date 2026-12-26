import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

describe('Variant A full-bleed banner header & route PageSkeleton', () => {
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
      documentElement: { style: { setProperty: vi.fn() } },
    });
    vi.stubGlobal('window', {
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout,
      clearTimeout,
      setInterval: vi.fn(() => 1),
      clearInterval: vi.fn(),
      matchMedia: vi.fn(() => ({
        matches: false,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
      location: { hash: '#/home', origin: 'https://music.example.test' },
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('keeps ListBar transparent with dark protective capsules and hides kind label over wide banners', async () => {
    const { ListBar } = await import('../components/ListBar');
    const overBannerHtml = renderToStaticMarkup(
      createElement(ListBar, {
        title: 'Ado',
        kind: 'Артист',
        back: '/search',
        overBanner: true,
        menu: createElement('button', { type: 'button' }, '⋯'),
      }),
    );
    expect(overBannerHtml).toContain('bg-transparent');
    expect(overBannerHtml).not.toContain('bg-bg/72');
    expect(overBannerHtml).toContain('bg-black/52');
    expect(overBannerHtml).toContain('from-black/55');
    expect(overBannerHtml).not.toContain('>Артист<');

    const regularHtml = renderToStaticMarkup(
      createElement(ListBar, {
        title: 'Ado',
        kind: 'Артист',
        back: '/search',
      }),
    );
    expect(regularHtml).toContain('bg-bg/72');
    expect(regularHtml).toContain('>Артист<');
  });

  it('marks wide ArtistBanner with data-hero-bleed and data-hero-art for pull-to-zoom', async () => {
    const { ArtistBanner } = await import('../pages/Artist');
    const wideHtml = renderToStaticMarkup(
      createElement(ArtistBanner, {
        name: 'Ado',
        banner: '/api/img/banner.jpg',
        photo: '/api/img/photo.jpg',
      }),
    );
    expect(wideHtml).toContain('data-hero-bleed=""');
    expect(wideHtml).toContain('data-hero-art=""');
    expect(wideHtml).toContain('hm-artist-wide');

    const portraitHtml = renderToStaticMarkup(
      createElement(ArtistBanner, {
        name: 'Ado',
        photo: '/api/img/photo.jpg',
      }),
    );
    expect(portraitHtml).not.toContain('data-hero-bleed');
    expect(portraitHtml).not.toContain('hm-artist-wide');
  });

  it('renders safe-area aware PageSkeleton with delayed fade-in instead of bare top-left bar', async () => {
    const { PageSkeleton } = await import('../components/ui');
    const html = renderToStaticMarkup(createElement(PageSkeleton));
    expect(html).toContain('role="status"');
    expect(html).toContain('aria-busy="true"');
    expect(html).toContain('pt-bar-safe');
    expect(html).toContain('hm-delayed-skeleton');
  });
});
