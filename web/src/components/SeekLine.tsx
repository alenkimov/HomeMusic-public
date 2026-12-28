import { Fragment, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { fmtDuration } from '../lib/format';
import { livePlaybackMs } from '../lib/karaokeClock';
import { activeLine, breakAt, isAfterLastLine, type LyricsLine } from '../lib/lyrics';
import { useTrackLyrics } from '../lib/trackLyrics';
import { groupWords } from './LyricsKaraoke';
import { cx } from './ui';

const DOCK_LYRIC_KEY = 'hm-dock-lyric';
const dockLyricEvents = new EventTarget();

function readDockLyricEnabled(): boolean {
  try {
    return localStorage.getItem(DOCK_LYRIC_KEY) === '1';
  } catch {
    return false;
  }
}

export function setDockLyricEnabled(on: boolean) {
  try {
    localStorage.setItem(DOCK_LYRIC_KEY, on ? '1' : '0');
  } catch {
    /* Storage is optional. */
  }
  dockLyricEvents.dispatchEvent(new Event('change'));
}

export function useDockLyricEnabled(): boolean {
  return useSyncExternalStore(
    (cb) => {
      dockLyricEvents.addEventListener('change', cb);
      return () => dockLyricEvents.removeEventListener('change', cb);
    },
    readDockLyricEnabled,
    () => false,
  );
}

/** The line of the text that is sung at the place the listener aims the seek bar at (`lib/seek.ts`): the word, where
 * the text is timed by the word; how long till the singing, where there is none. Nothing for a track whose text is
 * not timed. It stands still — what changes is what it says. Being there, it also has the text asked for as the
 * track starts (`lib/trackLyrics.ts`): nothing is waited for while seeking. `over`: it lies over the foot of the
 * cover — white on a black that fades upward into the picture — not on a plate of its own. */
export function SeekLine({ aim, refId, songId, time, over, className }: { aim: number | null; refId?: string | null; songId?: string | null; /** the time aimed at is said too */ time?: boolean; over?: boolean; className?: string }) {
  const text = useTrackLyrics(refId, songId);
  const lines = text?.lines;
  if (aim === null || !lines?.length) return null;
  const ms = aim * 1000 - (text?.offset_ms ?? 0);
  const at = activeLine(lines, ms);
  const pause = breakAt(lines, at, ms);
  const line = at >= 0 ? lines[at] : null;
  const wait = pause ? pause.left : at < 0 ? lines[0].t - ms : 0;
  return (
    <div aria-hidden="true" className={cx('pointer-events-none text-center', over ? 'bg-gradient-to-t from-black/90 via-black/60 to-transparent px-4 pb-3 pt-12 text-white' : 'rounded-xl border border-line bg-raised px-4 py-2 shadow-2xl', className)}>
      {time && <div className={cx('text-[11px] tabular-nums', over ? 'text-white/60' : 'text-muted')}>{fmtDuration(aim) || '0:00'}</div>}
      <div className="truncate text-[15px] font-semibold">
        {pause || !line ? (
          <span className={cx('font-normal', over ? 'text-white/60' : 'text-muted')}>♪ {pause ? 'проигрыш' : 'вступление'}{wait >= 1000 ? `, до текста ${Math.ceil(wait / 1000)} с` : ''}</span>
        ) : line.words?.length ? (
          <AimedLine line={line} ms={ms} dim={over ? 'text-white/50' : 'text-fg/40'} />
        ) : (
          line.text || '♪'
        )}
      </div>
    </div>
  );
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

const WORD_HOLD_MS = 450;
export const DOCK_WORD_HOLD_MS = 900;

export type DockKaraokeSlot = {
  text: string;
  word: boolean;
  muted: boolean;
  key: string;
};

const MUSIC_BREAK_SLOT: DockKaraokeSlot = {
  text: '♪',
  word: false,
  muted: true,
  key: 'music-break',
};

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

/** Resolves the dock Top Slot karaoke content with 900ms breath-hold and calm `♪` break fallback. */
export function resolveDockKaraokeSlot(lines: readonly LyricsLine[], ms: number): DockKaraokeSlot | null {
  if (!lines.length) return null;
  const at = activeLine(lines, ms);
  if (at < 0 || breakAt(lines, at, ms)) return MUSIC_BREAK_SLOT;
  const line = lines[at];
  if (line.words?.length) {
    const groups = groupWords(line.words, line.text, line.end);
    let hit = -1;
    for (let i = 0; i < groups.length; i++) {
      if (groups[i].items[0].w.t <= ms) hit = i;
      else break;
    }
    if (hit < 0) return MUSIC_BREAK_SLOT;
    const group = groups[hit];
    const end = group.items[group.items.length - 1].end;
    if (ms > end + DOCK_WORD_HOLD_MS) return MUSIC_BREAK_SLOT;
    const text = group.items.map((x) => x.text).join('');
    return text ? { text, word: true, muted: false, key: `${at}:${hit}:${text}` } : MUSIC_BREAK_SLOT;
  }
  if ((line.end && ms > line.end + DOCK_WORD_HOLD_MS) || (!line.end && isAfterLastLine(lines, at, ms))) {
    return MUSIC_BREAK_SLOT;
  }
  const text = line.text.trim();
  return text ? { text, word: false, muted: false, key: `${at}:${text}` } : MUSIC_BREAK_SLOT;
}

/** In-place Top Slot overlay showing aimed seek timestamp and lyric line without floating above the dock. */
export function DockSeekLyric({ aim, lines, offsetMs = 0 }: { aim: number; lines: readonly LyricsLine[]; offsetMs?: number }) {
  const ms = aim * 1000 - offsetMs;
  const at = activeLine(lines, ms);
  const pause = breakAt(lines, at, ms);
  const line = at >= 0 ? lines[at] : null;
  const firstText = lines[0]?.text.trim();

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 flex items-center justify-center gap-2 px-2 text-[13px]"
    >
      <span className="shrink-0 font-mono text-xs text-muted tabular-nums">{fmtDuration(aim) || '0:00'}</span>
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

/** In-place Top Slot overlay rendering the live karaoke word/line with calm `♪` during breaks. */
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
  const [live, setLive] = useState<{ key: string; slot: DockKaraokeSlot | null } | null>(null);

  useEffect(() => {
    clock.current = { pos: position, at: performance.now() };
  }, [position]);

  useEffect(() => {
    if (!playing || !lines.length) return;
    let raf = 0;
    const tick = (now: number) => {
      const ms = livePlaybackMs(clock.current, now) - offsetMs;
      const slot = resolveDockKaraokeSlot(lines, ms);
      setLive((prev) =>
        prev?.key === trackKey &&
        prev.slot?.key === slot?.key &&
        prev.slot?.text === slot?.text &&
        prev.slot?.muted === slot?.muted
          ? prev
          : { key: trackKey, slot },
      );
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [lines, offsetMs, playing, trackKey]);

  const slot =
    playing && live?.key === trackKey
      ? live.slot
      : resolveDockKaraokeSlot(lines, position * 1000 - offsetMs);

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 flex items-center justify-center px-3 transition-opacity duration-150"
    >
      {slot && (
        <span
          key={slot.key}
          className={
            slot.muted
              ? 'text-xs text-muted/65'
              : 'anim-dock-word max-w-full truncate text-[13.5px] font-medium tracking-tight text-fg'
          }
        >
          {slot.text}
        </span>
      )}
    </div>
  );
}

/** Compact live karaoke word (or synced line fallback) shown directly above the desktop seek bar. */
export function DockLyric({
  refId,
  songId,
  position,
  playing,
  hidden,
}: {
  refId?: string | null;
  songId?: string | null;
  position: number;
  playing: boolean;
  hidden?: boolean;
}) {
  const enabled = useDockLyricEnabled();
  const text = useTrackLyrics(enabled ? refId : null, enabled ? songId : null);
  const lines = text?.lines;
  const offset = text?.offset_ms ?? 0;
  const clock = useRef({ pos: position, at: 0 });
  const trackKey = `${refId ?? ''}|${songId ?? ''}`;
  const [live, setLive] = useState<{ key: string; item: { text: string; word: boolean } | null } | null>(null);

  useEffect(() => {
    clock.current = { pos: position, at: performance.now() };
  }, [position]);

  useEffect(() => {
    if (!enabled || !playing || !lines?.length) return;
    let raf = 0;
    const tick = (now: number) => {
      const { pos, at } = clock.current;
      const ms = pos * 1000 + (at ? Math.max(0, now - at) : 0) - offset;
      const item = currentDockLyric(lines, ms);
      setLive((prev) =>
        prev?.key === trackKey && prev.item?.text === item?.text && prev.item?.word === item?.word
          ? prev
          : { key: trackKey, item },
      );
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [enabled, lines, offset, playing, trackKey]);

  if (!enabled || !lines?.length) return null;
  const shown = playing && live?.key === trackKey ? live.item : currentDockLyric(lines, position * 1000 - offset);
  return (
    <div
      aria-hidden="true"
      className={cx(
        'pointer-events-none h-3.5 max-w-[min(22rem,calc(100%-5rem))] truncate text-center text-[11px] leading-[14px] transition-opacity duration-150',
        shown?.word ? 'font-medium text-fg/80' : 'text-muted/85',
        hidden || !shown ? 'opacity-0' : 'opacity-100',
      )}
    >
      {shown?.text ?? '\u00A0'}
    </div>
  );
}
