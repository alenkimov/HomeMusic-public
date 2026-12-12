import type { DownloadItemOut } from '../api/types';
import { DOWNLOAD_ACTIVE } from './format';

export type DownloadTab = 'now' | 'review' | 'done';

export const isProblem = (x: DownloadItemOut) => x.status === 'failed' || x.status === 'needs_review';
export const tabOf = (x: DownloadItemOut): DownloadTab => (DOWNLOAD_ACTIVE.includes(x.status) ? 'now' : isProblem(x) ? 'review' : 'done');

// Progress events keep unaffected rows by reference. Reuse their searchable text across frames.
const labels = new WeakMap<DownloadItemOut, string>();
function label(item: DownloadItemOut) {
  let text = labels.get(item);
  if (!text) {
    text = [item.title, item.artist, item.album].join(' ').toLocaleLowerCase('ru');
    labels.set(item, text);
  }
  return text;
}

export function groupDownloads(items: readonly DownloadItemOut[], query: string) {
  const needle = query.trim().toLocaleLowerCase('ru');
  const byTab: Record<DownloadTab, DownloadItemOut[]> = { now: [], review: [], done: [] };
  let total = 0;
  for (const item of items) {
    if (item.quiet || item.hidden || (needle && !label(item).includes(needle))) continue;
    byTab[tabOf(item)].push(item);
    total++;
  }
  return { byTab, total };
}
