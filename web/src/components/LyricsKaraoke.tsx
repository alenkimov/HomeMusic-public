import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { isDesktop } from '../lib/desktop';
import { livePlaybackMs } from '../lib/karaokeClock';
import type { LyricsBg, LyricsLine, LyricsWord } from '../lib/lyrics';
import { cx } from './ui';

const MIN_WORD_MS = 120;
const EMPHASIS_MS = 1000;
const GLOW_TAIL_MS = 450;
const REST_GLOW_ALPHA = 0.14;

export interface SyllableItem {
  w: LyricsWord;
  text: string;
  end: number;
  flatIdx?: number;
}

export interface SyllableGroup {
  items: SyllableItem[];
  spaceBefore: boolean;
  spaceAfter: boolean;
}

export interface LiveKaraokeClock {
  playing: boolean;
  visible: boolean;
  clock: { current: { pos: number; at: number } };
  offset: number;
  desktop: boolean;
}

/**
 * Evaluate normalized word/syllable sweep progress in [0, 1] at `ms`,
 * piecewise-linearly interpolating optional `[charPct, timePct]` curve knots.
 */
export function evaluateWordProgress(
  ms: number,
  startMs: number,
  endMs: number,
  curve?: ReadonlyArray<readonly [number, number]> | null,
): number {
  if (ms <= startMs) return 0;
  if (ms >= endMs) return 1;
  const dur = Math.max(1, endMs - startMs);
  const linear = (ms - startMs) / dur;
  if (!curve || curve.length === 0) return linear;

  const sorted: [number, number][] = [];
  for (const pt of curve) {
    if (!Array.isArray(pt) || pt.length < 2) continue;
    const c = Number(pt[0]);
    const t = Number(pt[1]);
    if (Number.isFinite(c) && Number.isFinite(t) && c > 0 && c < 100 && t > 0 && t < 100) {
      sorted.push([c, t]);
    }
  }
  sorted.sort((a, b) => a[1] - b[1] || a[0] - b[0]);
  const valid: [number, number][] = [];
  let prevC = 0;
  let prevT = 0;
  for (const [c, t] of sorted) {
    if (c >= prevC && t > prevT) {
      valid.push([c, t]);
      prevC = c;
      prevT = t;
    }
  }
  if (valid.length === 0) return linear;

  const timePct = linear * 100;
  const knots: [number, number][] = [[0, 0], ...valid, [100, 100]];
  for (let i = 0; i < knots.length - 1; i++) {
    const [c0, t0] = knots[i];
    const [c1, t1] = knots[i + 1];
    if (timePct <= t1 || i === knots.length - 2) {
      if (t1 <= t0) return Math.max(0, Math.min(1, c1 / 100));
      const charPct = c0 + ((c1 - c0) * (timePct - t0)) / (t1 - t0);
      return Math.max(0, Math.min(1, charPct / 100));
    }
  }
  return linear;
}

/** Inverse-length feather percentage (~0.95ch soft edge across short and long words). */
export function wordFeatherPct(cleanText: string): number {
  return Math.min(32, Math.max(7, Math.round(95 / Math.max(2, cleanText.length))));
}

/** Group syllables belonging to the same word (`part: true`) so a multi-syllable word never line-breaks mid-word,
 * while each syllable still sweeps smoothly on its own `[t, end]` window.
 *
 * Leading/trailing spaces inside `w.text` (common in legacy stored LRC/LyricsPlus/Lyricsfile words like `"Мы "`) are
 * always hoisted outside the `inline-block` syllable spans, because CSS collapses trailing whitespace at the edge of
 * an `inline-block` formatting context. */
