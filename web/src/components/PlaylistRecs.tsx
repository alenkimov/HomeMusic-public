import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, isAbort } from '../api/client';
import type { WaveTrackOut } from '../api/types';
import { listen, useTrackListenPhase } from '../lib/listen';
import { listenTrack } from '../lib/playList';
import { refreshPlaylist } from '../lib/querySync';
import { useHubReachable } from '../lib/reach';
import { toast, toastError } from '../lib/ui';
import { titleWithVersion } from '../lib/versionLabels';
import { Icon } from './Icon';
import { TrackCell } from './Track';
import { Button, IconButton, SkeletonRows, Spinner, cx } from './ui';

const VISIBLE_COUNT = 10;
const FETCH_COUNT = 16;

function RecRow({
  track,
  queue,
  adding,
  onAdd,
  onHide,
}: {
  track: WaveTrackOut;
  queue: readonly ReturnType<typeof listenTrack>[];
  adding: boolean;
  onAdd: () => void;
  onHide: () => void;
}) {
  const phase = useTrackListenPhase(track.ref);
  const playing = phase === 'playing' || phase === 'resolving' || phase === 'loading';
  const asTrack = useMemo(() => listenTrack(track), [track]);
  const artistText = track.artists?.length ? track.artists.join(', ') : track.artist;

  return (
    <div className="group flex min-h-14 items-center gap-2 rounded-lg px-2 py-1 transition-colors hover:bg-fg/[0.06] sm:px-3">
      <button
        type="button"
        onClick={() => listen(asTrack, queue, 'playlist')}
        aria-label={`Послушать «${titleWithVersion(track.title, track)}»`}
        className="flex min-w-0 flex-1 items-center gap-3 text-left"
      >
        <TrackCell
          track={{
            title: titleWithVersion(track.title, track),
            cover: track.cover_small_url || track.cover_url,
            identity: asTrack,
          }}
          playing={playing}
          sub={
            <span className="flex items-center gap-1.5">
              {track.explicit && (
                <span
                  aria-label="Ненормативная лексика"
                  className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-[3px] bg-fg/15 text-[10px] font-bold leading-none text-muted"
                >
                  E
                </span>
              )}
              <span className="truncate">{artistText}</span>
            </span>
          }
        />
      </button>
      <div className="flex shrink-0 items-center gap-1">
        <IconButton
          icon="x"
          size={16}
          label={`Не рекомендовать «${track.title}» здесь`}
          onClick={onHide}
          className="w-9 text-muted opacity-60 transition-opacity hover:text-fg hover:opacity-100 sm:opacity-0 sm:group-hover:opacity-100 sm:focus-visible:opacity-100"
        />
        <button
          type="button"
          disabled={adding}
          onClick={onAdd}
          className={cx(
            'inline-flex h-8 min-w-[5.5rem] items-center justify-center gap-1.5 rounded-full border border-line px-3.5 text-xs font-semibold text-fg transition hover:border-fg hover:bg-fg/[0.06] active:scale-[0.97] disabled:opacity-60',
          )}
        >
          {adding ? <Spinner size={13} /> : 'Добавить'}
        </button>
      </div>
    </div>
  );
}

