import { useLayoutEffect, useRef, type Touch, type TouchEvent } from 'react';
import { useQueueSwipeStyle, type QueueSwipeStyle } from '../lib/appearance';
import { tracksWord } from '../lib/format';
import { useLasting } from '../lib/hooks';
import { hasNext, next, prev, toggle, useListen } from '../lib/listen';
import type { ListenPhase } from '../lib/listenState';
import { isUpload, type ListenTrack } from '../lib/listenTrack';
import type { ManualQueueEntry } from '../lib/manualQueue';
import {
  undoLastSwipeQueue,
  useQueueSwipeFeedback,
  type QueueSwipeLanding,
  type QueueSwipeUndoBanner,
} from '../lib/queueSwipeFeedback';
import { Link, navigate } from '../lib/router';
import { tagKey } from '../lib/tags';
import { menuPressProps } from './ContextMenu';
import { PlayLine } from './FileInfo';
import { Icon } from './Icon';
import { NoticeLine } from './Notices';
import { PlayingArtists, PlayingMarks, PlayingTitle } from './NowPlaying';
import { ConnectStatusBar } from './PlaybackDevices';
import { SaveButton } from './PlaylistsButton';
import { menuTrackOf } from './TrackMenu';
import { openTrackMenu } from '../lib/trackMenu';
import { Cover, cx, iconButtonClass } from './ui';

