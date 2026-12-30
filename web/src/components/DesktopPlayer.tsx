import { NoticeLine } from './Notices';
import { PlayingArtists, PlayingMarks, PlayingTitle } from './NowPlaying';
import { askForLyrics, askForQueue } from '../lib/playerQueue';
import { tagKey } from '../lib/tags';
import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type CSSProperties } from 'react';
import { fmtDuration } from '../lib/format';
import { cycleRepeat, cycleShuffle, getListenState, hasNext, hasPrev, next, prev, previewStep, restartsFirst, setVolume, toggle, useListen } from '../lib/listen';
import { openEqualizer, useEqualizer } from '../lib/equalizer';
import { IOS } from '../lib/listenState';
import { listPolicy } from '../lib/playbackModes';
import { isUpload, type ListenTrack } from '../lib/listenTrack';
import { useSeek } from '../lib/seek';
import { Link, ROUTE_EVENT, closePlayer, parseHash } from '../lib/router';
import { openShare, prefetchTrackLinks } from '../lib/shareTrack';
import { useTrackLyrics } from '../lib/trackLyrics';
import { PlayLine } from './FileInfo';
import { ConnectStatusBar, PlaybackDevicesButton } from './PlaybackDevices';
import { filePickerTarget, openFindFile } from '../lib/findFile';
import { Icon } from './Icon';
import { SaveButton } from './PlaylistsButton';
import { DockKaraokeOverlay, DockSeekLyric, useDockLyricEnabled } from './SeekLine';
import { TrackMenuButton, menuTrackOf, type MenuTrack } from './TrackMenu';
import { trackMenuAt } from '../lib/trackMenu';
import { Button, Cover, IconButton, Marquee, cx, iconButtonClass, playButtonClass } from './ui';

export function toggleDesktopPlayerCover(currentHash: string, close: (fallback: string) => void): boolean {
  if (parseHash(currentHash).path !== '/player') return false;
  if (typeof document !== 'undefined' && document.fullscreenElement) {
    void document.exitFullscreen().catch((err) => console.debug('exitFullscreen failed', err));
  }
  close('/home');
  return true;
}

function getPlayerOpen(): boolean {
  return typeof window !== 'undefined' && window.location
    ? parseHash(window.location.hash || '').path === '/player'
    : false;
}

function subscribePlayerOpen(cb: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
    return () => {};
  }
  window.addEventListener('hashchange', cb);
  window.addEventListener('popstate', cb);
  window.addEventListener(ROUTE_EVENT, cb);
  return () => {
    window.removeEventListener('hashchange', cb);
    window.removeEventListener('popstate', cb);
    window.removeEventListener(ROUTE_EVENT, cb);
  };
}

function ChoosePlaybackFile({ compact = false }: { compact?: boolean }) {
  const track = useListen((state) => state.track);
  const info = useListen((state) => state.info);
  const failed = useListen((state) => state.phase === 'error');
  if (!failed || !track || isUpload(track) || track.nd_song_id || info?.kind === 'library') return null;
  const target = filePickerTarget({ ...track, library_track_id: info?.track_id ?? track.library_track_id });
  if (!target) return null;
  const choose = () => openFindFile(target);
  return compact
    ? <IconButton icon="search" size={18} label="Выбрать файл" onClick={choose} className="shrink-0 text-muted" />
    : <Button small icon="search" onClick={choose}>Выбрать файл</Button>;
}

/** The player of a computer: a bar along the bottom of the window (where a phone has its tab bar), compact until something plays. On the left the track (a click opens the full player with the queue)
 * and ♥, in the middle shuffle, ⏮ ▶ ⏭, repeat and the seek bar, on the right the queue and the volume. Its height is
 * `--tabbar-h`: the pages and their bottom bars keep clear of it as they do of the tab bar. */
