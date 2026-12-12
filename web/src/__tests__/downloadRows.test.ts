import { describe, expect, it } from 'vitest';
import type { DownloadItemOut } from '../api/types';
import { groupDownloads } from '../lib/downloadRows';

const row = (id: number, status: string, extra: Partial<DownloadItemOut> = {}) => ({
  id, status, title: 'Положение', artist: 'Скриптонит', album: 'Уроборос', ...extra,
} as DownloadItemOut);

describe('download lists', () => {
  it('keeps actionable failures separate from completed and cancelled items', () => {
    const rows = ['done', 'needs_review', 'cancelled', 'failed', 'downloading', 'queued'].map((state, i) => row(i, state));
    const { byTab, total } = groupDownloads(rows, '');
    expect(byTab.review).toEqual([rows[1], rows[3]]);
    expect(byTab.done).toEqual([rows[0], rows[2]]);
    expect(byTab.now).toEqual([rows[4], rows[5]]);
    expect(total).toBe(6);
  });
  it('hides background jobs and removed items even when searching', () => {
    const items = [row(1, 'done', { quiet: true }), row(2, 'queued', { hidden: true }), row(3, 'failed')];
    for (const query of ['', '  СКРИПТОНИТ ', 'уроборос', 'полож']) {
      const result = groupDownloads(items, query);
      expect(result.total).toBe(1);
      expect(result.byTab.review[0]).toBe(items[2]);
    }
  });
  it('reindexes a changed item while retaining the other 4999 identities', () => {
    const rows = Array.from({ length: 5000 }, (_, i) => row(i, 'done'));
    expect(groupDownloads(rows, 'магнит').total).toBe(0);
    rows[3000] = { ...rows[3000], album: 'Магнит' };
    const filtered = groupDownloads(rows, 'магнит');
    expect(filtered.byTab.done).toEqual([rows[3000]]);
    expect(groupDownloads(rows, '').byTab.done[4999]).toBe(rows[4999]);
  });
});
