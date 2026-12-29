import { describe, expect, it } from 'vitest';
import { activeLine, breakAt, isCleanCachedTranslation, type LyricsLine, type LyricsTranslation, type LyricsWord } from '../lib/lyrics';
import { groupWords } from '../components/LyricsKaraoke';

const sample: LyricsLine[] = [
  { t: 10_000, end: 13_000, text: 'First line', words: null, opposite: false, bg: null },
  { t: 14_000, end: 17_000, text: 'Second line', words: null, opposite: true, bg: null },
  { t: 30_000, end: 33_000, text: 'After instrumental', words: null, opposite: false, bg: null },
];

const renderGroups = (words: LyricsWord[], text: string) =>
  groupWords(words, text)
    .map((g) => `${g.spaceBefore ? ' ' : ''}${g.items.map((x) => x.text).join('')}${g.spaceAfter ? ' ' : ''}`)
    .join('');

describe('lyrics timing helpers', () => {
  it('finds the active line with binary search', () => {
    expect(activeLine(sample, 0)).toBe(-1);
    expect(activeLine(sample, 9_999)).toBe(-1);
    expect(activeLine(sample, 10_000)).toBe(0);
    expect(activeLine(sample, 13_999)).toBe(0);
    expect(activeLine(sample, 14_000)).toBe(1);
    expect(activeLine(sample, 30_000)).toBe(2);
    expect(activeLine(sample, 90_000)).toBe(2);
  });

  it('detects long intros and instrumental breaks', () => {
    expect(breakAt(sample, -1, 2_000)).toEqual({ left: 8_000, total: 10_000 });
    expect(breakAt(sample, 0, 13_500)).toBeNull();
    expect(breakAt(sample, 1, 16_000)).toBeNull();
    expect(breakAt(sample, 1, 18_000)).toEqual({ left: 12_000, total: 13_000 });
    expect(breakAt(sample, 2, 35_000)).toBeNull();
  });

  it('preserves word spaces outside inline-block spans for legacy, bare, and syllable formats', () => {
    // Legacy stored words with trailing spaces inside w.text
    const legacy: LyricsWord[] = [
      { t: 0, text: 'Мы ', end: null, part: false },
      { t: 300, text: 'психопаты ', end: null, part: false },
      { t: 700, text: '(whoa), ', end: null, part: false },
      { t: 1000, text: 'флексим', end: null, part: false },
    ];
    const gLegacy = groupWords(legacy, 'Мы психопаты (whoa), флексим');
    expect(gLegacy.every((g) => g.items.every((x) => !/\s/.test(x.text)))).toBe(true);
    expect(renderGroups(legacy, 'Мы психопаты (whoa), флексим')).toBe('Мы психопаты (whoa), флексим');

    // Bare GPU-aligned words with no spaces in w.text
    const bare: LyricsWord[] = [
      { t: 0, text: 'Мы', end: 250, part: false },
      { t: 300, text: 'психопаты', end: 650, part: false },
    ];
    expect(renderGroups(bare, 'Мы психопаты')).toBe('Мы психопаты');

    // Syllable-split TTML/Spicy words using part: true
    const syllables: LyricsWord[] = [
      { t: 0, text: 'good', end: 250, part: true },
      { t: 250, text: 'bye', end: 600, part: false },
      { t: 700, text: 'now', end: 1000, part: false },
    ];
    const gSyl = groupWords(syllables, 'goodbye now');
    expect(gSyl).toHaveLength(2);
    expect(gSyl[0].items.map((x) => x.text)).toEqual(['good', 'bye']);
    expect(renderGroups(syllables, 'goodbye now')).toBe('goodbye now');
  });
});

describe('isCleanCachedTranslation', () => {
  const base: LyricsTranslation = {
    status: 'ready',
    lang: 'ru',
    detected: 'en',
    provider: 'llm',
    provider_title: 'Helium',
    model: 'helium',
    lines: ['Привет'],
    edited: [],
  };

  it('accepts human, helium, cloud, and non-ready translations while rejecting legacy machine/local models', () => {
    expect(isCleanCachedTranslation(null)).toBe(false);
    expect(isCleanCachedTranslation(undefined)).toBe(false);
    expect(isCleanCachedTranslation({ ...base, status: 'same', provider: null, model: null, lines: [] })).toBe(true);
    expect(isCleanCachedTranslation({ ...base, status: 'skipped', provider: null, model: null, lines: [] })).toBe(true);
    expect(isCleanCachedTranslation({ ...base, status: 'none', provider: null, model: null, lines: [] })).toBe(true);
    expect(isCleanCachedTranslation({ ...base, provider: 'amalgama', model: null })).toBe(true);
    expect(isCleanCachedTranslation({ ...base, provider: 'genius', model: null })).toBe(true);
    expect(isCleanCachedTranslation({ ...base, provider: 'llm', model: 'helium' })).toBe(true);
    expect(isCleanCachedTranslation({ ...base, provider: 'llm_human', model: 'helium' })).toBe(true);
    expect(isCleanCachedTranslation({ ...base, provider: 'llm', model: 'anthropic/claude-haiku-5.5' })).toBe(true);

    expect(isCleanCachedTranslation({ ...base, provider: 'google', model: null })).toBe(false);
    expect(isCleanCachedTranslation({ ...base, provider: 'mymemory', model: null })).toBe(false);
    expect(isCleanCachedTranslation({ ...base, provider: 'test', model: null })).toBe(false);
    expect(isCleanCachedTranslation({ ...base, provider: 'llm', model: null })).toBe(false);
    expect(isCleanCachedTranslation({ ...base, provider: 'llm', model: '' })).toBe(false);
    expect(isCleanCachedTranslation({ ...base, provider: 'llm', model: 'gemma4:12b' })).toBe(false);
    expect(isCleanCachedTranslation({ ...base, provider: 'llm_human', model: 'amalgama+gemma4:12b' })).toBe(false);
    expect(isCleanCachedTranslation({ ...base, provider: 'llm', model: 'ollama/qwen2.5' })).toBe(false);
  });
});
