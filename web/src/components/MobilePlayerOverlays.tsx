import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Icon } from './Icon';
import { Lyrics } from './Lyrics';
import { InterludeDots, KaraokeWords } from './LyricsKaraoke';
import { PlayerLight } from './PlayerLight';
import { AimedLine } from './SeekLine';
import { Cover, IconButton, cx, playButtonClass } from './ui';
import { useBackDismiss } from '../lib/backDismiss';
import { fmtDuration } from '../lib/format';
import { useKaraokeClock } from '../lib/karaokeClock';
import { next, prev, toggle, useListen } from '../lib/listen';
import type { ListenTrack } from '../lib/listenTrack';
import { activeLine, breakAt, isAfterLastLine, meaningfulTranslation, type LyricsLine } from '../lib/lyrics';
import { useSeek, useSeekAim } from '../lib/seek';
import { useTrackLyrics, useTrackTranslation } from '../lib/trackLyrics';
import { trackMenuProps } from '../lib/trackMenu';
import { useDocumentVisible } from '../lib/visibility';

const SWIPE_EDGE_PX = 24;

export function MobileTimeline({ compact = false }: { compact?: boolean }) {
  const position = useListen((s) => s.position);
  const duration = useListen((s) => s.duration);
  const phase = useListen((s) => s.phase);
  const { shownPos, range } = useSeek(position, duration);
  return (
    <div className={cx('relative', compact ? 'px-4 pt-1' : 'px-6 pt-4')}>
      <input {...range} className="hm-range w-full" disabled={!duration || phase === 'resolving' || phase === 'error'} />
      <div className="flex justify-between pt-1 text-xs tabular-nums text-muted">
        <span>{fmtDuration(shownPos) || '0:00'}</span>
        <span>{fmtDuration(duration) || '–:––'}</span>
      </div>
    </div>
  );
}

function useStageSwipe(lyricsOpen: boolean, onChangeLyrics: (on: boolean) => void) {
  const stageRef = useRef<HTMLDivElement>(null);
  const [dx, setDx] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [peekLyrics, setPeekLyrics] = useState(lyricsOpen);
  const unmountTimer = useRef<number | undefined>(undefined);
  const swiped = useRef(false);
  const drag = useRef<{
    x: number; y: number; lock: 'x' | 'y' | null; dx: number;
    lastX: number; lastTime: number; velocity: number; width: number;
  } | null>(null);

  useEffect(() => {
    window.clearTimeout(unmountTimer.current);
    if (lyricsOpen) {
      queueMicrotask(() => setPeekLyrics(true));
      return;
    }
    unmountTimer.current = window.setTimeout(() => setPeekLyrics(false), 320);
    return () => window.clearTimeout(unmountTimer.current);
  }, [lyricsOpen]);

  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!e.isPrimary || (e.pointerType === 'mouse' && e.button !== 0)) return;
    if (e.clientX < SWIPE_EDGE_PX || e.clientX > window.innerWidth - SWIPE_EDGE_PX) return;
    const width = stageRef.current?.offsetWidth || window.innerWidth || 360;
    drag.current = { x: e.clientX, y: e.clientY, lock: null, dx: 0, lastX: e.clientX, lastTime: performance.now(), velocity: 0, width };
  };

  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    const mx = e.clientX - d.x;
    const my = e.clientY - d.y;
    if (!d.lock) {
      if (Math.abs(mx) < 10 && Math.abs(my) < 10) return;
      d.lock = Math.abs(mx) > Math.abs(my) * 1.2 ? 'x' : 'y';
      if (d.lock === 'x') {
        setDragging(true);
        if (!lyricsOpen && mx < 0) setPeekLyrics(true);
        try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* pointer already ended */ }
      }
    }
    if (d.lock !== 'x') return;
    const now = performance.now();
    const dt = now - d.lastTime;
    if (dt > 0) {
      d.velocity = d.velocity * 0.4 + ((e.clientX - d.lastX) / dt) * 0.6;
      d.lastX = e.clientX;
      d.lastTime = now;
    }
    if (!lyricsOpen) {
      if (mx < 0) {
        if (!peekLyrics) setPeekLyrics(true);
        d.dx = Math.max(-d.width, mx);
      } else {
        d.dx = Math.min(44, mx * 0.2);
      }
    } else {
      d.dx = mx > 0 ? Math.min(d.width, mx) : Math.max(-44, mx * 0.2);
    }
    setDx(d.dx);
  };

  const finish = (commit: boolean) => {
    const d = drag.current;
    drag.current = null;
    if (!d || d.lock !== 'x') return;
    swiped.current = true;
    window.setTimeout(() => { swiped.current = false; }, 0);
    const threshold = Math.min(72, d.width * 0.22);
    let nextOpen = lyricsOpen;
    if (commit) {
      if (!lyricsOpen && (d.dx <= -threshold || (d.dx <= -24 && d.velocity <= -0.35))) nextOpen = true;
      else if (lyricsOpen && (d.dx >= threshold || (d.dx >= 24 && d.velocity >= 0.35))) nextOpen = false;
    }
    setDragging(false);
    setDx(0);
    if (nextOpen !== lyricsOpen) {
      navigator.vibrate?.(8);
      onChangeLyrics(nextOpen);
    } else if (!nextOpen) {
      window.clearTimeout(unmountTimer.current);
      unmountTimer.current = window.setTimeout(() => setPeekLyrics(false), 320);
    }
  };

  return { stageRef, dx, dragging, peekLyrics, swiped, onPointerDown, onPointerMove, finish };
}

