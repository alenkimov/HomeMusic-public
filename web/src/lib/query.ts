import { hashKey, useQuery, type QueryKey } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { errorMessage } from '../api/http';
import { pageData } from './pageTiming';
import {
  cancelQuietTimer,
  getSnapshot,
  hydrateSnapshot,
  invalidateQuietly,
  queryClient,
  rememberSnapshot,
} from './queryClient';
import { startupStep } from './startup';

export interface HubQueryState<T> {
  data: T | undefined;
  error: string | undefined;
  loading: boolean;
  reload: (silent?: boolean) => void;
  setData: (v: T | ((prev: T | undefined) => T | undefined)) => void;
}

export interface HubQueryOptions<T> {
  queryKey: QueryKey;
  queryFn: (signal: AbortSignal) => Promise<T>;
  enabled?: boolean;
  /** IndexedDB cold-start snapshot key (`lastStore.ts`). */
  keep?: string;
  staleTime?: number;
}

/** Shared server-state query hook backed by TanStack Query + optional IndexedDB cold-start snapshots. */
export function useHubQuery<T>({
  queryKey,
  queryFn,
  enabled = true,
  keep,
  staleTime,
}: HubQueryOptions<T>): HubQueryState<T> {
  const keyHash = hashKey(queryKey);
  const keyRef = useRef(queryKey);
  const fnRef = useRef(queryFn);
  useEffect(() => {
    keyRef.current = queryKey;
    fnRef.current = queryFn;
  });

  useEffect(() => {
    if (!enabled || !keep) return;
    hydrateSnapshot<T>(keep, keyRef.current, () => {
      startupStep('kept_list_shown');
      pageData('kept');
    });
  }, [enabled, keep, keyHash]);

  const snapshot = keep ? getSnapshot<T>(keep) : undefined;

  const query = useQuery<T>({
    queryKey,
    queryFn: async ({ signal }) => {
      const data = await fnRef.current(signal);
      if (signal.aborted) return data;
      startupStep('hub_list_shown');
      pageData('hub');
      if (keep) rememberSnapshot(keep, data);
      return data;
    },
    enabled,
    ...(staleTime !== undefined ? { staleTime } : {}),
    ...(snapshot !== undefined ? { initialData: snapshot, initialDataUpdatedAt: 0 } : {}),
  });

  const reload = useCallback((silent = false) => {
    const key = keyRef.current;
    if (silent) {
      invalidateQuietly(key);
      return;
    }
    cancelQuietTimer(key);
    void queryClient.refetchQueries({ queryKey: key, exact: true });
  }, []);

  const setData = useCallback((v: T | ((prev: T | undefined) => T | undefined)) => {
    queryClient.setQueryData<T>(keyRef.current, v);
  }, []);

  const error = query.data === undefined && query.error ? errorMessage(query.error) : undefined;
  const loading = enabled && query.data === undefined && (query.isPending || query.isFetching);

  return useMemo(
    () => ({
      data: query.data,
      error,
      loading,
      reload,
      setData,
    }),
    [query.data, error, loading, reload, setData],
  );
}
