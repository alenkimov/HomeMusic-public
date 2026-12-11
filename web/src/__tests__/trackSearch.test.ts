import { describe, expect, it } from 'vitest';
import type { TrackOut } from '../api/types';
import {
  buildTrackIndex,
  damerauDistance,
  normalizeSearchText,
  searchTrackIndex,
  swapKeyboardLayout,
  toLatin,
} from '../lib/trackSearch';

function track(title: string, artist: string, album_title?: string, artists?: string[]): TrackOut {
  return {
    ref: `dz:${title}`,
    title,
    artist,
    artists: artists ?? [artist],
    album_title: album_title ?? null,
    duration_s: 180,
    cover_url: null,
  } as TrackOut;
}

describe('trackSearch', () => {
  it('normalizes ё→е, strips Latin diacritics, and keeps й intact', () => {
    expect(normalizeSearchText('Алёна Беседа')).toBe('алена беседа');
    expect(normalizeSearchText('Beyoncé — Déjà Vu!')).toBe('beyonce deja vu');
    expect(normalizeSearchText('Йогурт и ёжик')).toBe('йогурт и ежик');
  });

  it('transliterates Cyrillic and swaps keyboard layout', () => {
    expect(toLatin(normalizeSearchText('Монеточка'))).toBe('monetochka');
    expect(swapKeyboardLayout('fktyf')).toBe('алена');
    expect(swapKeyboardLayout('vjytnjxrf')).toBe('монеточка');
    expect(swapKeyboardLayout('кфььыеушт')).toBe('rammstein');
  });

  it('computes bounded Damerau-Levenshtein with transpositions', () => {
    expect(damerauDistance('алена', 'алена', 1)).toBe(0);
    expect(damerauDistance('аелна', 'алена', 1)).toBe(1);
    expect(damerauDistance('манеточка', 'монеточка', 1)).toBe(1);
    expect(damerauDistance('ramstein', 'rammstein', 1)).toBe(1);
    expect(damerauDistance('abcdef', 'zzzzzz', 2)).toBeGreaterThan(2);
  });

  it('finds Алёна Беседа for Алена, reversed words, typos, and wrong keyboard layout', () => {
    const tracks = [
      track('Просто песня', 'Другой артист', 'Альбом про Алёну'),
      track('Свет', 'Алёна Беседа', 'Вечер'),
      track('Крылья', 'Наутилус Помпилиус'),
      track('Коза', 'Monetochka', 'Раскраски для взрослых'),
      track('Sonne', 'Rammstein', 'Mutter'),
    ];
    const index = buildTrackIndex(tracks);

    // ё → е, and artist match ranks above album match
    const byAlena = searchTrackIndex(index, 'Алена');
    expect(byAlena.map((r) => r.index)).toEqual([1, 0]);

    // reversed word order
    expect(searchTrackIndex(index, 'Беседа Алена').map((r) => r.index)).toEqual([1]);

    // typo tolerance (1 edit in 4-6 chars, transposition)
    expect(searchTrackIndex(index, 'Аелна Бесида').map((r) => r.index)).toEqual([1]);
    expect(searchTrackIndex(index, 'Ramstein').map((r) => r.index)).toEqual([4]);

    // Cyrillic query matching Latin artist via translit
    expect(searchTrackIndex(index, 'Монеточка').map((r) => r.index)).toEqual([3]);

    // Wrong keyboard layout
    expect(searchTrackIndex(index, 'fktyf').map((r) => r.index)).toEqual([1]);
  });

  it('ranks title/artist matches strictly above album and fuzzy matches', () => {
    const tracks = [
      track('Track One', 'Someone', 'Лесник (Альбом)'),
      track('Лесник', 'Король и Шут', 'Будь как дома, путник'),
      track('Лисник', 'Кино', 'Группа крови'),
      track('Про лесника и ночь', 'Другой'),
    ];
    const index = buildTrackIndex(tracks);
    const hits = searchTrackIndex(index, 'Лесник');
    // Exact title "Лесник" first, then substring in title, then album, then fuzzy "Лисник"
    expect(hits[0].index).toBe(1);
    expect(hits.indexOf(hits.find((h) => h.index === 3)!)).toBeLessThan(
      hits.indexOf(hits.find((h) => h.index === 0)!),
    );
    expect(hits.indexOf(hits.find((h) => h.index === 0)!)).toBeLessThan(
      hits.indexOf(hits.find((h) => h.index === 2)!),
    );
  });
});
