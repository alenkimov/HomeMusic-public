import { Fragment, useMemo } from 'react';
import { isDesktop } from '../lib/desktop';
import type { LyricsBg, LyricsLine, LyricsWord } from '../lib/lyrics';
import { cx } from './ui';

const MIN_WORD_MS = 120;
const EMPHASIS_MS = 1000;
const GLOW_TAIL_MS = 450;
const SWEEP_FEATHER = 18;
const REST_GLOW_ALPHA = 0.14;

export interface SyllableGroup {
  items: { w: LyricsWord; text: string; end: number }[];
  spaceBefore: boolean;
  spaceAfter: boolean;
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
  let cur: { w: LyricsWord; text: string; end: number }[] = [];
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

function SyllableSpan({ w, text, end, ms, subtle, glow = true }: { w: LyricsWord; text: string; end: number; ms: number; subtle?: boolean; glow?: boolean }) {
  const dur = Math.max(MIN_WORD_MS, end - w.t);
  const raw = (ms - w.t) / dur;
  const p = raw <= 0 ? 0 : raw >= 1 ? 1 : raw;
  const withGlow = !subtle && glow;
  const desktopMotion = withGlow && isDesktop();
  const held = withGlow && dur >= EMPHASIS_MS;
  const peakAlpha = held ? 0.44 : 0.28;
  const glowRadius = held ? 12 : 8;

  if (p <= 0) {
    return <span className={subtle ? 'text-fg/30' : glow ? 'text-fg/35' : 'text-white/45'}>{text}</span>;
  }
  if (p >= 1) {
    const after = Math.max(0, ms - end);
    const tail = desktopMotion && after < GLOW_TAIL_MS ? Math.pow(1 - after / GLOW_TAIL_MS, 2) : 0;
    const glowAlpha = Math.max(REST_GLOW_ALPHA * (1 - tail), peakAlpha * tail);
    const wordShadow = withGlow && glowAlpha > 0.005
      ? `0 0 ${tail > 0.01 ? glowRadius : 10}px rgba(255, 255, 255, ${glowAlpha.toFixed(3)})`
      : undefined;
    return (
      <span
        className={cx('inline-block', subtle ? 'text-fg/75' : glow ? 'text-fg' : 'text-white')}
        style={wordShadow ? { textShadow: wordShadow } : undefined}
      >
        {text}
      </span>
    );
  }

  const lead = p * (100 + SWEEP_FEATHER);
  const pct = Math.max(0, Math.min(100, lead - SWEEP_FEATHER)).toFixed(1);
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
  return (
    <span
      className="inline-block bg-clip-text text-transparent"
      style={{
        backgroundImage: `linear-gradient(90deg, ${litStop} ${pct}%, ${dimStop} ${edge}%)`,
        transform: desktopMotion ? `translateY(${lift.toFixed(2)}px) scale(${scale.toFixed(3)})` : undefined,
      }}
    >
      {text}
    </span>
  );
}

/** Word/syllable karaoke line with smooth gradient sweep, gentle lift/glow on held notes, and syllable joining. */
export function KaraokeWords({ line, ms, glow = true }: { line: LyricsLine; ms: number; glow?: boolean }) {
  const groups = useMemo(() => groupWords(line.words ?? [], line.text, line.end), [line]);
  return (
    <>
      {groups.map((g, gi) => (
        <Fragment key={gi}>
          {g.spaceBefore ? ' ' : ''}
          <span className={g.items.length > 1 ? 'inline-block whitespace-nowrap' : undefined}>
            {g.items.map(({ w, text, end }, si) => (
              <SyllableSpan key={si} w={w} text={text} end={end} ms={ms} glow={glow} />
            ))}
          </span>
          {g.spaceAfter ? ' ' : ''}
        </Fragment>
      ))}
    </>
  );
}

/** Background/harmony vocals attached to a line: smaller, softer, with independent live karaoke sweep. */
export function BackgroundVocals({ items, ms, active, opposite }: { items: readonly LyricsBg[]; ms: number; active: boolean; opposite?: boolean }) {
  return (
    <span className={cx('hm-lyric-bg mt-1 block space-y-0.5 text-[0.65em] font-semibold leading-snug', opposite && 'text-right')}>
      {items.map((bg, idx) => {
        const bgEnd = bg.end ?? bg.t + Math.max(1500, bg.text.length * 90);
        const bgLive = active || (ms >= bg.t - 150 && ms <= bgEnd + 250);
        if (bgLive && bg.words?.length) {
          const groups = groupWords(bg.words, bg.text, bg.end);
          return (
            <span key={idx} className="block text-fg/55">
              {groups.map((g, gi) => (
                <Fragment key={gi}>
                  {g.spaceBefore ? ' ' : ''}
                  <span className={g.items.length > 1 ? 'inline-block whitespace-nowrap' : undefined}>
                    {g.items.map(({ w, text, end }, si) => (
                      <SyllableSpan key={si} w={w} text={text} end={end} ms={ms} subtle />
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
