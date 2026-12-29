import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../lib/listen', () => ({ useListen: vi.fn() }));
vi.mock('../lib/wave', () => ({ startWave: vi.fn() }));
vi.mock('../lib/quickPlay', () => ({ playCatalogAlbum: vi.fn(), playNdAlbum: vi.fn() }));

import { externalAlbumMenuEntries } from '../components/EntityMenus';
import { ServiceIcon } from '../components/ServiceBadge';
import { ChatTile, buildShareLinkSlots, chatInitials } from '../components/ShareSheet';

describe('ChatTile initials fallback', () => {
  it('strips parentheses, punctuation, and @handles before taking initials', () => {
    expect(chatInitials('Даниил (alenkimov)')).toBe('ДA');
    expect(chatInitials('Даниил (Аленкимов)')).toBe('ДА');
    expect(chatInitials('Даниил (@alenkimov)')).toBe('Д');
    expect(chatInitials('(Test) User!')).toBe('TU');
    expect(chatInitials('@@@')).toBe('?');
    expect(chatInitials('Даниил (alenkimov)')).not.toContain('(');
  });

  it('always renders the colored initials layer underneath the photo while loading', () => {
    const html = renderToStaticMarkup(
      createElement(ChatTile, {
        chat: { id: 7, title: 'Музыкальный чат', kind: 'group', photo: 'v1' },
        onClick: () => {},
      }),
    );
    expect(html).toContain('relative flex h-[52px] w-[52px] items-center justify-center overflow-hidden rounded-full');
    expect(html).toContain('>МЧ<');
    expect(html).toContain('<img src="/api/telegram/chats/7/photo?v=v1"');
    expect(html).toContain('opacity-0');
    expect(html).not.toContain('bg-raised');
  });

  it('renders only the colored initials layer when no photo is present', () => {
    const html = renderToStaticMarkup(
      createElement(ChatTile, {
        chat: { id: 3, title: 'Мне', kind: 'private', photo: null },
        onClick: () => {},
      }),
    );
    expect(html).toContain('>М<');
    expect(html).not.toContain('<img');
  });
});

describe('ShareSheet & external link Deezer removal', () => {
  it('omits deezer from base slots and filters out cached/legacy deezer extras', () => {
    const slots = buildShareLinkSlots({
      homemusic: 'https://hm.example/t/1',
      links: [
        { service: 'spotify', title: 'Spotify', url: 'https://open.spotify.com/track/1' },
        { service: 'deezer', title: 'Deezer', url: 'https://www.deezer.com/track/1' },
        { service: 'applemusic', title: 'Apple Music', url: 'https://music.apple.com/track/1' },
      ],
    });
    expect(slots.map((s) => s.service)).toEqual(['homemusic', 'spotify', 'yandex', 'ytm', 'applemusic']);
    expect(slots.some((s) => s.service === 'deezer')).toBe(false);
  });

  it('filters out deezer from external album menu entries while keeping Spotify, Yandex, and Apple Music', () => {
    const items = externalAlbumMenuEntries([
      { service: 'deezer', url: 'https://www.deezer.com/album/1' },
      { service: 'dz:123', url: 'https://www.deezer.com/album/123' },
      { service: 'spotify', url: 'https://open.spotify.com/album/1' },
      { service: 'yandex', url: 'https://music.yandex.ru/album/1' },
      { service: 'applemusic', url: 'https://music.apple.com/album/1' },
    ]);
    expect(items.map((x) => x.label)).toEqual([
      'Открыть в Spotify',
      'Открыть в Яндекс Музыке',
      'Открыть в Apple Music',
    ]);
  });
});

describe('ServiceIcon homemusic mark', () => {
  it('renders bare AppLogoMark without the square tile plate', () => {
    const html = renderToStaticMarkup(createElement(ServiceIcon, { service: 'homemusic', size: 38 }));
    expect(html).toContain('viewBox="0 0 256 256"');
    expect(html).not.toContain('rx="56"');
    expect(html).not.toContain('#131316');
  });
});
