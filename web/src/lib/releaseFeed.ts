import type { ReleasesOut } from '../api/types';
import { plural } from './format';

const dateLabel = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long' });
const fullDate = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' });

export function releaseDay(iso: string, today = new Date()): string {
  const d = new Date(iso + 'T00:00:00');
  const midnight = Date.UTC(today.getFullYear(), today.getMonth(), today.getDate());
  const days = (midnight - Date.parse(iso)) / 86_400_000;
  if (days === 0) return 'Сегодня';
  if (days === 1) return 'Вчера';
  if (days > 1 && days < 7) return days + ' ' + plural(days, ['день', 'дня', 'дней']) + ' назад';
  return (d.getFullYear() === today.getFullYear() ? dateLabel : fullDate).format(d);
}

/** One release can have several provider rows. Keep any new rows from a concurrent refresh. */
export function applySeen(feed: ReleasesOut, ids: ReadonlySet<number>): ReleasesOut {
  const counts = new Map<string, number>();
  let unseen = 0;
  let changed = false;
  const items = feed.items.map((r) => {
    if (!r.new) return r;
    const left = r.unseen_ids?.filter((id) => !ids.has(id));
    if (!left || left.length) {
      unseen++;
      counts.set(r.artist_ref, (counts.get(r.artist_ref) ?? 0) + 1);
    }
    if (!left || left.length === r.unseen_ids.length) return r;
    changed = true;
    return { ...r, new: !!left.length, unseen_ids: left };
  });
  if (!changed) return feed;
  const following = feed.following.map((f) => {
    const n = counts.get(f.ref) ?? 0;
    return f.new === n ? f : { ...f, new: n };
  });
  return { ...feed, items, following, unseen };
}