/** Recommended tracks below a non-empty user playlist («Рекомендации · На основе этого плейлиста»). */
export function PlaylistRecs({ playlistId, trackCount }: { playlistId: string; trackCount: number }) {
  const online = useHubReachable();
  const rootRef = useRef<HTMLElement>(null);
  const startedRef = useRef(false);
  const [pool, setPool] = useState<WaveTrackOut[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [addingRef, setAddingRef] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const fetchBatch = useCallback(async (refresh: boolean, exclude: string[]) => {
    abortRef.current?.abort();
    const ctl = new AbortController();
    abortRef.current = ctl;
    if (refresh) setRefreshing(true);
    else setLoading(true);
    setError(null);
    try {
      const res = await api.playlistRecs(playlistId, { limit: FETCH_COUNT, refresh, exclude }, ctl.signal);
      if (ctl.signal.aborted) return;
      setPool(res.tracks);
      setLoaded(true);
    } catch (e) {
      if (isAbort(e) || ctl.signal.aborted) return;
      setError('Не удалось подобрать рекомендации');
    } finally {
      if (!ctl.signal.aborted) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, [playlistId]);

  useEffect(() => {
    if (!online || trackCount <= 0 || startedRef.current) return;
    const node = rootRef.current;
    if (!node) return;
    const trigger = () => {
      if (startedRef.current) return;
      startedRef.current = true;
      void fetchBatch(false, []);
    };
    if (typeof IntersectionObserver === 'undefined') {
      const id = window.setTimeout(trigger, 0);
      return () => window.clearTimeout(id);
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          observer.disconnect();
          trigger();
        }
      },
      { rootMargin: '400px 0px' },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [online, trackCount, fetchBatch]);

  useEffect(() => () => abortRef.current?.abort(), []);

  const shown = useMemo(() => pool.slice(0, VISIBLE_COUNT), [pool]);
  const recQueue = useMemo(() => shown.map(listenTrack), [shown]);

  if (trackCount <= 0 || !online) return null;

  const handleAdd = async (track: WaveTrackOut) => {
    if (addingRef) return;
    setAddingRef(track.ref);
    try {
      await api.playlistRecAdd(playlistId, track.ref);
      setPool((prev) => prev.filter((item) => item.ref !== track.ref));
      refreshPlaylist(playlistId);
      toast(`«${titleWithVersion(track.title, track)}» добавлен в плейлист`, 'success');
    } catch (e) {
      toastError(e);
    } finally {
      setAddingRef(null);
    }
  };

  const handleHide = async (track: WaveTrackOut) => {
    setPool((prev) => prev.filter((item) => item.ref !== track.ref));
    try {
      await api.playlistRecHide(playlistId, { ref: track.ref, artist: track.artist, title: track.title });
    } catch (e) {
      toastError(e);
    }
  };

  const handleRefresh = () => {
    if (refreshing || loading) return;
    void fetchBatch(true, shown.map((t) => t.ref));
  };

  return (
    <section
      ref={rootRef}
      aria-label="Рекомендации для плейлиста"
      className="mt-8 border-t border-line/60 px-2 pb-10 pt-6 lg:px-4"
      style={{ contentVisibility: 'auto', containIntrinsicSize: 'auto none auto 420px' }}
    >
      <div className="mb-3 flex items-end justify-between gap-3 px-2 sm:px-3">
        <div>
          <h2 className="text-lg font-bold tracking-tight text-fg sm:text-xl">Рекомендации</h2>
          <p className="text-xs text-muted sm:text-sm">На основе этого плейлиста</p>
        </div>
        {loaded && shown.length > 0 && (
          <Button
            small
            variant="ghost"
            busy={refreshing}
            onClick={handleRefresh}
            className="shrink-0 text-muted hover:text-fg"
          >
            <Icon name="refresh" size={15} />
            Обновить
          </Button>
        )}
      </div>

      {loading && !shown.length ? (
        <SkeletonRows n={5} />
      ) : error && !shown.length ? (
        <div className="flex items-center justify-between gap-3 px-3 py-4 text-sm text-muted">
          <span>{error}</span>
          <Button small variant="ghost" onClick={() => void fetchBatch(false, [])}>Повторить</Button>
        </div>
      ) : shown.length > 0 ? (
        <>
          <div className="flex flex-col">
            {shown.map((track) => (
              <RecRow
                key={track.ref}
                track={track}
                queue={recQueue}
                adding={addingRef === track.ref}
                onAdd={() => void handleAdd(track)}
                onHide={() => void handleHide(track)}
              />
            ))}
          </div>
          <div className="mt-4 flex justify-end px-2 sm:px-3">
            <Button small variant="ghost" busy={refreshing} onClick={handleRefresh}>
              Обновить
            </Button>
          </div>
        </>
      ) : loaded ? (
        <p className="px-3 py-3 text-sm text-muted">Пока нет подходящих рекомендаций.</p>
      ) : null}
    </section>
  );
}
