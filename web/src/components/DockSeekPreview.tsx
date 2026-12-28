import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ChangeEvent, type PointerEvent } from 'react';
import { fmtDuration } from '../lib/format';
import { activeLine, breakAt, lineEndMs, type LyricsLine } from '../lib/lyrics';
import { groupWords } from './LyricsKaraoke';
import { Icon } from './Icon';
import { cx } from './ui';

export const SEEK_PREVIEW_STYLES = ['tape', 'drum', 'instant'] as const;

export type SeekPreviewStyle = (typeof SEEK_PREVIEW_STYLES)[number];

const SEEK_PREVIEW_STYLE_KEY = 'hm-seek-preview-style';
const REDUCED_MOTION_QUERY = '(prefers-reduced-motion: reduce)';
const seekPreviewEvents = new EventTarget();

export const MAX_FLIGHT_PX = 210;
export const TAPE_TAU_S = 0.028;

export interface TapeAnchor {
  text: string;
  t0: number;
  t1: number;
  lineIdx: number;
}

export function readSeekPreviewStyle(): SeekPreviewStyle {
  try {
    const raw = localStorage.getItem(SEEK_PREVIEW_STYLE_KEY);
    return SEEK_PREVIEW_STYLES.find((s) => s === raw) ?? 'tape';
  } catch {
    return 'tape';
  }
}

export function setSeekPreviewStyle(next: SeekPreviewStyle): void {
  try {
    localStorage.setItem(SEEK_PREVIEW_STYLE_KEY, next);
  } catch {
    /* Storage is optional. */
  }
  seekPreviewEvents.dispatchEvent(new Event('change'));
}

export function useSeekPreviewStyle(): SeekPreviewStyle {
  return useSyncExternalStore(
    (cb) => {
      seekPreviewEvents.addEventListener('change', cb);
      return () => seekPreviewEvents.removeEventListener('change', cb);
    },
    readSeekPreviewStyle,
    () => 'tape',
  );
}

function readReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia(REDUCED_MOTION_QUERY).matches;
}

function subscribeReducedMotion(cb: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return () => {};
  const mql = window.matchMedia(REDUCED_MOTION_QUERY);
  mql.addEventListener?.('change', cb);
  return () => mql.removeEventListener?.('change', cb);
}

function useReducedMotion(): boolean {
  return useSyncExternalStore(subscribeReducedMotion, readReducedMotion, () => false);
}

/** Builds a continuous chronological sequence of word anchors across both word-timed and line-timed lyrics. */
export function buildTapeAnchors(lines: readonly LyricsLine[]): TapeAnchor[] {
  if (!lines.length) return [];
  const anchors: TapeAnchor[] = [];
  const introBreak = breakAt(lines, -1, 0);
  if (introBreak) {
    anchors.push({ text: '♪', t0: 0, t1: Math.max(1, lines[0].t), lineIdx: -1 });
  }

  for (let li = 0; li < lines.length; li++) {
    const line = lines[li];
    const next = lines[li + 1];
    const sungEnd = lineEndMs(line);
    const hasBreak = Boolean(next && breakAt(lines, li, sungEnd));
    let lineTail = sungEnd;

    if (line.words?.length) {
      const groups = groupWords(line.words, line.text, line.end);
      for (const g of groups) {
        const text = g.items.map((x) => x.text).join('');
        if (!text) continue;
        const t0 = g.items[0].w.t;
        const t1 = Math.max(t0 + 1, g.items[g.items.length - 1].end);
        anchors.push({ text, t0, t1, lineIdx: li });
        lineTail = t1;
      }
    } else {
      const trimmed = line.text.trim();
      if (trimmed) {
        const words = trimmed.split(/\s+/);
        const endTarget = hasBreak
          ? Math.min(next.t, sungEnd)
          : (next && next.t > line.t ? next.t : line.t + 4000);
        const span = Math.max(1, endTarget - line.t);
        for (let wi = 0; wi < words.length; wi++) {
          const t0 = line.t + (wi / words.length) * span;
          const t1 = line.t + ((wi + 1) / words.length) * span;
          anchors.push({ text: words[wi], t0, t1, lineIdx: li });
        }
        lineTail = line.t + span;
      }
    }

    if (hasBreak && next && next.t > lineTail) {
      anchors.push({ text: '♪', t0: lineTail, t1: next.t, lineIdx: -1 });
    }
  }
  return anchors;
}