/**
 * Unified mobile cover/lyrics stage: the album cover dictates the exact intrinsic square height,
 * while inline lyrics sit in an absolute-inset sibling slide so toggling between them shifts the
 * lower player controls by 0px. Horizontal swipe smoothly slides between cover and lyrics.
 */
export function MobileCoverLyricsStage({
  lyricsOpen,
  onChangeLyrics,
  cover,
  lyrics,
}: {
  lyricsOpen: boolean;
  onChangeLyrics: (on: boolean) => void;
  cover: ReactNode;
  lyrics: ReactNode;
}) {
  const { stageRef, dx, dragging, peekLyrics, swiped, onPointerDown, onPointerMove, finish } = useStageSwipe(lyricsOpen, onChangeLyrics);
  const mountLyrics = lyricsOpen || peekLyrics;

  return (
    <div
      ref={stageRef}
      data-mobile-stage
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={() => finish(true)}
      onPointerCancel={() => finish(false)}
      onClickCapture={(e) => {
        if (!swiped.current) return;
        e.preventDefault();
        e.stopPropagation();
      }}
      className="relative touch-pan-y overflow-x-clip pt-2"
    >
      <div
        className={cx(
          'flex w-full items-stretch will-change-transform',
          !dragging && 'transition-transform duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
        )}
        style={{
          transform: dx ? `translateX(calc(${lyricsOpen ? '-100%' : '0%'} + ${dx}px))` : lyricsOpen ? 'translateX(-100%)' : 'translateX(0%)',
        }}
      >
        <div className="w-full shrink-0 px-6" aria-hidden={lyricsOpen && !dragging} inert={lyricsOpen && !dragging}>{cover}</div>
        <div className="relative w-full shrink-0" aria-hidden={!lyricsOpen && !dragging} inert={!lyricsOpen && !dragging}>
          <div className="absolute inset-0 px-3">{mountLyrics ? lyrics : null}</div>
        </div>
      </div>
    </div>
  );
}