export function MiniPlayer() {
  const track = useListen((s) => s.track);
  const manualQueue = useListen((s) => s.manualQueue);
  const manualCount = manualQueue.length;
  const phase = useListen((s) => s.phase);
  const queueSwipeStyle = useQueueSwipeStyle();
  const feedback = useQueueSwipeFeedback();
  const canNext = useListen((s) => hasNext(s) || (s.repeat === 'all' && !s.context.startsWith('wave:')));
  const box = useRef<HTMLDivElement>(null);
  const shown = !!track || manualCount > 0;

  useLayoutEffect(() => {
    const el = box.current;
    const root = document.documentElement;
    if (!shown || !el) return;
    let last = -1;
    const ro = new ResizeObserver(([entry]) => {
      const h = Math.round(entry.borderBoxSize?.[0]?.blockSize ?? el.offsetHeight);
      if (h === last) return;
      last = h;
      root.style.setProperty('--player-h', `${h}px`);
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
      root.style.removeProperty('--player-h');
    };
  }, [shown]);

  const bar = 'fixed inset-x-0 bottom-[calc(var(--tabbar-h)+env(safe-area-inset-bottom))] z-40 mx-auto max-w-(--app-w) px-2 pb-1';
  if (!track) {
    if (manualCount <= 0) return null;
    return (
      <div ref={box} className={bar}>
        <MiniIdleBar manualQueue={manualQueue} style={queueSwipeStyle} landing={feedback.landing} undoBanner={feedback.undoBanner} />
      </div>
    );
  }

  return (
    <div ref={box} className={bar} role="region" aria-label="Прослушивание">
      <MiniActiveBar
        track={track}
        phase={phase}
        canNext={canNext}
        manualQueue={manualQueue}
        style={queueSwipeStyle}
        feedback={feedback}
      />
    </div>
  );
}

function MiniActiveBar({ track, phase, canNext, manualQueue, style, feedback }: {
  track: ListenTrack; phase: ListenPhase; canNext: boolean; manualQueue: readonly ManualQueueEntry[];
  style: QueueSwipeStyle; feedback: ReturnType<typeof useQueueSwipeFeedback>;
}) {
  const pending = useListen((s) => s.pending);
  const info = useListen((s) => s.info);
  const local = useListen((s) => s.local);
  const error = useListen((s) => s.error);
  const onWave = useListen((s) => s.context.startsWith('wave:'));
  const shownWaiting = useLasting(phase === 'resolving' || phase === 'loading');
  const start = useRef<Touch | null>(null);
  const waiting = phase === 'resolving' || phase === 'loading';
  const playing = phase === 'playing' || waiting;
  const swipeFlash = renderSwipeSubtitle(style, feedback.landing, feedback.undoBanner);
  const swipe = {
    onTouchStart(e: TouchEvent) { start.current = e.touches.length === 1 ? e.touches[0] : null; },
    onTouchCancel() { start.current = null; },
    onTouchEnd(e: TouchEvent) {
      const first = start.current;
      start.current = null;
      if (!first || !e.changedTouches.length) return;
      const dx = e.changedTouches[0].clientX - first.clientX;
      const dy = e.changedTouches[0].clientY - first.clientY;
      if (dy < -48 && -dy > Math.abs(dx) * 1.5) navigate('/player', { overlay: true });
      else if (Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.5) {
        if (dx > 0) prev();
        else if (canNext) next();
      }
    },
  };
  return (
    <div
      data-mini-player-box
      {...swipe}
      {...(isUpload(track) ? {} : menuPressProps((at) => openTrackMenu({ track: menuTrackOf(track, info), inPlayer: true, at })))}
      className="touch-none anim-up relative overflow-hidden rounded-xl bg-raised select-none [-webkit-touch-callout:none]"
    >
      <ConnectStatusBar compact />
      <div className="flex items-center gap-1 py-1.5 pl-2 pr-1">
        <Link to="/player" overlay className="flex min-w-0 flex-1 items-center gap-3" title="Открыть плеер">
          <Cover src={track.cover_small_url || track.cover_url} size={40} alt="" />
          <div className="min-w-0 flex-1">
            <PlayingTitle track={track} info={info} link={false} className="block truncate text-[15px] font-medium leading-tight" />
            {swipeFlash ?? (phase === 'error' ? (
              <PlayLine phase={phase} info={info} error={error} className="block truncate text-[13px] leading-tight" />
            ) : (
              <NoticeLine place="mini" className="text-[13px] leading-tight">
                {pending ? (
                  <span className="block truncate text-accent" role="status" title={`Загрузка: «${pending.track.title}»`}>
                    <span className="hm-spin mr-1.5 inline-block h-2.5 w-2.5 rounded-full border-[1.5px] border-accent/30 border-t-accent align-[-0.1em]" />
                    Загрузка: «{pending.track.title}»…
                  </span>
                ) : (
                  <div className="flex items-center gap-1.5 text-muted">
                    {shownWaiting && <PlayLine phase={phase} info={info} local={local} className="shrink-0" />}
                    <PlayingMarks track={track} onWave={onWave} />
                    <span className="truncate"><PlayingArtists track={track} link={false} /></span>
                  </div>
                )}
              </NoticeLine>
            ))}
          </div>
        </Link>
        {style === 'undo' && feedback.undoBanner ? <QueueUndoControls banner={feedback.undoBanner} /> : (
          <>
            {!isUpload(track) && (
              <SaveButton songId={info?.nd_song_id ?? track.nd_song_id} refId={track.ref} listKey={tagKey({ library_track_id: info?.track_id ?? track.library_track_id })} title={track.title} data={{ ...track }} size={20} />
            )}
            <button type="button" onClick={toggle} aria-label={phase === 'error' ? 'Повторить' : playing ? 'Пауза' : 'Слушать'} className={iconButtonClass()}>
              <Icon name={phase === 'error' ? 'refresh' : playing ? 'pause' : 'play'} size={24} stroke={phase === 'error' ? 2.4 : 3} filled={phase !== 'error' && !playing} />
            </button>
            <div className="flex items-center">
              {style === 'stack' && manualQueue.length > 0 && <QueuePeekStack manualQueue={manualQueue} />}
              <div className="relative">
                <button type="button" data-mini-next-btn className={iconButtonClass(cx(pending?.dir === 'next' || feedback.pulsing ? '!text-accent' : 'text-fg', feedback.pulsing && 'scale-[1.18] motion-reduce:scale-100'))} aria-label="Следующий трек" disabled={!canNext} onClick={() => next()}>
                  <Icon name="next" size={21} filled />
                </button>
                {feedback.ringing && <span aria-hidden="true" className="pointer-events-none absolute inset-2.5 rounded-full border-2 border-accent animate-ping motion-reduce:hidden" />}
                {style === 'fly' && feedback.landing && <QueueLandingBadge landing={feedback.landing} />}
              </div>
            </div>
          </>
        )}
      </div>
      <div aria-hidden="true" className="absolute inset-x-2 bottom-0 h-0.5 overflow-hidden rounded-full bg-fg/15">
        <MiniProgress />
      </div>
    </div>
  );
}

function MiniIdleBar({
  manualQueue,
  style,
  landing,
  undoBanner,
}: {
  manualQueue: readonly ManualQueueEntry[];
  style: QueueSwipeStyle;
  landing: QueueSwipeLanding | null;
  undoBanner: QueueSwipeUndoBanner | null;
}) {
  return (
    <div data-mini-player-box className="flex min-h-12 items-center gap-2 rounded-xl bg-raised py-1.5 pl-3 pr-2">
      <Link to="/player" overlay className="flex min-w-0 flex-1 items-center gap-3">
        <Icon name="queue" size={20} className="shrink-0" />
        <div className="min-w-0 flex-1">
          <span className="block truncate">Ручная очередь · {tracksWord(manualQueue.length)}</span>
          {renderSwipeSubtitle(style, landing, undoBanner)}
        </div>
      </Link>
      {style === 'undo' && undoBanner ? (
        <QueueUndoControls banner={undoBanner} />
      ) : style === 'stack' && manualQueue.length > 0 ? (
        <QueuePeekStack manualQueue={manualQueue} />
      ) : null}
    </div>
  );
}

function renderSwipeSubtitle(style: QueueSwipeStyle, landing: QueueSwipeLanding | null, undoBanner: QueueSwipeUndoBanner | null) {
  if (style === 'undo' && undoBanner) {
    return <div className="truncate text-xs font-medium text-accent">«{undoBanner.title}»</div>;
  }
  if ((style === 'fly' || style === 'stack') && landing) {
    return (
      <div className="truncate text-xs font-medium text-accent">
        {landing.front ? `↳ Следующим: «${landing.title}»` : `↳ В очереди (#${landing.queueTotal}): «${landing.title}»`}
      </div>
    );
  }
  return null;
}

function QueueUndoControls({ banner }: { banner: QueueSwipeUndoBanner }) {
  return (
    <div
      className="flex shrink-0 items-center gap-1"
      onPointerDown={(e) => e.stopPropagation()}
      onTouchStart={(e) => e.stopPropagation()}
      onTouchEnd={(e) => e.stopPropagation()}
    >
      <span className="inline-flex items-center gap-1.5 rounded-lg border border-accent/40 bg-accent/15 px-2 py-1">
        <Cover src={banner.track.cover_small_url || banner.track.cover_url} size={18} alt="" />
        <span className="whitespace-nowrap text-[11px] font-semibold text-accent tabular-nums">
          {banner.front ? 'Следующим' : `#${banner.queueTotal}`}
        </span>
      </span>
      <button
        type="button"
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          undoLastSwipeQueue();
        }}
        className="group inline-flex min-h-11 shrink-0 items-center px-1"
      >
        <span className="rounded-full bg-fg/12 px-2.5 py-1 text-[11px] font-semibold text-fg transition group-hover:bg-fg/20 group-active:scale-95">
          Отменить
        </span>
      </button>
    </div>
  );
}

