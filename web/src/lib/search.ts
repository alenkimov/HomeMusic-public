import { useCallback, useEffect, useMemo, useState } from 'react';
import { api, errorMessage, isAbort } from '../api/client';
import { peekCache, searchStreamPath } from '../api/http';
import type { SearchScope, SearchSnapshot } from '../api/types';

type SearchRun = SearchSnapshot & { loading: boolean; error?: string };

export function useLiveSearch(q: string, scope: SearchScope, enabled: boolean, settled: boolean) {
  const [attempt, setAttempt] = useState(0);
  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  // Returning from an album must render the cached results before scroll restoration.
  const request = useMemo(() => {
    const key = searchStreamPath(q, scope);
    const cached = enabled ? peekCache<SearchSnapshot>(key) : undefined;
    return { key, scope, q, enabled, cached, attempt };
  }, [q, scope, enabled, attempt]);
  const [stream, setStream] = useState<(SearchRun & { request: typeof request })>();

  useEffect(() => {
    if (!request.enabled || request.cached || !settled) return;
    const controller = new AbortController();
    void api.searchLive(request.q, request.scope, (snapshot) => {
      if (!controller.signal.aborted) setStream({ request, loading: true, ...snapshot });
    }, controller.signal).then(() => {
      if (!controller.signal.aborted) setStream((prev) => prev?.request === request ? { ...prev, loading: false } : prev);
    }).catch((error) => {
      if (controller.signal.aborted || isAbort(error)) return;
      setStream((prev) => {
        const current = prev?.request === request ? prev : undefined;
        return {
          request, data: current?.data, loading: false, error: errorMessage(error),
          sources: (current?.sources ?? []).map((source) => source.state === 'searching' ? { ...source, state: 'error' } : source),
        };
      });
    });
    return () => controller.abort();
  }, [request, settled]);

  const current: SearchRun = request.cached ? { ...request.cached, loading: false }
    : stream?.request === request ? stream
    : {
        loading: enabled,
        // Keep the provider strip in place between keystrokes, never replay a previous query's success.
        sources: enabled && stream?.request.scope === scope
          ? stream.sources.map(({ service }) => ({ service, state: 'searching' as const })) : [],
      };
  return { key: request.key, loading: current.loading, sources: current.sources, data: current.data, error: current.error, reload };
}