/** Live karaoke lyric line overlaid over the bottom of the mobile album cover during playback. */
export function MobileCoverLyric({ refId, songId, paused = false, hidden = false }: { refId: string; songId?: string | null; paused?: boolean; hidden?: boolean }) {
  const docVisible = useDocumentVisible();
  const text = useTrackLyrics(refId, songId);
  const lines = text?.lines;
  const hasTimed = Boolean(lines?.length);
  const { translation, prefs } = useTrackTranslation(hasTimed ? text : null);
  const position = useListen((s) => s.position);
  const playing = useListen((s) => s.phase === 'playing');
  const aim = useSeekAim();
  const aiming = aim !== null;

  const ms = useKaraokeClock({
    position,
    playing,
    active: playing && hasTimed && !paused && !hidden && docVisible && !aiming,
    stepMs: text?.kind === 'word' ? 33 : 100,
  });

  if (hidden || !lines?.length) return null;

  const atMs = (aiming ? aim * 1000 : ms) - (text?.offset_ms ?? 0);
  const at = activeLine(lines, atMs);
  const pause = breakAt(lines, at, atMs);
  const outro = isAfterLastLine(lines, at, atMs);
  const line = at >= 0 ? lines[at] : null;
  const tl = translation?.status === 'ready' ? translation.lines : null;
  const trans = at >= 0 ? meaningfulTranslation(line?.text, tl?.[at]) : null;
  const replace = prefs.mode === 'replace';
  const showTrans = Boolean(!replace && trans && line);
  const wait = pause ? pause.left : at < 0 ? lines[0].t - atMs : 0;
  const visible = aiming || Boolean(line && !pause && !outro);

  return (
    <div
      aria-hidden="true"
      className={cx(
        'pointer-events-none absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/92 via-black/68 to-transparent px-4 pb-3 pt-14 text-center transition-opacity duration-200',
        visible ? 'opacity-100' : 'opacity-0',
      )}
    >
      {aiming && <div className="mb-0.5 text-[11px] font-medium tabular-nums text-accent/80">{fmtDuration(aim) || '0:00'}</div>}
      <div className={cx('line-clamp-2 text-[15px] font-semibold leading-snug', aiming ? 'text-accent' : 'text-white')}>
        {aiming ? (
          pause || !line ? (
            <span className="font-normal text-accent/85">♪ {pause ? 'проигрыш' : 'вступление'}{wait >= 1000 ? `, до текста ${Math.ceil(wait / 1000)} с` : ''}</span>
          ) : replace && trans ? trans : line.words?.length ? (
            <AimedLine line={line} ms={atMs} dim="text-accent/45" bright="text-accent" />
          ) : (line.text || '♪')
        ) : line && !pause ? (
          replace && trans ? trans : line.words?.length ? <KaraokeWords line={line} ms={atMs} glow={false} /> : (line.text || '♪')
        ) : '\u00a0'}
      </div>
      {showTrans && !pause && line && (
        <div className={cx('mt-0.5 line-clamp-2 text-[12.5px] font-medium leading-snug', aiming ? 'text-accent/70' : 'text-white/75')}>{trans}</div>
      )}
    </div>
  );
}

/** Dedicated fullscreen lyrics screen on mobile with lyrics controls and compact playback bar. */
export function MobileFullscreenLyrics({
  track, trackCtx, cover, songId, playing, phase, canNext, canPrev, pendingDir, onClose,
}: {
  track: ListenTrack;
  trackCtx: ReturnType<typeof trackMenuProps> | Record<string, never>;
  cover?: string | null;
  songId?: string | null;
  playing: boolean;
  phase: string;
  canNext: boolean;
  canPrev: boolean;
  pendingDir?: 'prev' | 'next';
  onClose: () => void;
}) {
  useBackDismiss(true, onClose);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.preventDefault(); onClose(); } };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return createPortal(
    <div role="dialog" aria-modal="true" aria-label="Текст песни во весь экран" data-scroll-lock className="hm-fs-lyrics fixed inset-0 z-[48] overflow-hidden overscroll-contain bg-bg">
      <div className="pt-safe pb-safe relative isolate flex h-full flex-col">
        <PlayerLight cover={cover} />
        <header className="flex h-14 shrink-0 items-center gap-3 px-4">
          <div {...trackCtx} className="flex min-w-0 flex-1 items-center gap-3">
            <Cover src={track.cover_small_url || track.cover_url} size={38} alt="" />
            <div className="min-w-0 flex-1">
              <div data-menu-title className="truncate text-sm font-bold text-fg">{track.title}</div>
              <div className="truncate text-xs text-muted">{track.artist}</div>
            </div>
          </div>
          <IconButton icon="shrink" label="Свернуть текст" onClick={onClose} className="text-muted hover:text-fg" />
        </header>

        <div className="min-h-0 flex-1 px-2"><Lyrics refId={track.ref} songId={songId} showControls /></div>

        <footer className="shrink-0 px-2 pb-2 pt-1">
          <MobileTimeline compact />
          <div className="flex items-center justify-center gap-6 pt-1">
            <span className="relative inline-flex items-center justify-center">
              <IconButton icon="prev" filled label={canPrev ? 'Предыдущий трек' : 'Сначала'} onClick={prev} size={24} className={cx('h-11 w-11', pendingDir === 'prev' && '!text-accent')} />
              {pendingDir === 'prev' && <span aria-hidden="true" className="hm-spin pointer-events-none absolute inset-0.5 rounded-full border-2 border-accent/25 border-t-accent" />}
            </span>
            <button type="button" onClick={toggle} aria-label={phase === 'error' ? 'Повторить' : playing ? 'Пауза' : 'Слушать'} className={playButtonClass('solid', 'h-12 w-12')}>
              {phase === 'error' ? <Icon name="refresh" size={22} stroke={2.4} /> : playing ? <Icon name="pause" size={22} stroke={3} /> : <Icon name="play" size={22} filled />}
            </button>
            <span className="relative inline-flex items-center justify-center">
              <IconButton icon="next" filled label="Следующий трек" onClick={() => void next()} disabled={!canNext} size={24} className={cx('h-11 w-11', pendingDir === 'next' && '!text-accent')} />
              {pendingDir === 'next' && <span aria-hidden="true" className="hm-spin pointer-events-none absolute inset-0.5 rounded-full border-2 border-accent/25 border-t-accent" />}
            </span>
          </div>
        </footer>
      </div>
    </div>,
    document.body,
  );
}