function QueuePeekStack({ manualQueue }: { manualQueue: readonly ManualQueueEntry[] }) {
  const first = manualQueue[0];
  const second = manualQueue[1];
  return (
    <div className="pointer-events-none relative mr-0.5 size-5.5 shrink-0" aria-hidden="true">
      {second && (
        <span className="absolute inset-0 translate-x-1 scale-90 overflow-hidden rounded-[5px] opacity-55">
          <Cover src={second.track.cover_small_url || second.track.cover_url} size={22} alt="" />
        </span>
      )}
      <span key={first.key} className="absolute inset-0 overflow-hidden rounded-[5px] ring-1 ring-fg/30 shadow-md">
        <Cover src={first.track.cover_small_url || first.track.cover_url} size={22} alt="" />
      </span>
      {manualQueue.length > 1 && (
        <span className="absolute -bottom-1 -left-1 grid h-3.5 min-w-3.5 place-items-center rounded-full bg-accent px-1 text-[9px] font-extrabold text-on-accent tabular-nums">
          {manualQueue.length}
        </span>
      )}
    </div>
  );
}

function QueueLandingBadge({ landing }: { landing: QueueSwipeLanding }) {
  return (
    <div className="pointer-events-none absolute -top-0.5 -right-0.5">
      {landing.front ? (
        <span className="flex items-center gap-0.5 rounded-full bg-bg p-0.5 ring-2 ring-accent shadow-md">
          <Cover src={landing.track.cover_small_url || landing.track.cover_url} size={15} round alt="" />
          <span className="px-1 text-[9px] font-extrabold text-accent tabular-nums">1</span>
        </span>
      ) : (
        <span className="grid h-4 min-w-4 place-items-center rounded-full bg-accent px-1.5 text-[10px] font-extrabold text-on-accent shadow-md tabular-nums">
          +{landing.queueTotal}
        </span>
      )}
    </div>
  );
}

/** Keeps the end of the page above the player. */
export function PlayerSpacer() {
  const shown = useListen((s) => !!s.track || s.manualQueue.length > 0);
  return shown ? <div aria-hidden="true" style={{ height: 'var(--player-h, 0px)' }} /> : null;
}

function MiniProgress() {
  const ratio = useListen((s) => s.duration ? Math.min(1, s.position / s.duration) : 0);
  return <div className="h-full origin-left bg-accent" style={{ transform: `scaleX(${ratio})` }} />;
}
