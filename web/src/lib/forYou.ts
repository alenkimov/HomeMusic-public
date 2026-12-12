import { api } from '../api/client';
import { useHubEvent } from './events';
import { useHubQuery } from './query';
import { invalidateForYou } from './queryClient';
import { qk } from './queryKeys';

function useForYou() {
  const res = useHubQuery({
    queryKey: qk.forYou.list(),
    queryFn: (s) => api.forYou(s),
    keep: 'for-you',
  });
  useHubEvent('library', (e) => ['discoveries', 'mix'].includes((e as { kind?: string }).kind ?? '') && res.reload(true));
  return res.data ?? [];
}

/** How many tracks each list of «Для вас» has now, by its kind — `mix`, `weekly` and the lists of a rule: what stands
 * under its name, as under a playlist's. Not known yet (nothing was made): no number. */
export function useForYouCounts(): Record<string, number | undefined> {
  return useForYouSummary().counts;
}

/** The lists with a mix or an issue made since the user last opened them: «новый». */
export function useForYouSummary() {
  const lists = useForYou();
  return {
    counts: Object.fromEntries(lists.map((x) => [x.kind, x.count ?? undefined])),
    fresh: new Set<string>(lists.filter((x) => x.fresh).map((x) => x.kind)),
  };
}

/** The latest mix or issue of the list is on screen: it is not new any more, here and on the Hub. */
export function forYouOpened(kind: string) {
  if (kind !== 'mix' && kind !== 'weekly') return;
  api.forYouSeen(kind).then(() => invalidateForYou(), (e) => console.debug('forYouSeen failed', e));
}