/** Single-line live karaoke strip (with optional translation line underneath) shown under the enlarged cover in artwork focus mode. */
export function FocusKaraokeLine({
  lines, offsetMs, translations, replace, hasSub, onOpenLyrics,
}: {
  lines: readonly LyricsLine[];
  offsetMs: number;
  translations?: readonly string[] | null;
  replace?: boolean;
  hasSub?: boolean;
  onOpenLyrics: () => void;
}) {
  const position = useListen((s) => s.position);
  const playing = useListen((s) => s.phase === 'playing');
  const ms = useKaraokeClock({ position, playing, active: playing });

  const atMs = ms - offsetMs;
  const at = activeLine(lines, atMs);
  const pause = breakAt(lines, at, atMs);
  const outro = isAfterLastLine(lines, at, atMs);
  const line = at >= 0 ? lines[at] : null;
  const trans = at >= 0 ? meaningfulTranslation(line?.text, translations?.[at]) : null;
  const introLeft = at < 0 && lines[0].t > atMs ? lines[0].t - atMs : 0;

  const mainLine = pause ? <InterludeDots left={pause.left} total={pause.total} /> :
    outro ? <span className="truncate text-fg/35">&nbsp;</span> :
    !line ? (introLeft >= 1000 ? <InterludeDots left={introLeft} total={Math.max(introLeft, lines[0].t)} /> : <span className="truncate text-fg/35">&nbsp;</span>) :
    replace && trans ? <span className="block max-w-full truncate px-4 text-fg/95">{trans}</span> :
    line.words?.length ? <span className="block max-w-full truncate px-5 py-4 -my-4"><KaraokeWords line={line} ms={atMs} /></span> :
    <span className="block max-w-full truncate px-4 text-fg/95">{line.text || '\u00a0'}</span>;

  const showSub = Boolean(hasSub && !replace && !pause && !outro && line);

  return (
    <button
      type="button"
      data-translated={hasSub ? '' : undefined}
      onClick={onOpenLyrics}
      title="Открыть полный текст песни"
      aria-label="Открыть полный текст песни"
      className="hm-focus-lyric group flex w-full shrink-0 flex-col items-center justify-center overflow-visible rounded-xl px-4 text-center font-bold transition-colors duration-150 hover:opacity-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
    >
      {mainLine}
      {showSub && (
        <span className="mt-0.5 block max-w-full truncate px-4 text-[0.68em] font-semibold leading-snug tracking-normal text-fg/60">{trans || '\u00a0'}</span>
      )}
    </button>
  );
}