/** Monotonically maps a playback timestamp (`ms`) to the target horizontal center position along the tape strip. */
export function interpolateTapeTargetX(
  anchors: readonly TapeAnchor[],
  centerPxs: readonly number[],
  ms: number,
): number {
  const len = Math.min(anchors.length, centerPxs.length);
  if (len === 0) return 0;
  if (ms <= anchors[0].t0) return centerPxs[0];
  if (ms >= anchors[len - 1].t1) return centerPxs[len - 1];

  for (let i = 0; i < len; i++) {
    const w = anchors[i];
    const cx0 = centerPxs[i];
    const nextCx = i + 1 < len ? centerPxs[i + 1] : cx0;
    const nextT0 = i + 1 < len ? anchors[i + 1].t0 : w.t1;
    const wordEnd = i + 1 < len ? Math.min(w.t1, Math.max(w.t0, nextT0)) : w.t1;

    if (ms <= wordEnd) {
      const dur = Math.max(50, w.t1 - w.t0);
      const frac = Math.min(1, Math.max(0, (ms - w.t0) / dur));
      return cx0 + (nextCx - cx0) * (frac * 0.55);
    }
    if (i + 1 < len && ms < nextT0) {
      const endFrac = Math.min(1, Math.max(0, (wordEnd - w.t0) / Math.max(50, w.t1 - w.t0)));
      const endVal = cx0 + (nextCx - cx0) * (endFrac * 0.55);
      const gapFrac = (ms - wordEnd) / Math.max(1, nextT0 - wordEnd);
      return endVal + (nextCx - endVal) * gapFrac;
    }
  }
  return centerPxs[len - 1];
}

/** Clamps huge scrub jumps to a bounded magnetic window (`<= maxFlight`) so the ribbon settles without blur lag. */
export function clampTapeFlight(current: number, desired: number, maxFlight = MAX_FLIGHT_PX): number {
  const delta = desired - current;
  if (Math.abs(delta) > maxFlight) {
    return desired - Math.sign(delta) * maxFlight;
  }
  return current;
}

/** The words of a line, the one aimed at bright, using `groupWords` so syllable/word spacing is always preserved. */
export function AimedLine({ line, ms, dim, bright }: { line: LyricsLine; ms: number; dim: string; bright?: string }) {
  const groups = groupWords(line.words ?? [], line.text, line.end);
  if (!groups.length) return <span className={bright}>{line.text || '♪'}</span>;
  let on = 0;
  for (let i = 0; i < groups.length; i++) if (groups[i].items[0].w.t <= ms) on = i;
  return (
    <>
      {groups.map((g, gi) => (
        <Fragment key={gi}>
          {g.spaceBefore ? ' ' : ''}
          <span className={gi === on ? bright : dim}>
            {g.items.map((x) => x.text).join('')}
          </span>
          {g.spaceAfter ? ' ' : ''}
        </Fragment>
      ))}
    </>
  );
}

interface TapeLineGroup {
  key: string;
  lineIdx: number;
  items: { anchorIdx: number; text: string }[];
}

function groupAnchorsByLine(anchors: readonly TapeAnchor[]): TapeLineGroup[] {
  const groups: TapeLineGroup[] = [];
  for (let i = 0; i < anchors.length; i++) {
    const a = anchors[i];
    const last = groups[groups.length - 1];
    if (last && last.lineIdx === a.lineIdx && a.lineIdx >= 0) {
      last.items.push({ anchorIdx: i, text: a.text });
    } else {
      groups.push({ key: `${a.lineIdx}:${i}`, lineIdx: a.lineIdx, items: [{ anchorIdx: i, text: a.text }] });
    }
  }
  return groups;
}

function findActiveTapeIndices(
  lines: readonly LyricsLine[],
  anchors: readonly TapeAnchor[],
  ms: number,
): { wordIdx: number; lineIdx: number } {
  const at = activeLine(lines, ms);
  const pause = breakAt(lines, at, ms);
  if (at < 0 || pause) {
    for (let i = 0; i < anchors.length; i++) {
      if (anchors[i].lineIdx === -1 && ms >= anchors[i].t0 && ms <= anchors[i].t1) {
        return { wordIdx: i, lineIdx: -1 };
      }
    }
    return { wordIdx: -1, lineIdx: -2 };
  }

  for (let i = 0; i < anchors.length; i++) {
    const a = anchors[i];
    if (a.lineIdx === at && ms >= a.t0 && ms < a.t1) {
      return { wordIdx: i, lineIdx: at };
    }
  }
  for (let i = anchors.length - 1; i >= 0; i--) {
    if (anchors[i].lineIdx === at && ms >= anchors[i].t0) {
      return { wordIdx: i, lineIdx: at };
    }
  }
  const firstInLine = anchors.findIndex((a) => a.lineIdx === at);
  return { wordIdx: firstInLine, lineIdx: at };
}

