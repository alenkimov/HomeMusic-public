import { useCallback, useEffect, useRef, useState } from 'react';
import { api, withQuery } from '../api/client';
import type { CensorHitOut } from '../api/types';
import { pause } from '../lib/listen';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { toast } from '../lib/ui';
import { Icon } from './Icon';
import { cx } from './ui';

interface ActivePlay {
  url: string;
  at: number;
  hitIndex: number | null;
  excerptStart: number | null;
}

// Only one Tidy waveform snippet plays across the whole page at a time.
let stopCurrentPlayer: (() => void) | null = null;

function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/** Interactive loudness waveform with red markers for detected vocal censorship cuts.
 * Clicking a red segment (or its timestamp chip) plays a server-cut excerpt starting 2s before the cut;
 * clicking anywhere else on the waveform seeks & plays the full track from that moment. */
export function CensorWaveform({
  trackId,
  fileUid,
  durationS,
  hits,
}: {
  trackId: number;
  fileUid?: string | null;
  durationS?: number | null;
  hits: readonly CensorHitOut[];
}) {
  const res = useHubQuery({
    queryKey: qk.system.trackPeaks(trackId, fileUid),
    queryFn: (signal) => api.trackPeaks(trackId, fileUid, signal),
  });
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const stateRef = useRef<ActivePlay | null>(null);
  const stopRef = useRef<(() => void) | null>(null);
  const [playing, setPlaying] = useState<ActivePlay | null>(null);

  const resetAudio = useCallback(() => {
    stateRef.current = null;
    const prev = audioRef.current;
    audioRef.current = null;
    if (prev) {
      prev.pause();
      prev.onloadedmetadata = prev.ontimeupdate = prev.onended = prev.onerror = null;
      prev.removeAttribute('src');
      prev.load();
    }
  }, []);

  const stop = useCallback(() => {
    if (stopCurrentPlayer === stopRef.current) stopCurrentPlayer = null;
    resetAudio();
    setPlaying(null);
  }, [resetAudio]);

  useEffect(() => {
    stopRef.current = stop;
    return () => stop();
  }, [stop]);

  const bars = res.data?.peaks ?? [];
  const length = res.data?.length ?? durationS ?? 0;

  const startPlay = (url: string, opts: { seek?: number; hitIndex?: number | null; excerptStart?: number | null }) => {
    const { seek, hitIndex = null, excerptStart = null } = opts;
    if (stateRef.current?.url === url && seek == null && stateRef.current.hitIndex === hitIndex) {
      stop();
      return;
    }
    if (stopCurrentPlayer && stopCurrentPlayer !== stop) stopCurrentPlayer();
    resetAudio();
    pause();
    stopCurrentPlayer = stop;

    const initial: ActivePlay = { url, at: excerptStart ?? seek ?? 0, hitIndex, excerptStart };
    const el = new Audio(url);
    audioRef.current = el;
    stateRef.current = initial;
    setPlaying(initial);

    el.onloadedmetadata = () => {
      if (seek != null && excerptStart == null) {
        el.currentTime = Math.min(seek, el.duration || seek);
      }
    };
    el.ontimeupdate = () => {
      if (audioRef.current !== el) return;
      setPlaying({ ...initial, at: (excerptStart ?? 0) + el.currentTime });
    };
    el.onended = stop;
    const fail = () => {
      if (audioRef.current !== el) return;
      stop();
      toast('Не удалось воспроизвести файл', 'error');
    };
    el.onerror = fail;
    void el.play().catch(fail);
  };

  const playHit = (index: number) => {
    const h = hits[index];
    if (!h) return;
    if (playing?.hitIndex === index) {
      stop();
      return;
    }
    const hitStart = h.at_ms / 1000;
    const hitEnd = Math.max(hitStart + 0.5, h.end_ms / 1000);
    const from = Math.max(0, Number((hitStart - 2).toFixed(2)));
    const to = Number((length > 0 ? Math.min(length, hitEnd + 2.5) : hitEnd + 2.5).toFixed(2));
    const url = withQuery(`/api/quality/track/${trackId}/audio`, {
      file_uid: fileUid ?? undefined,
      start: from,
      end: to > from + 0.5 ? to : from + 5,
    });
    startPlay(url, { hitIndex: index, excerptStart: from });
  };

  const playFull = (seekSeconds?: number) => {
    const url = withQuery(`/api/quality/track/${trackId}/audio`, {
      file_uid: fileUid ?? undefined,
    });
    startPlay(url, { seek: seekSeconds, hitIndex: null, excerptStart: null });
  };

  const n = Math.min(112, bars.length);
  const minVisualSpan = length > 0 && n > 0 ? (length / n) * 1.4 : 0.8;
  const spans = hits.map((h, index) => {
    const rawStart = h.at_ms / 1000;
    const rawEnd = Math.max(rawStart + 0.3, h.end_ms / 1000);
    const mid = (rawStart + rawEnd) / 2;
    const half = Math.max((rawEnd - rawStart) / 2, minVisualSpan / 2);
    const from = Math.max(0, mid - half);
    const to = length > 0 ? Math.min(length, mid + half) : mid + half;
    return { index, hit: h, rawStart, from, to };
  });

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2.5">
        <button
          type="button"
          aria-label={playing ? 'Пауза' : 'Слушать трек'}
          onClick={() => (playing ? stop() : spans.length ? playHit(0) : playFull(0))}
          className={cx(
            'flex h-8 w-8 shrink-0 items-center justify-center rounded-full border transition hover:scale-105',
            playing ? 'border-accent text-accent' : 'border-line text-fg',
          )}
        >
          <Icon name={playing ? 'pause' : 'play'} size={14} filled className={playing ? '' : 'translate-x-px'} />
        </button>

        <div className="relative min-w-0 flex-1">
          <button
            type="button"
            aria-label="Перемотать по волне"
            title="Нажмите на волну или на красный участок, чтобы послушать"
            className="flex h-10 w-full cursor-pointer items-center gap-px"
            onClick={(e) => {
              if (!length) return playFull(0);
              const rect = e.currentTarget.getBoundingClientRect();
              const at = e.detail ? Math.min(0.999, Math.max(0, (e.clientX - rect.left) / rect.width)) * length : 0;
              playFull(at);
            }}
          >
            {n ? (
              Array.from({ length: n }, (_, i) => {
                const start = (i / n) * length;
                const end = ((i + 1) / n) * length;
                const red = length > 0 && spans.some((s) => start < s.to && end > s.from);
                const srcStart = Math.floor((i * bars.length) / n);
                const srcEnd = Math.max(srcStart + 1, Math.floor(((i + 1) * bars.length) / n));
                const height = Math.max(8, ...bars.slice(srcStart, srcEnd));
                const passed = playing != null && start <= playing.at;
                return (
                  <span
                    key={i}
                    className={cx(
                      'min-w-0 flex-1 rounded-sm transition-colors',
                      red ? (passed && playing?.hitIndex != null ? 'bg-danger brightness-125' : 'bg-danger') : passed ? 'bg-accent' : 'bg-fg/30',
                    )}
                    style={{ height: `${height}%` }}
                  />
                );
              })
            ) : (
              <span className="h-1.5 w-full animate-pulse rounded bg-fg/10" />
            )}
          </button>

          {length > 0 &&
            spans.map((s) => {
              const active = playing?.hitIndex === s.index;
              const kindLabel = s.hit.kind === 'bleep' ? 'бип' : 'тишина';
              const tip = `${clock(s.rawStart)} — «${s.hit.word}» (${kindLabel}) · нажмите, чтобы послушать`;
              return (
                <button
                  key={`${s.index}:${s.hit.at_ms}`}
                  type="button"
                  aria-label={active ? `Остановить отрывок ${clock(s.rawStart)}` : `Послушать цензуру на ${clock(s.rawStart)}`}
                  aria-pressed={active}
                  title={tip}
                  style={{
                    left: `${((s.from + s.to) / 2 / length) * 100}%`,
                    width: `${Math.max(((s.to - s.from) / length) * 100, 2)}%`,
                  }}
                  onClick={() => playHit(s.index)}
                  className={cx(
                    'absolute inset-y-0 min-w-4 -translate-x-1/2 cursor-pointer rounded border transition',
                    active ? 'border-danger bg-danger/25' : 'border-transparent hover:border-danger/80 hover:bg-danger/15',
                  )}
                />
              );
            })}
        </div>

        <span className="shrink-0 text-right text-xs tabular-nums text-dim">
          {playing ? `${clock(playing.at)} / ${clock(length)}` : length > 0 ? clock(length) : ''}
        </span>
      </div>

      {hits.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          {hits.map((h, i) => {
            const active = playing?.hitIndex === i;
            const kindLabel = h.kind === 'bleep' ? 'бип' : 'тишина';
            return (
              <button
                key={`${i}:${h.at_ms}`}
                type="button"
                aria-pressed={active}
                onClick={() => playHit(i)}
                className={cx(
                  'inline-flex cursor-pointer items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium transition active:scale-95',
                  active
                    ? 'bg-danger text-on-accent'
                    : 'bg-danger/15 text-danger hover:bg-danger/25',
                )}
              >
                <Icon name={active ? 'pause' : 'play'} size={11} filled />
                <span className="tabular-nums">{clock(h.at_ms / 1000)}</span>
                <span>«{h.word}»</span>
                <span className={active ? 'opacity-80' : 'opacity-70'}>· {kindLabel}</span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