export function DesktopPlayer() {
  const track = useListen((s) => s.track);
  const pending = useListen((s) => s.pending);
  const phase = useListen((s) => s.phase);
  const info = useListen((s) => s.info);
  const error = useListen((s) => s.error);
  const volume = useListen((s) => s.volume);
  const onWave = useListen((s) => s.context.startsWith('wave:'));
  const hasManual = useListen((s) => s.manualQueue.length > 0);
  const playerOpen = useSyncExternalStore(subscribePlayerOpen, getPlayerOpen, () => false);
  const volumeControl = useRef<HTMLDivElement>(null);
  const lastVolume = useRef(0.7);

  useEffect(() => {
    const control = volumeControl.current;
    if (!control) return;
    const adjust = (event: WheelEvent) => {
      if (!event.deltaY || event.ctrlKey) return;
      event.preventDefault();
      const percent = Math.round(getListenState().volume * 100);
      const nextVol = Math.min(1, Math.max(0, (percent - Math.sign(event.deltaY) * 5) / 100));
      if (nextVol > 0) lastVolume.current = nextVol;
      setVolume(nextVol);
    };
    control.addEventListener('wheel', adjust, { passive: false });
    return () => control.removeEventListener('wheel', adjust);
  }, []);

  const toggleMute = () => {
    if (volume > 0) {
      lastVolume.current = volume;
      setVolume(0);
    } else {
      setVolume(lastVolume.current > 0 ? lastVolume.current : 0.7);
    }
  };

  // what the menu of the track gets: the same whether it is opened here or from a row (`components/TrackMenu.tsx`)
  const menuTrack: MenuTrack | null = track && !isUpload(track) ? menuTrackOf(track, info) : null;
  const eq = useEqualizer();
  const volumeIcon = volume === 0 ? 'volumeOff' : volume < 0.5 ? 'volumeLow' : 'volume';
  return (
    <div data-empty={!track || undefined} className="hm-dock pb-safe fixed inset-x-0 bottom-0 z-40 bg-black" role="region" aria-label="Плеер">
      <ConnectStatusBar />
      <div className="grid h-(--tabbar-h) items-center gap-4 px-4">
        <div className="hm-dock-track flex min-w-0 items-center" onContextMenu={menuTrack ? trackMenuAt(menuTrack, undefined, true) : undefined}>
          {track ? (
            <>
              <Link
                to="/player"
                title={playerOpen ? 'Свернуть плеер' : 'Открыть плеер'}
                aria-label={playerOpen ? 'Свернуть плеер' : 'Открыть плеер'}
                aria-expanded={playerOpen}
                onClick={(e) => {
                  if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
                  if (toggleDesktopPlayerCover(window.location.hash, closePlayer)) e.preventDefault();
                }}
                className="group/cover relative shrink-0"
              >
                <Cover src={track.cover_small_url || track.cover_url} size={56} alt="" />
                <span
                  aria-hidden="true"
                  className="pointer-events-none absolute right-1 top-1 grid size-6 place-items-center rounded-full bg-black/70 text-white opacity-0 transition-opacity duration-150 group-hover/cover:opacity-100"
                >
                  <Icon name="down" size={14} className={playerOpen ? '' : 'rotate-180'} />
                </span>
              </Link>
              {/* Hug the track title/artist width so Like + Share stay right beside the text like Spotify */}
              <span className="ml-3 min-w-0">
                <Marquee className="text-sm font-medium leading-[1.25] text-fg">
                  <PlayingTitle track={track} info={info} mark />
                </Marquee>
                <span className="mt-0.5 flex items-center gap-1.5 text-xs leading-[1.25] text-muted">
                  <PlayingMarks track={track} onWave={onWave} size={13} />
                  <Marquee>
                    <PlayingArtists track={track} />
                  </Marquee>
                </span>
                <NoticeLine place="dock" className="block text-[11px] leading-[1.2]">
                  {pending ? (
                    <span className="block truncate text-[11px] leading-[1.2] text-accent" role="status" title={`Загрузка: «${pending.track.title}»`}>
                      <span className="hm-spin mr-1.5 inline-block h-2.5 w-2.5 rounded-full border-[1.5px] border-accent/30 border-t-accent align-[-0.1em]" />
                      Загрузка: «{pending.track.title}»…
                    </span>
                  ) : (
                    <PlayLine phase={phase} info={info} error={error} file={track.file} className="block truncate text-[11px] leading-[1.2] text-dim/80" />
                  )}
                </NoticeLine>
              </span>
              <span className="ml-2 flex shrink-0 items-center gap-0.5">
                <ChoosePlaybackFile compact />
                {!isUpload(track) && (
                  <SaveButton
                    songId={info?.nd_song_id ?? track.nd_song_id}
                    refId={track.ref}
                    listKey={tagKey({ library_track_id: info?.track_id ?? track.library_track_id })}
                    title={track.title}
                    data={{ ...track }}
                    size={18}
                    className="!h-8 !w-8"
                  />
                )}
                {!isUpload(track) && (
                  <IconButton
                    icon="share"
                    size={16}
                    label="Поделиться"
                    onPointerEnter={() => prefetchTrackLinks({ ref: track.ref, nd_song_id: info?.nd_song_id ?? track.nd_song_id })}
                    onClick={() => openShare({ title: track.title, artist: track.artist, ref: track.ref, nd_song_id: info?.nd_song_id ?? track.nd_song_id })}
                    className="!h-8 !w-8 text-muted hover:text-fg"
                  />
                )}
              </span>
            </>
          ) : (
            <NoticeLine place="idle" className="min-w-0 flex-1 text-sm"><span className="block truncate text-muted">Ничего не играет</span></NoticeLine>
          )}
        </div>

        <DockControls />

        <div className="hm-dock-tools flex min-w-0 items-center justify-end gap-0.5">
          {track && !isUpload(track) && <TrackMenuButton track={menuTrack!} className="!h-8 !w-8 text-muted hover:text-fg" inPlayer />}
          {!IOS && (
            <IconButton
              icon="equalizer"
              size={16}
              label="Эквалайзер"
              onClick={openEqualizer}
              className={cx('!h-8 !w-8', eq.enabled ? 'text-accent hover:text-accent' : 'text-muted hover:text-fg')}
            />
          )}
          {track && (
            <Link
              to="/player"
              onClick={(e) => { if (location.hash === '#/player') { e.preventDefault(); window.dispatchEvent(new Event('hm:lyrics')); } else askForLyrics(); }}
              data-panel="lyrics"
              title="Текст песни"
              aria-label="Текст песни"
              className={iconButtonClass('relative !h-8 !w-8 text-muted hover:text-fg')}
            >
              <Icon name="lyrics" size={16} />
            </Link>
          )}
          {(track || hasManual) && (
            <Link
              to="/player"
              onClick={(e) => { if (location.hash === '#/player') { e.preventDefault(); window.dispatchEvent(new Event('hm:queue')); } else askForQueue(); }}
              data-panel="queue"
              title="Очередь"
              aria-label="Очередь"
              className={iconButtonClass('relative !h-8 !w-8 text-muted hover:text-fg')}
            >
              <Icon name="queue" size={17} />
            </Link>
          )}
          <div ref={volumeControl} className="flex h-8 min-w-0 items-center gap-1 px-0.5">
            <IconButton
              icon={volumeIcon}
              size={16}
              label={volume === 0 ? 'Включить звук' : 'Выключить звук'}
              onClick={toggleMute}
              className="!h-8 !w-8 shrink-0 text-muted hover:text-fg"
            />
            <input
              type="range"
              className="hm-dock-volume hm-range w-[clamp(4rem,7.5vw,6rem)] min-w-0"
              aria-label="Громкость"
              aria-valuetext={`${Math.round(volume * 100)}%`}
              min={0}
              max={100}
              step={1}
              value={Math.round(volume * 100)}
              style={{ '--p': `${volume * 100}%` } as CSSProperties}
              onChange={(e) => {
                const nextVol = Number(e.target.value) / 100;
                if (nextVol > 0) lastVolume.current = nextVol;
                setVolume(nextVol);
              }}
            />
          </div>
          <PlaybackDevicesButton size={16} className="!h-8 !w-8" />
        </div>
      </div>
    </div>
  );
}