const WORD_BASE_CLS = 'mx-[2.5px] transition-colors duration-75';
const WORD_ACTIVE_CLS = `${WORD_BASE_CLS} text-fg font-bold`;
const WORD_LINE_CLS = `${WORD_BASE_CLS} text-fg/60 font-medium`;
const WORD_DIM_CLS = `${WORD_BASE_CLS} text-fg/25 font-normal`;
const ACTIVE_GLOW = '0 0 12px color-mix(in srgb, var(--color-fg) 35%, transparent)';

function applyTapeHighlights(
  anchors: readonly TapeAnchor[],
  wordEls: readonly (HTMLSpanElement | null)[],
  wordIdx: number,
  lineIdx: number,
): void {
  for (let i = 0; i < anchors.length; i++) {
    const el = wordEls[i];
    if (!el) continue;
    if (i === wordIdx) {
      el.className = WORD_ACTIVE_CLS;
      el.style.textShadow = ACTIVE_GLOW;
    } else if (anchors[i].lineIdx === lineIdx) {
      el.className = WORD_LINE_CLS;
      el.style.textShadow = '';
    } else {
      el.className = WORD_DIM_CLS;
      el.style.textShadow = '';
    }
  }
}

function useTapeSpringController(
  anchors: readonly TapeAnchor[],
  lines: readonly LyricsLine[],
  ms: number,
) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const stripRef = useRef<HTMLDivElement>(null);
  const wordElsRef = useRef<(HTMLSpanElement | null)[]>([]);
  const centersRef = useRef<number[]>([]);
  const measuredForRef = useRef<readonly TapeAnchor[] | null>(null);
  const snappedRef = useRef(false);
  const currentXRef = useRef(0);
  const targetXRef = useRef(0);
  const rafRef = useRef(0);
  const lastTsRef = useRef(0);
  const prevHighlightRef = useRef<{ wordIdx: number; lineIdx: number }>({ wordIdx: -2, lineIdx: -2 });

  useLayoutEffect(() => {
    snappedRef.current = false;
    prevHighlightRef.current = { wordIdx: -2, lineIdx: -2 };
    measuredForRef.current = null;
  }, [anchors]);

  useLayoutEffect(() => {
    if (!anchors.length) return;
    if (measuredForRef.current !== anchors) {
      centersRef.current = anchors.map((_, idx) => {
        const el = wordElsRef.current[idx];
        return el ? el.offsetLeft + el.offsetWidth / 2 : 0;
      });
      measuredForRef.current = anchors;
    }
    targetXRef.current = interpolateTapeTargetX(anchors, centersRef.current, ms);

    const { wordIdx, lineIdx } = findActiveTapeIndices(lines, anchors, ms);
    if (wordIdx !== prevHighlightRef.current.wordIdx || lineIdx !== prevHighlightRef.current.lineIdx) {
      prevHighlightRef.current = { wordIdx, lineIdx };
      applyTapeHighlights(anchors, wordElsRef.current, wordIdx, lineIdx);
    }

    const strip = stripRef.current;
    if (!strip) return;
    const halfW = (viewportRef.current?.clientWidth || 480) / 2;

    if (!snappedRef.current) {
      snappedRef.current = true;
      currentXRef.current = halfW - targetXRef.current;
      strip.style.transform = `translate3d(${currentXRef.current.toFixed(1)}px, 0, 0)`;
      return;
    }

    if (rafRef.current || typeof requestAnimationFrame !== 'function') return;
    lastTsRef.current = 0;
    const step = (ts: number) => {
      if (!lastTsRef.current) lastTsRef.current = ts;
      const dt = Math.min(0.05, Math.max(0.001, (ts - lastTsRef.current) / 1000));
      lastTsRef.current = ts;

      const curHalfW = (viewportRef.current?.clientWidth || 480) / 2;
      const desired = curHalfW - targetXRef.current;
      currentXRef.current = clampTapeFlight(currentXRef.current, desired, MAX_FLIGHT_PX);
      const alpha = 1 - Math.exp(-dt / TAPE_TAU_S);
      currentXRef.current += (desired - currentXRef.current) * alpha;

      const el = stripRef.current;
      if (!el) {
        rafRef.current = 0;
        lastTsRef.current = 0;
        return;
      }
      if (Math.abs(desired - currentXRef.current) < 0.35) {
        currentXRef.current = desired;
        el.style.transform = `translate3d(${currentXRef.current.toFixed(1)}px, 0, 0)`;
        rafRef.current = 0;
        lastTsRef.current = 0;
        return;
      }
      el.style.transform = `translate3d(${currentXRef.current.toFixed(1)}px, 0, 0)`;
      rafRef.current = requestAnimationFrame(step);
    };
    rafRef.current = requestAnimationFrame(step);
  });

  useEffect(() => {
    const vp = viewportRef.current;
    if (!vp || typeof ResizeObserver !== 'function') return;
    const observer = new ResizeObserver(() => {
      if (!anchors.length) return;
      centersRef.current = anchors.map((_, idx) => {
        const el = wordElsRef.current[idx];
        return el ? el.offsetLeft + el.offsetWidth / 2 : 0;
      });
      targetXRef.current = interpolateTapeTargetX(anchors, centersRef.current, ms);
      if (!rafRef.current && stripRef.current) {
        const halfW = (vp.clientWidth || 480) / 2;
        currentXRef.current = halfW - targetXRef.current;
        stripRef.current.style.transform = `translate3d(${currentXRef.current.toFixed(1)}px, 0, 0)`;
      }
    });
    observer.observe(vp);
    return () => observer.disconnect();
  }, [anchors, ms]);

  useEffect(
    () => () => {
      if (rafRef.current && typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(rafRef.current);
      }
      rafRef.current = 0;
    },
    [],
  );

  return { viewportRef, stripRef, wordElsRef };
}

