import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { updateAppearanceUi, useAppearanceField } from '../lib/appearance';
import { livePlaybackMs } from '../lib/karaokeClock';
import { activeLine, breakAt, isAfterLastLine, lineEndMs, type LyricsLine } from '../lib/lyrics';
import { AimedLine, DockSeekLyric } from './DockSeekPreview';
import { InterludeDots, KaraokeWords, groupWords } from './LyricsKaraoke';
import { cx } from './ui';

export { AimedLine, DockSeekLyric };

export function setDockLyricEnabled(on: boolean) {
  updateAppearanceUi({ dock_lyric: on });
}

export function useDockLyricEnabled(): boolean {
  return useAppearanceField('dock_lyric');
}

const WORD_HOLD_MS = 450;
export const DOCK_WORD_HOLD_MS = 900;

export type DockKaraokeLineState =
  | { kind: 'line'; index: number; line: LyricsLine }
  | { kind: 'interlude'; left: number; total: number };

/** Extracts the currently sung karaoke word (joining multi-syllable parts) or compact synced line at `ms`. */
export function currentDockLyric(lines: readonly LyricsLine[], ms: number): { text: string; word: boolean } | null {
  const at = activeLine(lines, ms);
  if (at < 0 || breakAt(lines, at, ms)) return null;
  const line = lines[at];
  if (line.words?.length) {
    const groups = groupWords(line.words, line.text, line.end);
    let hit = -1;
    for (let i = 0; i < groups.length; i++) {
      if (groups[i].items[0].w.t <= ms) hit = i;
      else break;
    }
    if (hit < 0) return null;
    const group = groups[hit];
    const end = group.items[group.items.length - 1].end;
    if (ms > end + WORD_HOLD_MS) return null;
    const text = group.items.map((x) => x.text).join('');
    return text ? { text, word: true } : null;
  }
  if (line.end && ms > line.end + WORD_HOLD_MS) return null;
  const text = line.text.trim();
  return text ? { text, word: false } : null;
}

/** Resolves the dock Top Slot full-line karaoke state with 900ms breath-hold and interlude/outro fallback. */
export function resolveDockKaraokeLine(lines: readonly LyricsLine[], ms: number): DockKaraokeLineState | null {
  if (!lines.length) return null;
  const at = activeLine(lines, ms);
  if (at < 0) {
    const firstT = lines[0].t;
    return { kind: 'interlude', left: Math.max(0, firstT - ms), total: Math.max(0, firstT) };
  }
  const line = lines[at];
  const pause = breakAt(lines, at, ms);
  if (pause) {
    return { kind: 'interlude', left: pause.left, total: pause.total };
  }
  const next = lines[at + 1];
  const wordEnd = line.words?.length ? line.words[line.words.length - 1].end : null;
  const endMs = line.end ?? wordEnd ?? null;
  if (endMs !== null && ms > endMs + DOCK_WORD_HOLD_MS) {
    const left = next ? Math.max(0, next.t - ms) : 0;
    const total = next ? Math.max(0, next.t - endMs) : 0;
    return { kind: 'interlude', left, total };
  }
  if (endMs === null && isAfterLastLine(lines, at, ms)) {
    return { kind: 'interlude', left: 0, total: 0 };
  }
  if (!line.text.trim() && !line.words?.length) {
    const sung = lineEndMs(line);
    const left = next ? Math.max(0, next.t - ms) : 0;
    const total = next ? Math.max(0, next.t - sung) : 0;
    return { kind: 'interlude', left, total };
  }
  return { kind: 'line', index: at, line };
}

function activeWordGroupIndex(line: LyricsLine, ms: number): number {
  if (!line.words?.length) return -1;
  const groups = groupWords(line.words, line.text, line.end);
  let hit = 0;
  for (let i = 0; i < groups.length; i++) {
    if (groups[i].items[0].w.t <= ms) hit = i;
    else break;
  }
  return hit;
}