export type DockTopSlotMode = 'seek_lyric' | 'buttons' | 'karaoke';

export interface DockTopSlotInput {
  aim: number | null;
  hasTimedLyrics: boolean;
  dockLyricEnabled: boolean;
  lyricsOnScreen: boolean;
  playing: boolean;
  topHovered: boolean;
  topFocused: boolean;
  touchRevealed: boolean;
  noHoverDevice: boolean;
}

/** Computes which view occupies the fixed-height Top Slot inside `.hm-dock-controls`. */
export function resolveDockTopSlot(input: DockTopSlotInput): DockTopSlotMode {
  if (input.aim !== null && input.hasTimedLyrics) return 'seek_lyric';
  const topActive = input.topHovered || input.topFocused || input.touchRevealed || input.noHoverDevice;
  if (!input.dockLyricEnabled || input.lyricsOnScreen || !input.playing || !input.hasTimedLyrics || topActive) return 'buttons';
  return 'karaoke';
}

const ON_SCREEN_LYRICS_SELECTOR = '[data-player-panel="lyrics"], [data-focus-lyric], .hm-fs-lyrics';

export function isOnScreenLyricsVisible(): boolean {
  if (typeof document !== 'undefined' && typeof document.querySelector === 'function') {
    if (document.querySelector(ON_SCREEN_LYRICS_SELECTOR) !== null) return true;
  }
  if (typeof window !== 'undefined' && window.location) {
    if (parseHash(window.location.hash || '').path === '/lyrics-lab') return true;
  }
  return false;
}