function DockSeekTapeView({ aim, lines, ms }: { aim: number; lines: readonly LyricsLine[]; ms: number }) {
  const anchors = useMemo(() => buildTapeAnchors(lines), [lines]);
  const lineGroups = useMemo(() => groupAnchorsByLine(anchors), [anchors]);
  const { viewportRef, stripRef, wordElsRef } = useTapeSpringController(anchors, lines, ms);

  if (!anchors.length) {
    return <DockSeekInstantView aim={aim} lines={lines} ms={ms} />;
  }

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 flex h-8 items-center overflow-hidden px-1 text-[13px]"
    >
      <div className="z-10 flex shrink-0 items-center gap-1.5 rounded-full bg-black/85 py-0.5 pl-2 pr-2.5 font-mono text-xs tabular-nums text-muted shadow-[8px_0_14px_rgba(0,0,0,0.85)]">
        <span>{fmtDuration(aim) || '0:00'}</span>
        <span aria-hidden="true" className="text-dim">·</span>
      </div>
      <div ref={viewportRef} className="relative h-8 flex-1 overflow-hidden" style={TAPE_MASK_STYLE}>
        <div
          aria-hidden="true"
          className="absolute left-1/2 top-0.5 h-1 w-1 -translate-x-1/2 rounded-full bg-fg/45"
        />
        <div
          ref={stripRef}
          className="absolute left-0 top-0 flex h-8 items-center whitespace-nowrap will-change-transform"
          style={{ transform: 'translate3d(0,0,0)' }}
        >
          {lineGroups.map((group, gi) => (
            <span key={group.key} className="inline-flex items-center px-3 text-[13.5px] tracking-tight">
              {group.items.map((item) => (
                <span
                  key={item.anchorIdx}
                  ref={(el) => {
                    wordElsRef.current[item.anchorIdx] = el;
                  }}
                  className={WORD_DIM_CLS}
                >
                  {item.text}
                </span>
              ))}
              {gi < lineGroups.length - 1 && (
                <span aria-hidden="true" className="mx-2 text-xs text-fg/20">·</span>
              )}
            </span>
          ))}
        </div>
      </div>
    </div>
  );
}

function renderSlotLine(lines: readonly LyricsLine[], at: number, paused: boolean, ms: number) {
  const line = at >= 0 ? lines[at] : null;
  const firstText = lines[0]?.text.trim();
  if (at < 0) return <span className="min-w-0 truncate text-muted">{firstText || '♪'}</span>;
  if (paused || !line) return <span className="text-muted">♪</span>;
  if (line.words?.length) {
    return (
      <span className="min-w-0 truncate font-medium text-fg">
        <AimedLine line={line} ms={ms} dim="text-fg/45" bright="text-fg font-bold" />
      </span>
    );
  }
  return <span className="min-w-0 truncate font-medium text-fg">{line.text || '♪'}</span>;
}

