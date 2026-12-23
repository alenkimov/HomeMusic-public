import { describe, expect, it } from 'vitest';
import { indexTidyMarks, type MarkProposal } from '../lib/tidyMarks';

const proposal = (overrides: Partial<MarkProposal>): MarkProposal => ({
  id: 1,
  kind: 'double',
  subject_type: 'track',
  subject_id: 10,
  show: { keep_id: null, of_id: null, into_id: null },
  ...overrides,
});

describe('indexTidyMarks', () => {
  it('marks both participants of track and artist conflict pairs', () => {
    const dbl = proposal({ id: 1, kind: 'double', subject_type: 'track', subject_id: 10, show: { keep_id: 20, of_id: null, into_id: null } });
    const lsn = proposal({ id: 2, kind: 'listen', subject_type: 'track', subject_id: 11, show: { keep_id: 21, of_id: null, into_id: null } });
    const ver = proposal({ id: 3, kind: 'version', subject_type: 'track', subject_id: 12, show: { keep_id: null, of_id: 22, into_id: null } });
    const art = proposal({ id: 4, kind: 'artist', subject_type: 'artist', subject_id: 30, show: { keep_id: null, of_id: null, into_id: 40 } });
    const twin = proposal({ id: 5, kind: 'twin', subject_type: 'artist', subject_id: 31, show: { keep_id: null, of_id: null, into_id: 41 } });

    const idx = indexTidyMarks([dbl, lsn, ver, art, twin]);
    expect(idx.get('track:10')?.map((p) => p.id)).toEqual([1]);
    expect(idx.get('track:20')?.map((p) => p.id)).toEqual([1]);
    expect(idx.get('track:11')?.map((p) => p.id)).toEqual([2]);
    expect(idx.get('track:21')?.map((p) => p.id)).toEqual([2]);
    expect(idx.get('track:12')?.map((p) => p.id)).toEqual([3]);
    expect(idx.get('track:22')?.map((p) => p.id)).toEqual([3]);
    expect(idx.get('artist:30')?.map((p) => p.id)).toEqual([4]);
    expect(idx.get('artist:40')?.map((p) => p.id)).toEqual([4]);
    expect(idx.get('artist:31')?.map((p) => p.id)).toEqual([5]);
    expect(idx.get('artist:41')?.map((p) => p.id)).toEqual([5]);
  });
});