/** In-place Top Slot overlay rendering the full live karaoke line with 60fps word sweep and interlude dots. */
export function DockKaraokeOverlay({
  lines,
  offsetMs,
  position,
  playing,
  trackKey,
}: {
  lines: readonly LyricsLine[];
  offsetMs: number;
  position: number;
  playing: boolean;
  trackKey: string;
}) {
  const clock = useRef({ pos: position, at: 0 });
  const [ms, setMs] = useState(() => position * 1000);
  const [prevSync, setPrevSync] = useState({ position, trackKey });
  const outerRef = useRef<HTMLDivElement>(null);
  const innerRef = useRef<HTMLSpanElement>(null);
  const [pan, setPan] = useState<{ overflow: boolean; shiftX: number }>({ overflow: false, shiftX: 0 });

  if (prevSync.position !== position || prevSync.trackKey !== trackKey) {
    setPrevSync({ position, trackKey });
    setMs(position * 1000);
  }

  useEffect(() => {
    clock.current = { pos: position, at: performance.now() };
  }, [position, playing, trackKey]);

  useEffect(() => {
    if (!playing || !lines.length) return;
    let raf = 0;
    const tick = (now: number) => {
      setMs(livePlaybackMs(clock.current, now));
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [lines.length, playing]);

  const atMs = (playing ? ms : position * 1000) - offsetMs;
  const state = resolveDockKaraokeLine(lines, atMs);
  const lineKey = state?.kind === 'line' ? `${trackKey}:${state.index}` : '';
  const activeGroup = state?.kind === 'line' ? activeWordGroupIndex(state.line, atMs) : -1;

  useLayoutEffect(() => {
    const outer = outerRef.current;
    const inner = innerRef.current;
    if (!outer || !inner || state?.kind !== 'line' || activeGroup < 0) {
      setPan((prev) => (prev.overflow || prev.shiftX !== 0 ? { overflow: false, shiftX: 0 } : prev));
      return;
    }
    const outerW = outer.clientWidth;
    const innerW = inner.scrollWidth;
    if (innerW <= outerW + 1) {
      setPan((prev) => (prev.overflow || prev.shiftX !== 0 ? { overflow: false, shiftX: 0 } : prev));
      return;
    }
    const wordEl = inner.children.item(activeGroup);
    const shiftX = wordEl instanceof HTMLElement
      ? Math.max(outerW - innerW, Math.min(0, outerW / 2 - (wordEl.offsetLeft + wordEl.offsetWidth / 2)))
      : 0;
    setPan((prev) => (prev.overflow && Math.abs(prev.shiftX - shiftX) < 0.5 ? prev : { overflow: true, shiftX }));
  }, [lineKey, activeGroup, state?.kind]);

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 flex items-center justify-center px-3 transition-opacity duration-150"
    >
      {state?.kind === 'interlude' ? (
        state.left >= 1000 && state.total > 0 ? (
          <div className="scale-[0.85]">
            <InterludeDots left={state.left} total={state.total} />
          </div>
        ) : (
          <span className="text-xs text-muted/65">♪</span>
        )
      ) : state?.kind === 'line' ? (
        state.line.words?.length ? (
          <div
            ref={outerRef}
            className={cx(
              'flex w-full items-center overflow-x-clip py-2 -my-2',
              pan.overflow ? 'justify-start' : 'justify-center',
            )}
          >
            <span
              ref={innerRef}
              style={pan.overflow ? { transform: `translateX(${pan.shiftX.toFixed(1)}px)` } : undefined}
              className={cx(
                'inline-block whitespace-nowrap text-[13.5px] font-bold tracking-tight',
                pan.overflow && 'transition-transform duration-300 ease-out',
              )}
            >
              <KaraokeWords line={state.line} ms={atMs} />
            </span>
          </div>
        ) : (
          <span className="max-w-full truncate text-[13.5px] font-bold tracking-tight text-fg">
            {state.line.text}
          </span>
        )
      ) : null}
    </div>
  );
}
