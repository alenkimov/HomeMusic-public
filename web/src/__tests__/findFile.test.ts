import { describe, expect, it } from 'vitest';
import type { Candidate } from '../api/types';
import { mergeStableCandidates } from '../lib/findFile';

function cand(provider: string, provider_id: string, title = 'Song', bitrate_kbps: number | null = 320): Candidate {
  return {
    provider,
    provider_id,
    artist: 'Artist',
    title,
    album: null,
    year: null,
    duration_s: 180,
    bitrate_kbps,
    cover_url: null,
    download_url: null,
    enriched: false,
    page_url: `https://${provider}.test/${provider_id}`,
    score: 0.93,
    explicit: null,
    upload_date: null,
    extra: {},
  };
}

describe('mergeStableCandidates', () => {
  it('keeps already-shown rows in place when late providers arrive', () => {
    const first = [cand('yandex', 'y1'), cand('yandex', 'y2')];
    const afterSlow = mergeStableCandidates(first, [cand('hitmoz', 'h1'), cand('hitmoz', 'h2'), cand('yandex', 'y1')]);
    expect(afterSlow.map((c) => `${c.provider}:${c.provider_id}`)).toEqual([
      'yandex:y1',
      'yandex:y2',
      'hitmoz:h1',
      'hitmoz:h2',
    ]);
  });

  it('keeps reuploads in place when sources finish later', () => {
    const reuploadsFirst = [cand('soundcloud', 's1')];
    const merged = mergeStableCandidates(reuploadsFirst, [cand('hitmos_fm', 'f1'), cand('yandex', 'y1')]);
    expect(merged.map((c) => `${c.provider}:${c.provider_id}`)).toEqual([
      'soundcloud:s1',
      'hitmos_fm:f1',
      'yandex:y1',
    ]);
  });

  it('updates an existing candidate in place and returns the same array when unchanged', () => {
    const initial = [cand('yandex', 'y1', 'Song', null)];
    expect(mergeStableCandidates(initial, [initial[0]])).toBe(initial);

    const enriched = cand('yandex', 'y1', 'Song', 320);
    const updated = mergeStableCandidates(initial, [enriched]);
    expect(updated).toEqual([enriched]);
  });
});