export function groupWords(words: readonly LyricsWord[], lineText: string, lineEnd?: number | null): SyllableGroup[] {
  const hasPart = words.some((w) => w.part === true);
  const legacySpace = !hasPart && words.length > 1 && /\s/.test(lineText) && words.every((w) => !/\s/.test(w.text));

  const groups: SyllableGroup[] = [];
  let cur: SyllableItem[] = [];
  let curSpaceBefore = false;

  for (let i = 0; i < words.length; i++) {
    const w = words[i];
    const next = words[i + 1];
    const leadSpace = /^\s/.test(w.text);
    const trailSpace = /\s$/.test(w.text);
    const clean = w.text.trim();
    if (!clean) {
      // Standalone whitespace token: ensure a space after the previous group
      if (cur.length) {
        groups.push({ items: cur, spaceBefore: curSpaceBefore, spaceAfter: true });
        cur = [];
        curSpaceBefore = false;
      } else if (groups.length) {
        groups[groups.length - 1].spaceAfter = true;
      }
      continue;
    }

    const fallbackEnd = next && next.t > w.t ? next.t : lineEnd && lineEnd > w.t ? lineEnd : w.t + 380;
    const end = Math.max(w.t + MIN_WORD_MS, w.end && w.end > w.t ? w.end : fallbackEnd);
    if (!cur.length) curSpaceBefore = leadSpace && groups.length > 0 && !groups[groups.length - 1].spaceAfter;
    cur.push({ w, text: clean, end });

    const continues = Boolean(w.part) && !trailSpace && i < words.length - 1;
    if (!continues) {
      const spaceAfter = i < words.length - 1 && (trailSpace || hasPart || legacySpace);
      groups.push({ items: cur, spaceBefore: curSpaceBefore, spaceAfter });
      cur = [];
      curSpaceBefore = false;
    }
  }
  if (cur.length) groups.push({ items: cur, spaceBefore: curSpaceBefore, spaceAfter: false });
  return groups;
}

function indexSyllableGroups(groups: readonly SyllableGroup[]): SyllableGroup[] {
  let idx = 0;
  const out: SyllableGroup[] = [];
  for (const g of groups) {
    const items: SyllableItem[] = [];
    for (const item of g.items) {
      items.push({ ...item, flatIdx: idx++ });
    }
    out.push({ ...g, items });
  }
  return out;
}

interface SyllableVisual {
  className: string;
  backgroundImage?: string;
  transform?: string;
  textShadow?: string;
}

function computeSyllableVisual(
  w: LyricsWord,
  cleanText: string,
  end: number,
  ms: number,
  opts?: { subtle?: boolean; glow?: boolean; desktop?: boolean },
): SyllableVisual {
  const subtle = opts?.subtle ?? false;
  const glow = opts?.glow ?? true;
  const desktop = opts?.desktop ?? isDesktop();
  const dur = Math.max(MIN_WORD_MS, end - w.t);
  const p = evaluateWordProgress(ms, w.t, end, w.curve);
  const withGlow = !subtle && glow;
  const desktopMotion = withGlow && desktop;
  const held = withGlow && dur >= EMPHASIS_MS;
  const peakAlpha = held ? 0.44 : 0.28;
  const glowRadius = held ? 12 : 8;

  if (p <= 0) {
    return { className: subtle ? 'text-fg/30' : glow ? 'text-fg/35' : 'text-white/45' };
  }
  if (p >= 1) {
    const after = Math.max(0, ms - end);
    const tail = desktopMotion && after < GLOW_TAIL_MS ? Math.pow(1 - after / GLOW_TAIL_MS, 2) : 0;
    const glowAlpha = Math.max(REST_GLOW_ALPHA * (1 - tail), peakAlpha * tail);
    const textShadow = withGlow && glowAlpha > 0.005
      ? `0 0 ${tail > 0.01 ? glowRadius : 10}px rgba(255, 255, 255, ${glowAlpha.toFixed(3)})`
      : undefined;
    return {
      className: cx('inline-block', subtle ? 'text-fg/75' : glow ? 'text-fg' : 'text-white'),
      textShadow,
    };
  }

  const feather = wordFeatherPct(cleanText);
  const lead = p * (100 + feather);
  const pct = Math.max(0, Math.min(100, lead - feather)).toFixed(1);
  const edge = Math.max(0, Math.min(100, lead)).toFixed(1);
  const lift = desktopMotion ? (held ? -2 * Math.sin(p * Math.PI) : -1.2 * Math.sin(p * Math.PI)) : 0;
  const scale = desktopMotion && held ? 1 + 0.03 * Math.sin(p * Math.PI) : 1;
  const dimStop = subtle
    ? 'color-mix(in srgb, var(--color-fg) 30%, transparent)'
    : glow
      ? 'color-mix(in srgb, var(--color-fg) 35%, transparent)'
      : 'rgba(255, 255, 255, 0.45)';
  const litStop = subtle ? 'color-mix(in srgb, var(--color-fg) 80%, transparent)' : glow ? 'var(--color-fg)' : '#ffffff';

  // Keep per-syllable transform/glow-tail desktop-only so Android WebView does not promote one active word
  // above the scrolling lyrics list or churn Skia shadow layers during word-by-word karaoke.
  return {
    className: 'inline-block bg-clip-text text-transparent',
    backgroundImage: `linear-gradient(90deg, ${litStop} ${pct}%, ${dimStop} ${edge}%)`,
    transform: desktopMotion ? `translateY(${lift.toFixed(2)}px) scale(${scale.toFixed(3)})` : undefined,
  };
}

