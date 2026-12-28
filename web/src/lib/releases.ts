import { useQuery } from '@tanstack/react-query';
import { useEffect } from 'react';
import { api } from '../api/client';
import type { ReleasesOut } from '../api/types';
import { useHubQuery } from './query';
import { coalesceInvalidate, onFavoriteChanged, queryClient, rememberSnapshot } from './queryClient';
import { qk } from './queryKeys';
import { useHubReachable } from './reach';
import { applySeen } from './releaseFeed';
import { useRoute } from './router';

const key = qk.library.releases();
const countKey = qk.library.releaseCount;
const freshFor = 90_000;

// Home and the full feed share one request. The sidebar needs only the count on other routes.
export function useReleases() {
  const res = useHubQuery({
    queryKey: key, keep: 'releases', staleTime: freshFor,
    queryFn: (s) => api.releases(s),
  });
  useEffect(() => {
    if (res.data) queryClient.setQueryData(countKey, res.data.unseen);
  }, [res.data]);
  return res;
}

export function useUnseenReleases(): number {
  const { path } = useRoute();
  const online = useHubReachable();
  const { data } = useQuery({
    queryKey: countKey, staleTime: freshFor,
    enabled: online && path !== '/home' && path !== '/subscriptions' && path !== '/',
    queryFn: async () => (await api.releasesCount()).unseen,
  });
  return data ?? 0;
}

onFavoriteChanged(({ artistsChanged }) => {
  if (artistsChanged) coalesceInvalidate('library:releases', key, 400);
});

let generation = 0;
const waiting = new Set<number>();
const sending = new Set<number>();
let timer: ReturnType<typeof setTimeout> | undefined;

export function queueSeen(ids: number[]) {
  for (const id of ids) if (!sending.has(id)) waiting.add(id);
  if (waiting.size && !timer) timer = setTimeout(flushSeen, 600);
}

export function flushSeen() {
  clearTimeout(timer);
  timer = undefined;
  if (!waiting.size) return;
  const account = generation;
  const batch = [...waiting].slice(0, 300);
  for (const id of batch) {
    waiting.delete(id);
    sending.add(id);
  }
  if (waiting.size) timer = setTimeout(flushSeen, 600);
  void api.releasesSeen(batch).then(() => {
    if (generation !== account) return;
    const current = queryClient.getQueryData<ReleasesOut>(key);
    if (!current) return;
    const next = applySeen(current, new Set(batch));
    if (next === current) return;
    queryClient.setQueryData(key, next);
    queryClient.setQueryData(countKey, next.unseen);
    rememberSnapshot('releases', next);
  }, () => {
    // No acknowledgement: keep the unread dots and retry on the next visit.
    if (generation === account) void queryClient.invalidateQueries({ queryKey: key, refetchType: 'none' });
  }).finally(() => {
    if (generation === account) for (const id of batch) sending.delete(id);
  });
}

export function resetReleases() {
  generation++;
  clearTimeout(timer);
  timer = undefined;
  waiting.clear();
  sending.clear();
}
