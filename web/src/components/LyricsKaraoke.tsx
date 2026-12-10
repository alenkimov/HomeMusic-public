import { Fragment } from 'react';
import type { LyricsBg, LyricsLine, LyricsWord } from '../lib/lyrics';
import { cx } from './ui';

const MIN_WORD_MS = 120;
const EMPHASIS_MS = 1000;

interface SyllableGroup {
  items: { w: LyricsWord; end: number }[];
  spaceAfter: boolean;
}

/** Group syllables belonging to the same word (`part: true`) so a multi-syllable word never line-breaks mid-word,
 * while each syllable still sweeps smoothly on its own `[t, end]` window. */
function groupWords(words: readonly LyricsWord[], lineText: string, lineEnd?: number | null): SyllableGroup[] {
  const hasPart = words.some((w) => w.part === true);
  const legacySpace = !hasPart && words.length > 1 && /\s/.test(lineText) && words.every((w) => !/\s/.test(w.text));

  const groups: SyllableGroup[] = [];
  let cur: { w: LyricsWord; end: number }[] = [];

  for (let i = 0; i < words.length; i++) {
    const w = words[i];
    const next = words[i + 1];
    const fallbackEnd = next && next.t > w.t ? next.t : lineEnd && lineEnd > w.t ? lineEnd : w.t + 380;
    const end = Math.max(w.t + MIN_WORD_MS, w.end && w.end > w.t ? w.end : fallbackEnd);
    cur.push({ w, end });

    const continues = Boolean(w.part) && i < words.length - 1;
    if (!continues) {
      const endsWithSpace = /\s$/.test(w.text);
      const nextStartsWithSpace = next ? /^\s/.test(next.text) : false;
      const spaceAfter = i < words.length - 1 && (hasPart ? !endsWithSpace && !nextStartsWithSpace : legacySpace);
      groups.push({ items: cur, spaceAfter });
      cur = [];
    }
  }
  if (cur.length) groups.push({ items: cur, spaceAfter: false });
  return groups;
}

function SyllableSpan({ w, end, ms, subtle }: { w: LyricsWord; end: number; ms: number; subtle?: boolean }) {
  const dur = Math.max(MIN_WORD_MS, end - w.t);
  const raw = (ms - w.t) / dur;
  const p = raw <= 0 ? 0 : raw >= 1 ? 1 : raw;

  if (p <= 0) {
    return <span className={subtle ? 'text-fg/30' : 'text-fg/35'}>{w.text}</span>;
  }
  if (p >= 1) {
    return (
      <span
        className={cx('inline-block transition-[transform,filter] duration-200', subtle ? 'text-fg/75' : 'text-fg')}
        style={!subtle ? { textShadow: '0 0 10px rgba(255, 255, 255, 0.16)' } : undefined}
      >
        {w.text}
      </span>
    );
  }

  const pct = (p * 100).toFixed(1);
  const edge = Math.min(100, p * 100 + 16).toFixed(1);
  const held = !subtle && dur >= EMPHASIS_MS;
  const lift = held ? -2 * Math.sin(p * Math.PI) : -1.2 * Math.sin(p * Math.PI);
  const scale = held ? 1 + 0.03 * Math.sin(p * Math.PI) : 1;
  const glow = held ? 'drop-shadow(0 0 14px rgba(255,255,255,0.62))' : subtle ? undefined : 'drop-shadow(0 0 8px rgba(255,255,255,0.34))';
  const dimStop = subtle ? 'color-mix(in srgb, var(--color-fg) 30%, transparent)' : 'color-mix(in srgb, var(--color-fg) 35%, transparent)';
  const litStop = subtle ? 'color-mix(in srgb, var(--color-fg) 80%, transparent)' : 'var(--color-fg)';

  return (
    <span
      className="inline-block bg-clip-text text-transparent will-change-transform"
      style={{
        backgroundImage: `linear-gradient(90deg, ${litStop} ${pct}%, ${dimStop} ${edge}%)`,
        transform: `translateY(${lift.toFixed(2)}px) scale(${scale.toFixed(3)})`,
        filter: glow,
      }}
    >
      {w.text}
    </span>
  );
}

/** Word/syllable karaoke line with smooth gradient sweep, gentle lift/glow on held notes, and syllable joining. */
export function KaraokeWords({ line, ms }: { line: LyricsLine; ms: number }) {
  const words = line.words ?? [];
  const groups = groupWords(words, line.text, line.end);
  return (
    <>
      {groups.map((g, gi) => (
        <Fragment key={gi}>
          <span className={g.items.length > 1 ? 'inline-block whitespace-nowrap' : undefined}>
            {g.items.map(({ w, end }, si) => (
              <SyllableSpan key={si} w={w} end={end} ms={ms} />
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
    <span className={cx('mt-1 block space-y-0.5 text-[0.65em] font-semibold leading-snug', opposite && 'text-right')}>
      {items.map((bg, idx) => {
        const bgEnd = bg.end ?? bg.t + Math.max(1500, bg.text.length * 90);
        const bgLive = active || (ms >= bg.t - 150 && ms <= bgEnd + 250);
        if (bgLive && bg.words?.length) {
          const groups = groupWords(bg.words, bg.text, bg.end);
          return (
            <span key={idx} className="block text-fg/55">
              {groups.map((g, gi) => (
                <Fragment key={gi}>
                  <span className={g.items.length > 1 ? 'inline-block whitespace-nowrap' : undefined}>
                    {g.items.map(({ w, end }, si) => (
                      <SyllableSpan key={si} w={w} end={end} ms={ms} subtle />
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