/** Imperatively update a syllable `<span>` in a 60fps RAF loop without React state re-renders. */
export function applySyllableDom(
  el: HTMLSpanElement,
  item: SyllableItem,
  ms: number,
  opts?: { subtle?: boolean; glow?: boolean; desktop?: boolean },
): void {
  const v = computeSyllableVisual(item.w, item.text, item.end, ms, opts);
  if (el.className !== v.className) el.className = v.className;
  el.style.backgroundImage = v.backgroundImage ?? '';
  el.style.transform = v.transform ?? '';
  el.style.textShadow = v.textShadow ?? '';
  el.style.opacity = '';
}

function SyllableSpan<K extends string | number>({
  w,
  text,
  end,
  ms,
  subtle,
  glow = true,
  spanKey,
  onMount,
}: {
  w: LyricsWord;
  text: string;
  end: number;
  ms: number;
  subtle?: boolean;
  glow?: boolean;
  spanKey?: K;
  onMount?: (key: K, el: HTMLSpanElement | null) => void;
}) {
  const bindRef = useCallback(
    (el: HTMLSpanElement | null) => {
      if (spanKey !== undefined && onMount) onMount(spanKey, el);
    },
    [onMount, spanKey],
  );
  const v = computeSyllableVisual(w, text, end, ms, { subtle, glow });
  const style =
    v.backgroundImage || v.transform || v.textShadow
      ? {
          ...(v.backgroundImage ? { backgroundImage: v.backgroundImage } : {}),
          ...(v.transform ? { transform: v.transform } : {}),
          ...(v.textShadow ? { textShadow: v.textShadow } : {}),
        }
      : undefined;
  return (
    <span ref={onMount && spanKey !== undefined ? bindRef : undefined} className={v.className} style={style}>
      {text}
    </span>
  );
}

/** Word/syllable karaoke line with smooth gradient sweep, gentle lift/glow on held notes, and syllable joining. */
export function KaraokeWords({
  line,
  ms,
  glow = true,
  onSpanMount,
}: {
  line: LyricsLine;
  ms: number;
  glow?: boolean;
  onSpanMount?: (idx: number, el: HTMLSpanElement | null) => void;
}) {
  const groups = useMemo(
    () => indexSyllableGroups(groupWords(line.words ?? [], line.text, line.end)),
    [line],
  );
  return (
    <>
      {groups.map((g, gi) => (
        <Fragment key={gi}>
          {g.spaceBefore ? ' ' : ''}
          <span className={g.items.length > 1 ? 'inline-block whitespace-nowrap' : undefined}>
            {g.items.map(({ w, text, end, flatIdx }, si) => (
              <SyllableSpan
                key={si}
                w={w}
                text={text}
                end={end}
                ms={ms}
                glow={glow}
                spanKey={flatIdx}
                onMount={onSpanMount}
              />
            ))}
          </span>
          {g.spaceAfter ? ' ' : ''}
        </Fragment>
      ))}
    </>
  );
}

