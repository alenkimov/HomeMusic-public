import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, errorMessage, isAbort } from '../api/client';
import { currentApiAccount, currentSearchCacheEpoch, peekCache, searchCacheKey } from '../api/http';
import type { SearchScope, SearchSnapshot, SourceStatus } from '../api/types';

type SearchRun = SearchSnapshot & { loading: boolean; error?: string };

// Remember the provider list per (account, settings epoch, scope) so the status strip stays visible
// across keystrokes, cached hits and scope toggles without leaking between accounts or settings.
let knownEpochKey = '';
const knownServicesByScope = new Map<SearchScope, string[]>();

function scopeEpochKey(): string {
  return `${currentApiAccount() ?? 'anon'}:${currentSearchCacheEpoch()}`;
}

function getKnownSearchingSources(scope: SearchScope): SourceStatus[] {
  if (knownEpochKey !== scopeEpochKey()) {
    knownEpochKey = scopeEpochKey();
    knownServicesByScope.clear();
  }
  const services = knownServicesByScope.get(scope);
  return services ? services.map((service) => ({ service, state: 'searching' as const })) : [];
}

function rememberSources(scope: SearchScope, sources: readonly SourceStatus[]) {
  if (!sources.length) return;
  const epoch = scopeEpochKey();
  if (knownEpochKey !== epoch) {
    knownEpochKey = epoch;
    knownServicesByScope.clear();
  }
  knownServicesByScope.set(scope, sources.map((s) => s.service));
}

export function resetKnownSearchSources() {
  knownEpochKey = '';
  knownServicesByScope.clear();
}

export function useLiveSearch(q: string, scope: SearchScope, enabled: boolean, settled: boolean) {
  const [reloadState, setReloadState] = useState<{ key: string; n: number }>({ key: '', n: 0 });
  const seqRef = useRef(0);

  const cacheKey = searchCacheKey(q, scope);
  const forceFresh = reloadState.key === cacheKey && reloadState.n > 0;
  const reload = useCallback(() => {
    setReloadState((prev) => ({ key: cacheKey, n: prev.n + 1 }));
  }, [cacheKey]);

  // Returning from an album must render the cached results before scroll restoration.
  const request = useMemo(() => {
    const cached = enabled && !forceFresh ? peekCache<SearchSnapshot>(cacheKey) : undefined;
    if (cached?.sources.length) rememberSources(scope, cached.sources);
    return { key: cacheKey, scope, q, enabled, cached, fresh: forceFresh, attempt: forceFresh ? reloadState.n : 0 };
  }, [cacheKey, scope, q, enabled, forceFresh, reloadState.n]);

  const [stream, setStream] = useState<(SearchRun & { request: typeof request })>();

  useEffect(() => {
    if (!request.enabled || request.cached || (!settled && !request.fresh)) return;
    const runSeq = ++seqRef.current;
    const controller = new AbortController();
    void api
      .searchLive(
        request.q,
        request.scope,
        (snapshot) => {
          if (controller.signal.aborted || seqRef.current !== runSeq) return;
          rememberSources(request.scope, snapshot.sources);
          setStream({ request, loading: true, ...snapshot });
        },
        controller.signal,
        { fresh: request.fresh },
      )
      .then(() => {
        if (controller.signal.aborted || seqRef.current !== runSeq) return;
        setStream((prev) => (prev?.request === request ? { ...prev, loading: false } : prev));
      })
      .catch((error) => {
        if (controller.signal.aborted || seqRef.current !== runSeq || isAbort(error)) return;
        setStream((prev) => {
          const current = prev?.request === request ? prev : undefined;
          const fallbackSources = current?.sources.length ? current.sources : getKnownSearchingSources(request.scope);
          return {
            request,
            data: current?.data,
            loading: false,
            error: errorMessage(error),
            sources: fallbackSources.map((source) => (source.state === 'searching' ? { ...source, state: 'error' } : source)),
          };
        });
      });
    return () => {
      controller.abort();
    };
  }, [request, settled]);

  const current: SearchRun = request.cached
    ? { ...request.cached, loading: false }
    : stream?.request === request
      ? stream
      : {
          loading: enabled,
          // Keep the provider strip in place between keystrokes, cached queries and scope switches;
          // never replay a previous query's success/error state for a new query.
          sources: enabled ? getKnownSearchingSources(scope) : [],
        };

  return {
    key: request.key,
    loading: current.loading,
    sources: current.sources,
    data: current.data,
    error: current.error,
    reload,
  };
}