function subscribeOnScreenLyrics(cb: () => void): () => void {
  let disposed = false;
  let scheduled = false;
  const notify = () => {
    if (disposed || scheduled) return;
    scheduled = true;
    queueMicrotask(() => {
      scheduled = false;
      if (!disposed) cb();
    });
  };

  let observer: MutationObserver | null = null;
  if (typeof MutationObserver === 'function' && typeof document !== 'undefined') {
    const target = document.body || document.documentElement;
    if (target && typeof target.nodeType === 'number') {
      observer = new MutationObserver(notify);
      observer.observe(target, {
        attributes: true,
        childList: true,
        subtree: true,
        attributeFilter: ['data-player-panel', 'data-focus-lyric', 'class'],
      });
    }
  }

  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('hashchange', notify);
    window.addEventListener('popstate', notify);
    window.addEventListener(ROUTE_EVENT, notify);
  }

  return () => {
    disposed = true;
    observer?.disconnect();
    if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
      window.removeEventListener('hashchange', notify);
      window.removeEventListener('popstate', notify);
      window.removeEventListener(ROUTE_EVENT, notify);
    }
  };
}

/** Tracks whether lyrics are already displayed on screen so dock karaoke auto-disables to keep transport buttons visible. */
export function useOnScreenLyricsVisible(): boolean {
  return useSyncExternalStore(subscribeOnScreenLyrics, isOnScreenLyricsVisible, () => false);
}

export type StepPreviewData =
  | {
      kind: 'track';
      label: 'Далее:' | 'Назад:' | 'С начала · 2× назад:';
      title: string;
      artist: string | null;
      coverUrl: string | null;
      duration: string | null;
    }
  | {
      kind: 'restart';
      label: 'С начала текущего трека';
    };

/** Formats in-place Bottom Slot preview data when hovering or focusing Prev/Next. */
export function resolveStepPreview(
  hoveredStep: 'prev' | 'next' | null,
  track: Pick<ListenTrack, 'title' | 'artist' | 'cover_small_url' | 'cover_url' | 'duration_s'> | undefined,
  restart: boolean,
): StepPreviewData | null {
  if (hoveredStep === null) return null;
  if (track) {
    const label = hoveredStep === 'next' ? 'Далее:' : restart ? 'С начала · 2× назад:' : 'Назад:';
    const duration = track.duration_s && track.duration_s > 0 ? fmtDuration(track.duration_s) || null : null;
    return {
      kind: 'track',
      label,
      title: track.title,
      artist: track.artist || null,
      coverUrl: track.cover_small_url || track.cover_url || null,
      duration,
    };
  }
  if (hoveredStep === 'prev' && restart) {
    return { kind: 'restart', label: 'С начала текущего трека' };
  }
  return null;
}

function subscribeHoverNone(cb: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return () => {};
  const mq = window.matchMedia('(hover: none)');
  mq.addEventListener?.('change', cb);
  return () => mq.removeEventListener?.('change', cb);
}

function getHoverNone(): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(hover: none)').matches;
}

