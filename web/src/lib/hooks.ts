import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import type { SourceStatus } from '../api/types';
import { useHubQuery } from './query';
import { qk } from './queryKeys';

export function usePopoverDismiss(open: boolean, ref: RefObject<HTMLElement | null>, onClose: () => void) {
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);
  useEffect(() => {
    if (!open) return;
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === 'Escape' : !ref.current?.contains(e.target as Node)) {
        onCloseRef.current();
      }
    };
    document.addEventListener('pointerdown', close);
    document.addEventListener('keydown', close);
    return () => {
      document.removeEventListener('pointerdown', close);
      document.removeEventListener('keydown', close);
    };
  }, [open, ref]);
}

export function useSourceRequest<T>(
  key: string,
  load: (signal: AbortSignal, onSources: (sources: SourceStatus[]) => void) => Promise<T>,
  revision = 0,
) {
  const [progress, setProgress] = useState<{ key: string; sources: SourceStatus[] }>({ key, sources: [] });
  const res = useHubQuery({
    queryKey: qk.source(key, revision),
    queryFn: async (signal) => {
      setProgress({ key, sources: [] });
      try {
        return await load(signal, (sources) => {
          if (!signal.aborted) setProgress({ key, sources });
        });
      } catch (error) {
        if (!signal.aborted) {
          setProgress((current) => ({
            key,
            sources: current.sources.map((source) =>
              source.state === 'searching' ? { ...source, state: 'error' } : source,
            ),
          }));
        }
        throw error;
      }
    },
    keep: key,
  });
  return { res, sources: progress.key === key ? progress.sources : [] };
}

/** True once `on` has held for `ms` (and false as soon as it does not): a wait shown only when it is one a person
 * notices — a track from the device opens in a fraction of a second, and a ring flashing up for it said «loading». */
export function useLasting(on: boolean, ms = 400): boolean {
  return useDebounced(on, ms) && on;
}

export function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = window.setTimeout(() => setV(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function useInterval(fn: () => void, ms: number | null) {
  const ref = useRef(fn);
  useEffect(() => {
    ref.current = fn;
  }, [fn]);
  useEffect(() => {
    if (ms == null) return;
    const t = window.setInterval(() => ref.current(), ms);
    return () => window.clearInterval(t);
  }, [ms]);
}

const scrollX = new Map<string, number>();

/** Ref for a horizontal row: going to an album and back remounts the row, and the browser only restores
 * the page's vertical scroll. This puts the row back where it was left, per `key`, until a reload. */
export function useRememberScrollX(key: string) {
  return useCallback(
    (el: HTMLElement | null) => {
      if (!el) return;
      const saved = scrollX.get(key);
      if (saved) el.scrollLeft = saved;
      const onScroll = () => scrollX.set(key, el.scrollLeft);
      el.addEventListener('scroll', onScroll, { passive: true });
      return () => el.removeEventListener('scroll', onScroll);
    },
    [key],
  );
}

/** A reload asked for by the Hub's events, which come in bursts (a transfer: one per downloaded track, its progress):
 * the first asks for it in `ms`, the ones until then join it; a page not on screen reloads when it comes back. One
 * reload of a list of thousands of tracks instead of one per event. */
export function useCoalesced(fn: () => void, ms = 3000): () => void {
  const ref = useRef(fn);
  useEffect(() => {
    ref.current = fn;
  }, [fn]);
  const timer = useRef<number | undefined>(undefined);
  const owed = useRef(false);
  useEffect(() => {
    const shown = () => {
      if (document.visibilityState === 'visible' && owed.current && timer.current === undefined) {
        owed.current = false;
        ref.current();
      }
    };
    document.addEventListener('visibilitychange', shown);
    return () => {
      document.removeEventListener('visibilitychange', shown);
      window.clearTimeout(timer.current);
    };
  }, []);
  return useCallback(() => {
    if (timer.current !== undefined) return;
    timer.current = window.setTimeout(() => {
      timer.current = undefined;
      if (document.visibilityState === 'hidden') owed.current = true;
      else ref.current();
    }, ms);
  }, [ms]);
}
