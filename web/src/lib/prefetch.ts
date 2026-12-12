import { api } from '../api/client';
import { queryClient, rememberSnapshot } from './queryClient';
import { qk } from './queryKeys';

export function warmRoute(to: string) {
  const net = (navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string } }).connection;
  if (!navigator.onLine || net?.saveData || net?.effectiveType?.includes('2g')) return;
  const match = /^\/(playlist|album|artist)\/([^/?]+)$/.exec(to);
  if (!match && to !== '/liked') return;
  const kind = match?.[1] ?? 'liked';
  const id = match ? decodeURIComponent(match[2]) : '';
  const keep = id ? kind + ':' + id : kind;
  const queryKey = kind === 'playlist' ? qk.library.playlist(id) : kind === 'liked' ? qk.library.liked() : qk.source(keep, 0);
  void queryClient.prefetchQuery({
    queryKey,
    queryFn: async ({ signal }) => {
      const data = await (kind === 'playlist' ? api.playlist(id, signal) : kind === 'liked' ? api.ndLiked(signal)
        : kind === 'artist' ? api.artist(id, signal) : api.album(id, signal));
      if (!signal.aborted) rememberSnapshot(keep, data);
      return data;
    },
  });
}