function DockControls() {
  const track = useListen((s) => s.track);
  const pending = useListen((s) => s.pending);
  const phase = useListen((s) => s.phase);
  const info = useListen((s) => s.info);
  const shuffle = useListen((s) => s.shuffle);
  const smart = useListen((s) => s.smart);
  const repeat = useListen((s) => s.repeat);
  const onWave = useListen((s) => s.context.startsWith('wave:'));
  const allowShuffle = useListen((s) => listPolicy(s.listId, s.context).allowShuffle);
  const canNext = useListen((s) => hasNext(s) || (s.repeat === 'all' && !s.context.startsWith('wave:')));
  const canPrev = useListen(hasPrev);
  const position = useListen((s) => s.position);
  const duration = useListen((s) => s.duration);

  const [topHovered, setTopHovered] = useState(false);
  const [topFocused, setTopFocused] = useState(false);
  const [touchRevealed, setTouchRevealed] = useState(false);
  const [hoveredStep, setHoveredStep] = useState<'prev' | 'next' | null>(null);
  const noHoverDevice = useSyncExternalStore(subscribeHoverNone, getHoverNone, () => false);

  const dockLyricEnabled = useDockLyricEnabled();
  const lyricsOnScreen = useOnScreenLyricsVisible();
  const refId = track?.ref;
  const songId = info?.nd_song_id ?? track?.nd_song_id;
  const lyrics = useTrackLyrics(refId, songId);
  const lines = lyrics?.lines;
  const hasTimedLyrics = Boolean(lines?.length);
  const { shownPos, aim, range } = useSeek(position, duration);

  const waiting = phase === 'resolving' || phase === 'loading';
  const transportPlaying = phase === 'playing' || waiting;
  const topSlot = resolveDockTopSlot({
    aim,
    hasTimedLyrics,
    dockLyricEnabled,
    lyricsOnScreen,
    playing: phase === 'playing',
    topHovered,
    topFocused,
    touchRevealed,
    noHoverDevice,
  });

  const handleStepHover = useCallback((dir: 'prev' | 'next') => setHoveredStep(dir), []);
  const handleStepHoverEnd = useCallback(
    (dir: 'prev' | 'next') => setHoveredStep((cur) => (cur === dir ? null : cur)),
    [],
  );

  const activeHoveredStep =
    hoveredStep === 'prev' && !track ? null
    : hoveredStep === 'next' && (!track || !canNext) ? null
    : hoveredStep;
  const stepTrack = useListen(() => (activeHoveredStep ? previewStep(activeHoveredStep) : undefined));
  const stepRestart = useListen(() => activeHoveredStep === 'prev' && restartsFirst());
  const stepPreview = resolveStepPreview(activeHoveredStep, stepTrack, stepRestart);

  const showAimInLeftSlot = aim !== null && !hasTimedLyrics;
  const leftTime = track ? fmtDuration(showAimInLeftSlot ? aim : shownPos) || '0:00' : '';

  return (
    <div className="hm-dock-controls flex h-full w-full min-w-0 flex-col items-center justify-center">
      <div
        className="relative flex h-9 w-full items-center justify-center"
        onPointerEnter={(e) => { if (e.pointerType === 'mouse') setTopHovered(true); }}
        onPointerLeave={() => { setTopHovered(false); setTouchRevealed(false); }}
        onPointerDown={(e) => { if (e.pointerType !== 'mouse') setTouchRevealed(true); }}
        onFocusCapture={() => setTopFocused(true)}
        onBlurCapture={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
            setTopFocused(false);
            setTouchRevealed(false);
          }
        }}
      >
        <div
          className={cx(
            'flex h-8 items-center gap-2 transition-opacity duration-150',
            topSlot === 'buttons' ? 'pointer-events-auto opacity-100' : 'pointer-events-none opacity-0',
          )}
        >
          <IconButton
            icon={smart ? 'shuffleSmart' : 'shuffle'}
            size={16}
            label={!allowShuffle ? 'Перемешивание недоступно для этого списка' : smart ? 'Умное перемешивание включено' : shuffle ? 'Перемешивание включено' : 'Перемешать'}
            aria-pressed={shuffle && allowShuffle}
            disabled={!track || !allowShuffle}
            onClick={cycleShuffle}
            className={cx('!h-8 !w-8', shuffle && allowShuffle ? '!text-accent' : 'text-muted hover:text-fg')}
          />
          <StepButton
            direction="prev"
            label={canPrev ? 'Предыдущий трек' : 'Сначала'}
            disabled={!track}
            pending={pending?.dir === 'prev'}
            onHover={handleStepHover}
            onHoverEnd={handleStepHoverEnd}
          />
          <button
            type="button"
            onClick={toggle}
            disabled={!track}
            aria-label={phase === 'error' ? 'Повторить' : transportPlaying ? 'Пауза' : 'Слушать'}
            className={playButtonClass('solid', 'mx-1 h-8 w-8 transition-transform duration-150 hover:scale-105 active:scale-95')}
          >
            {phase === 'error' ? <Icon name="refresh" size={16} stroke={2.4} /> : transportPlaying ? <Icon name="pause" size={16} stroke={3} /> : <Icon name="play" size={16} filled />}
          </button>
          <StepButton
            direction="next"
            label="Следующий трек"
            disabled={!track || !canNext}
            pending={pending?.dir === 'next'}
            onHover={handleStepHover}
            onHoverEnd={handleStepHoverEnd}
          />
          <IconButton
            icon={repeat === 'one' ? 'repeat1' : 'repeat'}
            size={16}
            label={repeat === 'off' ? 'Повтор выключен' : repeat === 'all' ? 'Повтор очереди' : 'Повтор трека'}
            disabled={!track || (onWave && repeat !== 'one')}
            onClick={cycleRepeat}
            className={cx('!h-8 !w-8', repeat !== 'off' ? '!text-accent' : 'text-muted hover:text-fg')}
          />
        </div>
        {topSlot === 'seek_lyric' && aim !== null && lines && lines.length > 0 && (
          <DockSeekLyric aim={aim} lines={lines} offsetMs={lyrics?.offset_ms ?? 0} />
        )}
        {topSlot === 'karaoke' && lines && lines.length > 0 && (
          <DockKaraokeOverlay
            lines={lines}
            offsetMs={lyrics?.offset_ms ?? 0}
            position={position}
            playing={phase === 'playing'}
            trackKey={`${refId ?? ''}|${songId ?? ''}`}
          />
        )}
      </div>

      <div className="relative flex h-5 w-full items-center justify-center">
        <div
          className={cx(
            'flex w-full items-center gap-2 text-[11px] tabular-nums text-muted transition-opacity duration-150',
            stepPreview ? 'pointer-events-none opacity-0' : 'opacity-100',
          )}
        >
          <span className={cx('w-9 shrink-0 text-right', showAimInLeftSlot && 'font-medium text-fg')}>{leftTime}</span>
          <span className="relative flex min-w-0 flex-1">
            <input {...range} className="hm-range min-w-0 flex-1" disabled={!track || !duration || phase === 'resolving' || phase === 'error'} />
          </span>
          <span className="w-9 shrink-0">{track ? fmtDuration(duration) || '–:––' : ''}</span>
        </div>
        {stepPreview && <DockStepPreview preview={stepPreview} />}
      </div>
    </div>
  );
}

