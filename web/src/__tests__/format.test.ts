import { describe, expect, it } from 'vitest';
import { fmtDuration, fmtLength, fmtSize, parseTime, plural, tracksWord } from '../lib/format';
import { spotifyURL } from '../lib/spotify';

describe('format helpers', () => {
  it('formats durations and lengths', () => {
    expect(fmtDuration(null)).toBe('');
    expect(fmtDuration(0)).toBe('');
    expect(fmtDuration(65)).toBe('1:05');
    expect(fmtDuration(3661)).toBe('1:01:01');
    expect(fmtLength(1800)).toBe('30 мин');
    expect(fmtLength(4320)).toBe('1 ч 12 мин');
  });

  it('treats timezone-less ISO strings from the Hub as UTC', () => {
    expect(parseTime('2026-10-20T08:15:00').toISOString()).toBe('2026-10-20T08:15:00.000Z');
    expect(parseTime('2026-10-20T08:15:00+03:00').toISOString()).toBe('2026-10-20T05:15:00.000Z');
  });

  it('pluralizes Russian track counts and formats sizes', () => {
    expect(plural(1, ['трек', 'трека', 'треков'])).toBe('трек');
    expect(plural(2, ['трек', 'трека', 'треков'])).toBe('трека');
    expect(plural(5, ['трек', 'трека', 'треков'])).toBe('треков');
    expect(plural(11, ['трек', 'трека', 'треков'])).toBe('треков');
    expect(tracksWord(21)).toBe('21 трек');
    expect(fmtSize(512)).toBe('512 Б');
    expect(fmtSize(1024 * 1024 * 3.5)).toBe('3,5 МБ');
  });

  it('extracts Spotify URLs and URIs from pasted text', () => {
    expect(spotifyURL('listen https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT?si=1 now'))
      .toBe('https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT?si=1');
    expect(spotifyURL('spotify:album:1234567890123456789012')).toBe('spotify:album:1234567890123456789012');
    expect(spotifyURL('https://example.com/track/1')).toBeUndefined();
  });
});