function DockSeekDrumView({ aim, lines, ms }: { aim: number; lines: readonly LyricsLine[]; ms: number }) {
  const at = activeLine(lines, ms);
  const paused = Boolean(breakAt(lines, at, ms));
  const [slot, setSlot] = useState<{
    curAt: number;
    curPaused: boolean;
    prevAt: number | null;
    prevPaused: boolean;
    dir: 1 | -1;
    seq: number;
  }>({ curAt: at, curPaused: paused, prevAt: null, prevPaused: false, dir: 1, seq: 0 });
  const outgoingRef = useRef<HTMLDivElement>(null);
  const currentRef = useRef<HTMLDivElement>(null);

  if (slot.curAt !== at || slot.curPaused !== paused) {
    setSlot({
      curAt: at,
      curPaused: paused,
      prevAt: slot.curAt,
      prevPaused: slot.curPaused,
      dir: at >= slot.curAt ? 1 : -1,
      seq: slot.seq + 1,
    });
  }

  useLayoutEffect(() => {
    const outgoingEl = outgoingRef.current;
    const currentEl = currentRef.current;
    if (!outgoingEl || !currentEl) return;

    outgoingEl.getAnimations?.().forEach((a) => a.cancel());
    currentEl.getAnimations?.().forEach((a) => a.cancel());

    if (slot.seq === 0 || slot.prevAt === null) {
      outgoingEl.style.opacity = '0';
      currentEl.style.opacity = '1';
      currentEl.style.transform = 'translate3d(0,0,0)';
      return;
    }

    if (typeof outgoingEl.animate !== 'function' || typeof currentEl.animate !== 'function') {
      outgoingEl.style.opacity = '0';
      currentEl.style.opacity = '1';
      return;
    }

    const dur = 80;
    const easing = 'cubic-bezier(0.22, 1, 0.36, 1)';
    const distY = 17;
    outgoingEl.animate(
      [
        { transform: 'translate3d(0,0,0)', opacity: 0.85 },
        { transform: `translate3d(0, ${-slot.dir * distY}px, 0)`, opacity: 0 },
      ],
      { duration: dur, easing, fill: 'forwards' },
    );
    currentEl.animate(
      [
        { transform: `translate3d(0, ${slot.dir * distY}px, 0)`, opacity: 0.1 },
        { transform: 'translate3d(0,0,0)', opacity: 1 },
      ],
      { duration: dur, easing, fill: 'forwards' },
    );
  }, [slot.seq, slot.dir, slot.prevAt]);

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 flex h-8 items-center justify-center gap-2 px-3 text-[13px]"
    >
      <span className="shrink-0 font-mono text-xs tabular-nums text-muted">{fmtDuration(aim) || '0:00'}</span>
      <span aria-hidden="true" className="text-dim">·</span>
      <div
        className="relative flex h-8 min-w-0 max-w-[460px] flex-1 items-center justify-center overflow-hidden"
        style={DRUM_MASK_STYLE}
      >
        <div
          ref={outgoingRef}
          className="pointer-events-none absolute inset-0 flex items-center justify-center truncate whitespace-nowrap text-[13.5px] opacity-0 will-change-transform"
        >
          {slot.prevAt !== null ? renderSlotLine(lines, slot.prevAt, slot.prevPaused, ms) : null}
        </div>
        <div
          ref={currentRef}
          className="absolute inset-0 flex items-center justify-center truncate whitespace-nowrap text-[13.5px] will-change-transform"
        >
          {renderSlotLine(lines, at, paused, ms)}
        </div>
      </div>
    </div>
  );
}

function DockSeekInstantView({ aim, lines, ms }: { aim: number; lines: readonly LyricsLine[]; ms: number }) {
  const at = activeLine(lines, ms);
  const pause = breakAt(lines, at, ms);
  const line = at >= 0 ? lines[at] : null;
  const firstText = lines[0]?.text.trim();

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 flex items-center justify-center gap-2 px-2 text-[13px]"
    >
      <span className="shrink-0 font-mono text-xs tabular-nums text-muted">{fmtDuration(aim) || '0:00'}</span>
      <span aria-hidden="true" className="text-dim">·</span>
      {at < 0 ? (
        <span className="min-w-0 truncate text-muted">{firstText || '♪'}</span>
      ) : pause || !line ? (
        <span className="text-muted">♪</span>
      ) : line.words?.length ? (
        <span className="min-w-0 truncate font-medium text-fg">
          <AimedLine line={line} ms={ms} dim="text-fg/45" bright="text-fg" />
        </span>
      ) : (
        <span className="min-w-0 truncate font-medium text-fg">{line.text || '♪'}</span>
      )}
    </div>
  );
}