// Keep playback ticks and pointer scrubbing local to the timeline.
function StepButton({
  direction,
  label,
  disabled,
  pending,
  onHover,
  onHoverEnd,
}: {
  direction: 'prev' | 'next';
  label: string;
  disabled: boolean;
  pending: boolean;
  onHover: (dir: 'prev' | 'next') => void;
  onHoverEnd: (dir: 'prev' | 'next') => void;
}) {
  useEffect(() => {
    if (disabled) onHoverEnd(direction);
  }, [disabled, direction, onHoverEnd]);

  return (
    <span className="relative inline-flex items-center justify-center">
      <button
        type="button"
        aria-label={label}
        disabled={disabled}
        onPointerEnter={(e) => { if (e.pointerType === 'mouse' && !disabled) onHover(direction); }}
        onPointerLeave={(e) => { if (e.pointerType === 'mouse') onHoverEnd(direction); }}
        onPointerDown={(e) => { if (e.pointerType !== 'mouse') onHoverEnd(direction); }}
        onFocus={(e) => { if (!disabled && e.currentTarget.matches(':focus-visible')) onHover(direction); }}
        onBlur={() => onHoverEnd(direction)}
        onKeyDown={(e) => { if (e.key === 'Escape') onHoverEnd(direction); }}
        onClick={() => {
          if (direction === 'prev') prev();
          else void next();
        }}
        className={iconButtonClass(cx('!h-8 !w-8', pending ? '!text-accent' : 'text-muted hover:text-fg'))}
      >
        <Icon name={direction} filled size={16} />
      </button>
      {pending && <span aria-hidden className="hm-spin pointer-events-none absolute inset-0.5 rounded-full border-2 border-accent/25 border-t-accent" />}
    </span>
  );
}

function DockStepPreview({ preview }: { preview: StepPreviewData }) {
  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 flex items-center justify-center gap-2 px-2 text-xs transition-opacity duration-150"
    >
      {preview.kind === 'track' ? (
        <>
          <Cover src={preview.coverUrl} alt="" size={20} className="h-5 w-5 shrink-0 rounded-[4px]" />
          <span className="shrink-0 text-muted">{preview.label}</span>
          <span className="min-w-0 truncate">
            <span className="font-semibold text-fg">{preview.title}</span>
            {preview.artist ? <span className="text-muted"> · {preview.artist}</span> : null}
          </span>
          {preview.duration && (
            <span className="shrink-0 font-mono text-[11px] text-dim tabular-nums">{preview.duration}</span>
          )}
        </>
      ) : (
        <span className="truncate text-xs text-muted">{preview.label}</span>
      )}
    </div>
  );
}