/** Background/harmony vocals attached to a line: smaller, softer, with independent live karaoke sweep. */
export function BackgroundVocals({
  items,
  ms,
  active,
  opposite,
  live,
}: {
  items: readonly LyricsBg[];
  ms: number;
  active: boolean;
  opposite?: boolean;
  live?: LiveKaraokeClock;
}) {
  const groupedItems = useMemo(
    () => items.map((bg) => (bg.words?.length ? indexSyllableGroups(groupWords(bg.words, bg.text, bg.end)) : null)),
    [items],
  );
  const bgFlatItems = useMemo(
    () => groupedItems.map((groups) => (groups ? groups.flatMap((g) => g.items) : null)),
    [groupedItems],
  );
  const liveFlags = items.map((bg) => {
    const bgEnd = bg.end ?? bg.t + Math.max(1500, bg.text.length * 90);
    return active || (ms >= bg.t - 150 && ms <= bgEnd + GLOW_TAIL_MS);
  });
  const liveSig = liveFlags.map((f) => (f ? '1' : '0')).join('');

  const livePlaying = live?.playing ?? false;
  const liveVisible = live?.visible ?? false;
  const liveClock = live?.clock;
  const liveOffset = live?.offset ?? 0;
  const liveDesktop = live?.desktop ?? false;

  const spanRefs = useRef<Map<string, HTMLSpanElement | null>>(new Map());
  const [frozen, setFrozen] = useState<{ items: readonly LyricsBg[]; liveSig: string; ms: number }>({
    items,
    liveSig,
    ms,
  });
  if (
    frozen.items !== items ||
    frozen.liveSig !== liveSig ||
    ((!livePlaying || !liveVisible) && frozen.ms !== ms)
  ) {
    setFrozen({ items, liveSig, ms });
  }

  useLayoutEffect(() => {
    for (let idx = 0; idx < bgFlatItems.length; idx++) {
      const flat = bgFlatItems[idx];
      if (!flat) continue;
      for (let fi = 0; fi < flat.length; fi++) {
        const el = spanRefs.current.get(`${idx}:${fi}`);
        if (el) applySyllableDom(el, flat[fi], frozen.ms, { subtle: true, glow: true, desktop: liveDesktop });
      }
    }
  }, [bgFlatItems, frozen.ms, liveDesktop]);

  useEffect(() => {
    if (!livePlaying || !liveVisible || !liveClock) return;
    let raf = 0;
    const tick = (now: number) => {
      const curMs = livePlaybackMs(liveClock.current, now) - liveOffset;
      for (let idx = 0; idx < bgFlatItems.length; idx++) {
        const flat = bgFlatItems[idx];
        if (!flat) continue;
        for (let fi = 0; fi < flat.length; fi++) {
          const el = spanRefs.current.get(`${idx}:${fi}`);
          if (el) applySyllableDom(el, flat[fi], curMs, { subtle: true, glow: true, desktop: liveDesktop });
        }
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [bgFlatItems, liveClock, liveDesktop, liveOffset, livePlaying, liveVisible]);

  const onBgSpanMount = useCallback((key: string, el: HTMLSpanElement | null) => {
    if (el) spanRefs.current.set(key, el);
    else spanRefs.current.delete(key);
  }, []);

  return (
    <span className={cx('hm-lyric-bg mt-1 block space-y-0.5 text-[0.65em] font-semibold leading-snug', opposite && 'text-right')}>
      {items.map((bg, idx) => {
        const bgLive = liveFlags[idx];
        const groups = groupedItems[idx];
        if (bgLive && groups) {
          return (
            <span key={idx} className="block text-fg/55">
              {groups.map((g, gi) => (
                <Fragment key={gi}>
                  {g.spaceBefore ? ' ' : ''}
                  <span className={g.items.length > 1 ? 'inline-block whitespace-nowrap' : undefined}>
                    {g.items.map(({ w, text, end, flatIdx }, si) => (
                      <SyllableSpan
                        key={si}
                        w={w}
                        text={text}
                        end={end}
                        ms={frozen.ms}
                        subtle
                        spanKey={flatIdx !== undefined ? `${idx}:${flatIdx}` : undefined}
                        onMount={onBgSpanMount}
                      />
                    ))}
                  </span>
                  {g.spaceAfter ? ' ' : ''}
                </Fragment>
              ))}
            </span>
          );
        }
        return (
          <span key={idx} className={cx('block transition-colors duration-300', bgLive ? 'text-fg/70' : 'text-fg/35')}>
            {bg.text}
          </span>
        );
      })}
    </span>
  );
}

/** Instrumental interlude indicator: 3 Apple Music / Spicy Lyrics-style breathing dots that fill across the break. */
export function InterludeDots({ left, total, opposite }: { left: number; total: number; opposite?: boolean }) {
  const progress = total > 0 ? Math.max(0, Math.min(1, 1 - left / total)) : 0;
  return (
    <div className={cx('flex items-center gap-3 px-3 py-2.5 text-fg/75', opposite && 'justify-end')} aria-label="Проигрыш">
      <span className="flex items-center gap-2" aria-hidden="true">
        {[0, 1, 2].map((i) => {
          const seg = Math.max(0, Math.min(1, progress * 3 - i));
          const scale = 0.8 + 0.35 * seg;
          const opacity = 0.28 + 0.72 * seg;
          return (
            <span
              key={i}
              className="h-2.5 w-2.5 rounded-full bg-fg transition-[transform,opacity] duration-200"
              style={{
                transform: `scale(${scale.toFixed(2)})`,
                opacity: Number(opacity.toFixed(2)),
                boxShadow: seg > 0.5 ? '0 0 10px rgba(255,255,255,0.45)' : undefined,
              }}
            />
          );
        })}
      </span>
      <span className="text-xs font-medium tabular-nums text-fg/55">{Math.max(1, Math.ceil(left / 1000))} с</span>
    </div>
  );
}