/** In-place Top Slot overlay showing aimed seek timestamp and lyric preview in the user's chosen animation style. */
export function DockSeekLyric({
  aim,
  lines,
  offsetMs = 0,
  styleOverride,
}: {
  aim: number;
  lines: readonly LyricsLine[];
  offsetMs?: number;
  styleOverride?: SeekPreviewStyle;
}) {
  const storedStyle = useSeekPreviewStyle();
  const reducedMotion = useReducedMotion();
  const style: SeekPreviewStyle = reducedMotion ? 'instant' : (styleOverride ?? storedStyle);
  const ms = aim * 1000 - offsetMs;

  if (style === 'tape') return <DockSeekTapeView aim={aim} lines={lines} ms={ms} />;
  if (style === 'drum') return <DockSeekDrumView aim={aim} lines={lines} ms={ms} />;
  return <DockSeekInstantView aim={aim} lines={lines} ms={ms} />;
}

const DEMO_DURATION = 98;
const DEMO_PLAY_POS = 23;
const DEMO_INITIAL_AIM = 47;

function buildTimedDemoLines(raw: ReadonlyArray<readonly [number, string]>): LyricsLine[] {
  return raw.map(([sec, text], idx) => {
    const t = sec * 1000;
    const end = (idx + 1 < raw.length ? raw[idx + 1][0] : DEMO_DURATION) * 1000;
    const parts = text.split(' ');
    const span = Math.max(400, end - t);
    const words = parts.map((w, wi) => ({
      t: Math.round(t + (wi / parts.length) * span),
      end: Math.round(t + ((wi + 1) / parts.length) * span),
      text: w,
      part: false,
    }));
    return { t, end, text, words, opposite: false, bg: null };
  });
}

const DEMO_LINES: readonly LyricsLine[] = buildTimedDemoLines([
  [2, 'Снова холодный неон заливает пустой переулок'],
  [9, 'Ветер считает шаги по мокрому серому льду'],
  [16, 'Ты говорила: забудь, но пластинка играет по кругу'],
  [23, 'Только я гулял в ней, будто бы в Нью-Йорке'],
  [30, 'И так далеко созвездие Скорпион'],
  [37, 'Ищет оправдания во мне, но зря'],
  [44, 'Ярко вспыхнул свет на последнем этаже'],
  [51, 'Тёплый винил хранит голоса в тишине'],
  [58, 'Город засыпает в наушниках на повторе'],
  [66, 'Поезд уносит огни за ночной горизонт'],
  [74, 'Остаётся только чистый бит и шёпот ленты'],
  [82, 'Далеко, далеко за пределами сна'],
  [90, 'Музыка остаётся с нами до утра'],
]);

const SEEK_PREVIEW_OPTIONS: ReadonlyArray<{ value: SeekPreviewStyle; label: string; subtitle: string }> = [
  { value: 'tape', label: 'Длинная лента', subtitle: 'Плавная лента слов с магнитной остановкой' },
  { value: 'drum', label: 'Барабан ↑↓', subtitle: 'Строки перещёлкиваются вверх и вниз' },
  { value: 'instant', label: 'Мгновенно', subtitle: 'Чёткая подмена строки без движения' },
];

const TAPE_MASK_STYLE = {
  maskImage: 'linear-gradient(90deg, transparent 0%, #000 13%, #000 87%, transparent 100%)',
  WebkitMaskImage: 'linear-gradient(90deg, transparent 0%, #000 13%, #000 87%, transparent 100%)',
} as const;

const DRUM_MASK_STYLE = {
  maskImage: 'linear-gradient(180deg, transparent 0%, #000 18%, #000 82%, transparent 100%)',
  WebkitMaskImage: 'linear-gradient(180deg, transparent 0%, #000 18%, #000 82%, transparent 100%)',
} as const;

function PreviewCheckBadge({ active }: { active: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={cx(
        'grid size-5 shrink-0 place-items-center rounded-full border transition-colors',
        active ? 'border-accent bg-accent text-on-accent' : 'border-fg/25 bg-transparent text-transparent',
      )}
    >
      <Icon name="check" size={12} stroke={3} />
    </span>
  );
}

function SeekPreviewMiniCard({ styleId }: { styleId: SeekPreviewStyle }) {
  if (styleId === 'tape') {
    return (
      <div className="flex h-20 w-full flex-col justify-center rounded-xl bg-[#070708] px-2.5">
        <div className="relative flex h-8 items-center gap-1.5 overflow-hidden">
          <span className="shrink-0 rounded-full bg-black/85 px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-muted">0:47 ·</span>
          <div className="relative flex flex-1 items-center justify-center gap-1 overflow-hidden whitespace-nowrap text-[11px]" style={TAPE_MASK_STYLE}>
            <span aria-hidden="true" className="absolute left-1/2 top-0 h-1 w-1 -translate-x-1/2 rounded-full bg-fg/45" />
            <span className="text-fg/25">будто</span>
            <span className="font-medium text-fg/55">вспыхнул</span>
            <span className="font-bold text-fg">свет</span>
            <span className="font-medium text-fg/55">на</span>
            <span className="text-fg/25">этаже</span>
          </div>
        </div>
      </div>
    );
  }
  if (styleId === 'drum') {
    return (
      <div className="flex h-20 w-full items-center justify-between gap-2 rounded-xl bg-[#070708] px-3">
        <span className="shrink-0 font-mono text-[10px] tabular-nums text-muted">0:47 ·</span>
        <div className="flex min-w-0 flex-1 flex-col items-center justify-center leading-tight" style={DRUM_MASK_STYLE}>
          <span className="truncate text-[10px] text-fg/30">Ищет оправдания…</span>
          <span className="truncate text-[11.5px] font-bold text-fg">Ярко вспыхнул свет</span>
          <span className="truncate text-[10px] text-fg/30">Тёплый винил хранит…</span>
        </div>
        <span className="shrink-0 text-[10px] font-semibold text-muted">↑↓</span>
      </div>
    );
  }
  return (
    <div className="flex h-20 w-full items-center justify-center gap-1.5 rounded-xl bg-[#070708] px-3">
      <span className="shrink-0 font-mono text-[10px] tabular-nums text-muted">0:47 ·</span>
      <span className="truncate text-[11.5px] font-medium">
        <span className="text-fg/45">Ярко </span>
        <span className="font-semibold text-fg">вспыхнул</span>
        <span className="text-fg/45"> свет</span>
      </span>
    </div>
  );
}

function SeekPreviewDemoDock({ selectedStyle }: { selectedStyle: SeekPreviewStyle }) {
  const [demoAim, setDemoAim] = useState(DEMO_INITIAL_AIM);
  const [hovering, setHovering] = useState(false);
  const [sweeping, setSweeping] = useState(false);
  const draggingRef = useRef(false);
  const trackRef = useRef<HTMLDivElement>(null);
  const reducedMotion = useReducedMotion();

  useEffect(() => {
    if (!sweeping || reducedMotion || typeof requestAnimationFrame !== 'function') return;
    let raf = 0;
    const startAt = performance.now();
    const durationMs = 4600;
    const fromSec = 10;
    const toSec = 84;
    const tick = (now: number) => {
      const t = Math.min(1, (now - startAt) / durationMs);
      const eased = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
      setDemoAim(fromSec + (toSec - fromSec) * eased);
      if (t >= 1) {
        setSweeping(false);
        return;
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [sweeping, reducedMotion]);

  const aimFromPointer = (clientX: number) => {
    const rect = trackRef.current?.getBoundingClientRect();
    if (!rect) return;
    const frac = Math.min(1, Math.max(0, (clientX - rect.left) / Math.max(1, rect.width)));
    setDemoAim(frac * DEMO_DURATION);
  };

  const handlePointerDown = (e: PointerEvent<HTMLInputElement>) => {
    setSweeping(false);
    draggingRef.current = true;
    aimFromPointer(e.clientX);
  };

  const handlePointerMove = (e: PointerEvent<HTMLInputElement>) => {
    if (e.pointerType !== 'mouse' && !draggingRef.current) return;
    setSweeping(false);
    setHovering(true);
    aimFromPointer(e.clientX);
  };

  const handlePointerUp = () => {
    draggingRef.current = false;
  };

  const handleRangeChange = (e: ChangeEvent<HTMLInputElement>) => {
    setSweeping(false);
    setDemoAim(Number(e.target.value));
  };

  const playPct = (DEMO_PLAY_POS / DEMO_DURATION) * 100;
  const aimPct = Math.min(100, Math.max(0, (demoAim / DEMO_DURATION) * 100));

  return (
    <div className="space-y-2 rounded-xl border border-line/50 bg-[#070708] px-3.5 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted">
        <span>Поводите мышкой по полосе ниже, чтобы почувствовать анимацию</span>
        <button
          type="button"
          onClick={() => setSweeping((prev) => !prev)}
          disabled={reducedMotion}
          className="inline-flex min-h-7 items-center gap-1 rounded-lg border border-line/70 bg-surface px-2.5 py-1 text-xs font-medium text-fg transition-colors hover:border-fg/30 disabled:opacity-50"
        >
          <span>{sweeping ? '■ Стоп' : '▶ Пробег'}</span>
        </button>
      </div>

      <div className="relative flex h-8 w-full items-center justify-center overflow-hidden">
        <DockSeekLyric aim={demoAim} lines={DEMO_LINES} styleOverride={selectedStyle} />
      </div>

      <div className="flex items-center gap-2.5">
        <span className="w-8 text-right font-mono text-[11px] tabular-nums text-muted">
          {fmtDuration(hovering || sweeping ? demoAim : DEMO_PLAY_POS) || '0:00'}
        </span>
        <div
          ref={trackRef}
          className="relative flex h-5 flex-1 items-center rounded-full has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-accent has-[:focus-visible]:ring-offset-2 has-[:focus-visible]:ring-offset-[#070708]"
        >
          <div className="h-1 w-full overflow-hidden rounded-full bg-white/18">
            <div className="h-full rounded-full bg-white" style={{ width: `${playPct}%` }} />
          </div>
          <div
            aria-hidden="true"
            className={cx(
              'pointer-events-none absolute left-0 h-1 rounded-full bg-white/35 transition-opacity duration-75',
              hovering || sweeping ? 'opacity-100' : 'opacity-65',
            )}
            style={{ width: `${aimPct}%` }}
          />
          <div
            aria-hidden="true"
            className="pointer-events-none absolute size-3 -translate-x-1/2 rounded-full bg-white shadow"
            style={{ left: `${playPct}%` }}
          />
          <div
            aria-hidden="true"
            className="pointer-events-none absolute size-2.5 -translate-x-1/2 rounded-full bg-accent shadow"
            style={{ left: `${aimPct}%` }}
          />
          <input
            type="range"
            aria-label="Демонстрационная полоса перемотки"
            min={0}
            max={DEMO_DURATION}
            step={0.1}
            value={demoAim}
            onChange={handleRangeChange}
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerUp={handlePointerUp}
            onPointerCancel={handlePointerUp}
            onPointerLeave={() => {
              draggingRef.current = false;
              setHovering(false);
            }}
            className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
          />
        </div>
        <span className="w-8 font-mono text-[11px] tabular-nums text-muted">{fmtDuration(DEMO_DURATION)}</span>
      </div>
    </div>
  );
}

/** Appearance section letting listeners pick and test how seek-hover lyric previews animate in the desktop dock. */
export function SeekPreviewStyleSection() {
  const value = useSeekPreviewStyle();
  return (
    <section className="space-y-2.5">
      <div>
        <h2 className="font-semibold">Подсказка текста при перемотке</h2>
        <p className="text-xs text-muted">
          Как двигается текст на месте кнопок плеера при ведении мыши по полосе проигрывания на ПК
        </p>
      </div>
      <div
        role="radiogroup"
        aria-label="Подсказка текста при перемотке"
        className="grid grid-cols-1 gap-2.5 sm:grid-cols-3"
      >
        {SEEK_PREVIEW_OPTIONS.map((opt) => {
          const active = value === opt.value;
          return (
            <button
              key={opt.value}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => setSeekPreviewStyle(opt.value)}
              className={cx(
                'flex min-h-11 flex-col gap-2 rounded-2xl border bg-surface p-2 text-left transition-colors',
                active ? 'border-accent ring-1 ring-accent/40' : 'border-line/70 hover:border-fg/30',
              )}
            >
              <SeekPreviewMiniCard styleId={opt.value} />
              <span className="flex w-full items-start justify-between gap-2 px-1 pb-0.5">
                <span className="min-w-0">
                  <span className="block truncate text-xs font-semibold text-fg">{opt.label}</span>
                  <span className="mt-0.5 block text-[11px] leading-snug text-muted">{opt.subtitle}</span>
                </span>
                <PreviewCheckBadge active={active} />
              </span>
            </button>
          );
        })}
      </div>
      <SeekPreviewDemoDock selectedStyle={value} />
    </section>
  );
}
