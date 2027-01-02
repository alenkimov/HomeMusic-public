import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { flushSync } from 'react-dom';
import { Icon } from '../components/Icon';
import { Lyrics } from '../components/Lyrics';
import {
  FocusKaraokeLine,
  MobileFullscreenLyrics,
  MobileTimeline,
} from '../components/MobilePlayerOverlays';
import {
  MobileCoverThreePaneStage,
  MobilePlayerTagsPane,
  type MobilePlayerStagePane,
} from '../components/MobilePlayerTagsPane';
import { NoticeLine } from '../components/Notices';
import { PlayingArtists, PlayingMarks, PlayingTitle } from '../components/NowPlaying';
import { PlaybackDevicesButton } from '../components/PlaybackDevices';
import { PlayerDetails } from '../components/PlayerDetails';
import { PlayerLight } from '../components/PlayerLight';
import { SaveButton } from '../components/PlaylistsButton';
import { QueueList } from '../components/QueueList';
import { TrackMenuButton, menuTrackOf } from '../components/TrackMenu';
import { Cover, Empty, IconButton, Sheet, Spinner, cx, playButtonClass } from '../components/ui';
import { useDesktop } from '../lib/desktop';
import { activeEqLabel, openEqualizer, useEqualizer } from '../lib/equalizer';
import { useLasting } from '../lib/hooks';
import { cycleRepeat, cycleShuffle, downloadRef, hasNext, hasPrev, next, prev, toggle, useListen } from '../lib/listen';
import { IOS } from '../lib/listenState';
import type { ListenOut } from '../api/types';
import { isUpload, type ListenTrack } from '../lib/listenTrack';
import { meaningfulTranslation } from '../lib/lyrics';
import { listPolicy } from '../lib/playbackModes';
import { lyricsAsked, queueAsked } from '../lib/playerQueue';
import { usePlaylistIndex } from '../lib/playlistQueries';
import { Link, backgroundRoute, closePlayer } from '../lib/router';
import { openShare } from '../lib/shareTrack';
import { addRec, hideRec } from '../lib/smartShuffle';
import { tagKey } from '../lib/tags';
import { listenTopPull } from '../lib/topPull';
import { useTrackLyrics, useTrackTranslation } from '../lib/trackLyrics';
import { trackMenuProps } from '../lib/trackMenu';

const WIDE = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia('(min-width: 1024px), (min-width: 800px) and (hover: hover) and (pointer: fine)') : null;
const watchWide = (cb: () => void) => {
  WIDE?.addEventListener('change', cb);
  return () => WIDE?.removeEventListener('change', cb);
};
/** A window wide enough for two columns. */
const useWide = () => useSyncExternalStore(watchWide, () => !!WIDE?.matches, () => false);

export function MobilePlayerSheet() {
  const sheet = useRef<HTMLDivElement>(null);
  const scroller = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const layer = sheet.current!;
    const scroll = scroller.current!;
    let animation: Animation | null = null;
    let closing = false;
    const stop = listenTopPull(scroll, {
      ready: () => !closing && !animation && scroll.scrollTop <= 1,
      move: (distance) => {
        if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
          layer.style.transform = `translateY(${distance}px)`;
        }
      },
      end: (distance) => {
        closing = distance >= 85;
        const finish = () => {
          animation = null;
          if (closing) closePlayer('/home');
        };
        const from = layer.style.transform;
        const to = closing ? 'translateY(100%)' : '';
        layer.style.transform = to;
        if (!from) {
          finish();
          return;
        }
        animation = layer.animate([{ transform: from }, { transform: to || 'none' }], {
          duration: 190, easing: 'ease-out',
        });
        void animation.finished.then(finish, () => {});
      },
    });
    return () => {
      stop();
      animation?.cancel();
    };
  }, []);

  return (
    <div ref={sheet} role="dialog" aria-modal="true" aria-label="Плеер" className="hm-sheet-in fixed inset-0 z-[45] bg-bg">
      <div ref={scroller} className="no-scrollbar h-full overflow-y-auto overscroll-y-none">
        <PlayerPage />
      </div>
    </div>
  );
}

function usePlayerViewModes(desktop: boolean, wide: boolean) {
  const [lyricsWanted] = useState(lyricsAsked);
  const [lyrics, setLyrics] = useState(() => {
    if (lyricsWanted) return true;
    try {
      const saved = localStorage.getItem('hm-player-lyrics');
      return saved == null ? desktop && !!WIDE?.matches : saved === '1';
    } catch {
      return false;
    }
  });
  const [fullLyrics, setFullLyrics] = useState(false);
  const [queueOpen, setQueueOpen] = useState(() => queueAsked() && !lyricsWanted);
  const [stagePane, setStagePane] = useState<MobilePlayerStagePane>(() => (lyricsWanted ? 'lyrics' : 'cover'));
  const [mobileImmersionOn, setMobileImmersionOn] = useState(false);
  const [artFocusOn, setArtFocusOn] = useState(false);
  const artFocus = desktop && artFocusOn;
  const mobileImmersion = !desktop && !wide && mobileImmersionOn;
  const artRef = useRef<HTMLButtonElement>(null);

  const runArtTransition = useCallback((mutate: () => void, refocusArt = false) => {
    const el = artRef.current;
    const reduce = typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    const startVT = typeof document !== 'undefined'
      ? (document as Document & { startViewTransition?: (cb: () => void) => { finished: Promise<void> } }).startViewTransition?.bind(document)
      : undefined;
    if (!startVT || reduce || !el) {
      mutate();
      if (refocusArt) artRef.current?.focus();
      return;
    }
    el.style.viewTransitionName = 'hm-player-art';
    const transition = startVT(() => {
      flushSync(mutate);
      if (artRef.current) artRef.current.style.viewTransitionName = 'hm-player-art';
    });
    void transition.finished.finally(() => {
      if (artRef.current) artRef.current.style.viewTransitionName = '';
      if (el !== artRef.current) el.style.viewTransitionName = '';
      if (refocusArt) artRef.current?.focus();
    });
  }, []);

  const toggleArtFocus = useCallback((refocus = false) => {
    if (desktop) runArtTransition(() => setArtFocusOn((v) => !v), refocus);
  }, [desktop, runArtTransition]);

  const exitArtFocus = useCallback((refocus = false) => {
    if (artFocusOn) runArtTransition(() => setArtFocusOn(false), refocus);
  }, [artFocusOn, runArtTransition]);

  useEffect(() => {
    if (!artFocus) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !document.fullscreenElement) {
        e.preventDefault();
        exitArtFocus(true);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [artFocus, exitArtFocus]);

  const [full, setFull] = useState(() => !!document.fullscreenElement);
  useEffect(() => {
    const changed = () => setFull(!!document.fullscreenElement);
    document.addEventListener('fullscreenchange', changed);
    return () => {
      document.removeEventListener('fullscreenchange', changed);
      if (document.fullscreenElement) void document.exitFullscreen?.().catch((e) => console.debug('exit fullscreen failed', e));
    };
  }, []);
  useEffect(() => {
    if (!full) return;
    let lock: { release: () => Promise<void> } | null = null;
    let over = false;
    const wake = (navigator as Navigator & { wakeLock?: { request: (type: 'screen') => Promise<{ release: () => Promise<void> }> } }).wakeLock;
    void wake?.request('screen').then((l) => (over ? void l.release().catch((e) => console.debug('wake lock release failed', e)) : (lock = l)), (e) => console.debug('wake lock request failed', e));
    return () => {
      over = true;
      void lock?.release().catch((e) => console.debug('wake lock release failed', e));
    };
  }, [full]);

  const canFull = !!document.documentElement.requestFullscreen;
  const toggleFull = () =>
    void (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch((e) => console.debug('fullscreen toggle failed', e));

  const textHidden = (desktop || wide) && queueOpen;
  const textShown = lyrics && !textHidden;
  const setLyricsState = useCallback((on: boolean) => {
    setLyrics(on);
    try { localStorage.setItem('hm-player-lyrics', on ? '1' : '0'); } catch { /* optional */ }
  }, []);

  const toggleLyrics = useCallback(() => {
    if (artFocus) {
      runArtTransition(() => { setArtFocusOn(false); setQueueOpen(false); setLyrics(true); });
      try { localStorage.setItem('hm-player-lyrics', '1'); } catch { /* optional */ }
      return;
    }
    const on = !textShown;
    if (textHidden) setQueueOpen(false);
    setLyricsState(on);
  }, [artFocus, runArtTransition, textShown, textHidden, setLyricsState]);

  useEffect(() => {
    const queue = () => {
      if (artFocus) {
        runArtTransition(() => { setArtFocusOn(false); setQueueOpen(true); });
        return;
      }
      setQueueOpen((v) => !v);
    };
    window.addEventListener('hm:lyrics', toggleLyrics);
    window.addEventListener('hm:queue', queue);
    return () => {
      window.removeEventListener('hm:lyrics', toggleLyrics);
      window.removeEventListener('hm:queue', queue);
    };
  }, [artFocus, runArtTransition, toggleLyrics]);

  const toggleMobileImmersion = useCallback(() => {
    if (desktop || wide) return;
    setStagePane('cover');
    setMobileImmersionOn((v) => !v);
  }, [desktop, wide]);

  const exitMobileImmersion = useCallback(() => setMobileImmersionOn(false), []);

  const changeStagePane = useCallback((next: MobilePlayerStagePane) => {
    setMobileImmersionOn(false);
    setStagePane(next);
  }, []);

  const toggleMobileLyrics = useCallback(() => {
    if (wide) {
      if (queueOpen) setQueueOpen(false);
      setLyricsState(!textShown);
      return;
    }
    setMobileImmersionOn(false);
    setFullLyrics((v) => !v);
  }, [wide, queueOpen, textShown, setLyricsState]);

  const mobileLyricsOpen = wide ? textShown : fullLyrics;

  return {
    lyrics, setLyricsState, fullLyrics, setFullLyrics, queueOpen, setQueueOpen,
    stagePane, changeStagePane, mobileImmersion, toggleMobileImmersion, exitMobileImmersion,
    toggleMobileLyrics, mobileLyricsOpen,
    artFocus, artRef, toggleArtFocus, exitArtFocus, full, canFull, toggleFull,
    textShown, toggleLyrics,
  };
}

function MobileTransportSection({
  track, info, phase, playing, pending, onWave, shuffle, smart, allowShuffle, repeat,
  canNext, canPrev, queueOpen, onToggleQueue,
}: {
  track: ListenTrack;
  info: ListenOut | null;
  phase: string;
  playing: boolean;
  pending: { dir?: 'prev' | 'next'; track: ListenTrack } | null;
  onWave: boolean;
  shuffle: boolean;
  smart: boolean;
  allowShuffle: boolean;
  repeat: 'off' | 'all' | 'one';
  canNext: boolean;
  canPrev: boolean;
  queueOpen: boolean;
  onToggleQueue: () => void;
}) {
  const eq = useEqualizer();
  return (
    <>
      <MobileTimeline />
      <div className="flex items-center justify-between px-4 pt-3">
        <IconButton
          icon={smart ? 'shuffleSmart' : 'shuffle'}
          label={!allowShuffle ? 'Перемешивание недоступно для этого списка' : smart ? 'Умное перемешивание включено' : shuffle ? 'Перемешивание включено' : 'Перемешать'}
          aria-pressed={shuffle && allowShuffle}
          disabled={!allowShuffle}
          onClick={cycleShuffle}
          className={shuffle && allowShuffle ? '!text-accent' : 'text-muted hover:text-fg'}
        />
        <span className="relative inline-flex items-center justify-center">
          <IconButton icon="prev" filled label={canPrev ? 'Предыдущий трек' : 'Сначала'} onClick={prev} size={30} className={cx('h-14 w-14', pending?.dir === 'prev' && '!text-accent')} />
          {pending?.dir === 'prev' && <span aria-hidden="true" className="hm-spin pointer-events-none absolute inset-1 rounded-full border-2 border-accent/25 border-t-accent" />}
        </span>
        <button type="button" onClick={toggle} aria-label={phase === 'error' ? 'Повторить' : playing ? 'Пауза' : 'Слушать'} className={playButtonClass('solid', 'h-16 w-16')}>
          {phase === 'error' ? <Icon name="refresh" size={28} stroke={2.4} /> : playing ? <Icon name="pause" size={28} stroke={3} /> : <Icon name="play" size={28} filled />}
        </button>
        <span className="relative inline-flex items-center justify-center">
          <IconButton icon="next" filled label="Следующий трек" onClick={() => void next()} disabled={!canNext} size={30} className={cx('h-14 w-14', pending?.dir === 'next' && '!text-accent')} />
          {pending?.dir === 'next' && <span aria-hidden="true" className="hm-spin pointer-events-none absolute inset-1 rounded-full border-2 border-accent/25 border-t-accent" />}
        </span>
        <IconButton
          icon={repeat === 'one' ? 'repeat1' : 'repeat'}
          label={repeat === 'off' ? 'Повтор выключен' : repeat === 'all' ? 'Повтор очереди' : 'Повтор трека'}
          disabled={onWave && repeat !== 'one'}
          onClick={cycleRepeat}
          className={repeat !== 'off' ? '!text-accent' : 'text-muted hover:text-fg'}
        />
      </div>
      {pending && (
        <p className="mt-1 flex items-center justify-center gap-1.5 truncate px-4 text-xs text-accent" role="status">
          <span className="hm-spin inline-block h-3 w-3 shrink-0 rounded-full border-[1.5px] border-accent/30 border-t-accent" />
          <span className="truncate">Загрузка: «{pending.track.title}»…</span>
        </p>
      )}
      <div className="flex items-center justify-between px-4 pt-2">
        {isUpload(track) ? <span /> : <TrackMenuButton track={menuTrackOf(track, info)} inPlayer />}
        <div className="flex items-center">
          {!isUpload(track) && (
            <IconButton icon="share" label="Поделиться" onClick={() => openShare({ title: track.title, artist: track.artist, ref: track.ref, nd_song_id: info?.nd_song_id ?? track.nd_song_id })} className="text-muted hover:text-fg" />
          )}
          {!IOS && (
            <IconButton
              icon="equalizer"
              label={eq.enabled ? `Эквалайзер: ${activeEqLabel(eq)}` : 'Эквалайзер'}
              aria-pressed={eq.enabled}
              onClick={openEqualizer}
              className={eq.enabled ? '!text-accent' : 'text-muted hover:text-fg'}
            />
          )}
          <PlaybackDevicesButton />
          <IconButton icon="queue" label={queueOpen ? 'Скрыть очередь' : 'Очередь'} aria-pressed={queueOpen} onClick={onToggleQueue} className={queueOpen ? '!text-accent' : 'text-muted hover:text-fg'} />
        </div>
      </div>
    </>
  );
}

function PlayerHeaderBar({
  desktop,
  context,
  page,
  vm,
}: {
  desktop: boolean;
  context: string;
  page: string;
  vm: ReturnType<typeof usePlayerViewModes>;
}) {
  return (
    <div className="grid h-14 shrink-0 grid-cols-[1fr_auto_1fr] items-center gap-1 px-2">
      <div className="flex items-center gap-1 justify-self-start">
        <IconButton icon="down" label="Свернуть" onClick={() => closePlayer('/home')} />
        {desktop && vm.canFull && (
          <IconButton icon={vm.full ? 'shrink' : 'expand'} label={vm.full ? 'Выйти из полноэкранного режима' : 'Во весь экран'} aria-pressed={vm.full} onClick={vm.toggleFull} className={vm.full ? '!text-accent' : 'text-muted hover:text-fg'} />
        )}
      </div>
      <div className="min-w-0 max-w-[min(60vw,28rem)] text-center">
        {desktop ? <PlayingFrom context={context} page={page} /> : <NoticeLine place="full" className="min-w-0 text-center text-sm"><PlayingFrom context={context} page={page} /></NoticeLine>}
      </div>
      <div className="flex items-center gap-0.5 justify-self-end">
        {!desktop && (
          <IconButton
            icon="lyrics"
            label={vm.mobileLyricsOpen ? 'Скрыть текст' : 'Текст песни'}
            aria-pressed={vm.mobileLyricsOpen}
            onClick={vm.toggleMobileLyrics}
            className={vm.mobileLyricsOpen ? '!text-accent' : 'text-muted hover:text-fg'}
          />
        )}
      </div>
    </div>
  );
}

function PlayerArtworkStage({
  desktop,
  wide,
  track,
  info,
  trackCtx,
  vm,
}: {
  desktop: boolean;
  wide: boolean;
  track: ListenTrack;
  info: ListenOut | null;
  trackCtx: ReturnType<typeof trackMenuProps> | Record<string, never>;
  vm: ReturnType<typeof usePlayerViewModes>;
}) {
  if (desktop) {
    return (
      <div className="pt-0">
        <button ref={vm.artRef} type="button" {...trackCtx} onMouseDown={(e) => e.preventDefault()} onClick={(e) => vm.toggleArtFocus(e.detail === 0)}
          aria-pressed={vm.artFocus} aria-label={vm.artFocus ? 'Вернуть текст и информацию о треке' : 'Увеличить обложку'}
          title={vm.artFocus ? 'Нажмите, чтобы вернуть текст и информацию' : 'Нажмите, чтобы увеличить обложку'}
          className="hm-art hm-art-trigger relative mx-auto aspect-square w-full overflow-hidden rounded-lg">
          <Cover src={track.cover_url || track.cover_small_url} alt={track.title} className="h-full w-full !rounded-none" />
        </button>
      </div>
    );
  }
  if (wide) {
    return (
      <div className="px-6 pt-2">
        <div {...trackCtx} className="hm-art relative mx-auto aspect-square w-full max-w-[22rem] overflow-hidden rounded-lg">
          <Cover src={track.cover_url || track.cover_small_url} alt={track.title} className="h-full w-full" />
        </div>
      </div>
    );
  }
  return (
    <MobileCoverThreePaneStage
      pane={vm.stagePane}
      onChangePane={vm.changeStagePane}
      immersion={vm.mobileImmersion}
      tags={<MobilePlayerTagsPane key={track.ref} track={track} info={info} />}
      cover={
        <button
          type="button"
          {...trackCtx}
          onClick={vm.toggleMobileImmersion}
          aria-pressed={vm.mobileImmersion}
          aria-label={vm.mobileImmersion ? 'Выйти из режима погружения' : 'Режим погружения'}
          className={cx(
            'hm-art hm-art-trigger relative mx-auto block aspect-square w-full overflow-hidden transition-[max-width,border-radius,box-shadow] duration-300',
            vm.mobileImmersion
              ? 'max-w-[min(90vw,26rem)] rounded-2xl shadow-[0_18px_42px_-16px_rgb(0_0_0_/_0.5),0_0_0_1px_rgb(255_255_255_/_0.08)]'
              : 'max-w-[22rem] rounded-lg',
          )}
        >
          <Cover src={track.cover_url || track.cover_small_url} alt={track.title} className="h-full w-full" />
        </button>
      }
      lyrics={<Lyrics refId={track.ref} songId={info?.nd_song_id ?? track.nd_song_id} showControls={false} />}
    />
  );
}

function MobileTrackSummaryRow({
  track,
  info,
  onWave,
  owned,
  dl,
  busy,
  onDownload,
  trackCtx,
}: {
  track: ListenTrack;
  info: ListenOut | null;
  onWave: boolean;
  owned: boolean;
  dl: 'queued' | 'done' | undefined;
  busy: boolean;
  onDownload: () => Promise<void>;
  trackCtx: ReturnType<typeof trackMenuProps> | Record<string, never>;
}) {
  return (
    <div className="flex items-center gap-2 px-6 pt-5">
      <div className="min-w-0 flex-1">
        <div {...trackCtx} data-menu-title className="min-w-0">
          <PlayingTitle track={track} info={info} mark className="block truncate text-xl font-bold" />
        </div>
        <div className="flex items-center gap-1.5 text-[15px] text-muted">
          <PlayingMarks track={track} onWave={onWave} size={16} />
          <span className="truncate"><PlayingArtists track={track} /></span>
        </div>
      </div>
      {owned || dl === 'done' ? null : dl ? (
        <span className="flex h-11 w-11 shrink-0 items-center justify-center text-info" title="Скачивается в библиотеку">
          <Spinner size={18} />
        </span>
      ) : (
        <IconButton icon="download" label="Скачать в библиотеку" onClick={() => void onDownload()} busy={busy} />
      )}
      {!isUpload(track) && (
        <SaveButton
          songId={info?.nd_song_id ?? track.nd_song_id}
          refId={track.ref}
          listKey={tagKey({ library_track_id: info?.track_id ?? track.library_track_id })}
          title={track.title}
          data={{ ...track }}
          size={26}
        />
      )}
    </div>
  );
}

/** The full player of the PWA in a plain browser (`/player`). */
export function PlayerPage() {
  const track = useListen((s) => s.track);
  const phase = useListen((s) => s.phase);
  const info = useListen((s) => s.info);
  const pending = useListen((s) => s.pending);
  const local = useListen((s) => s.local);
  const error = useListen((s) => s.error);
  const desktop = useDesktop();
  const wide = useWide();
  const shuffle = useListen((s) => s.shuffle);
  const smart = useListen((s) => s.smart);
  const repeat = useListen((s) => s.repeat);
  const queue = useListen((s) => s.queue);
  const hasManual = useListen((s) => s.manualQueue.length > 0);
  const index = useListen((s) => s.index);
  const context = useListen((s) => s.context);
  const allowShuffle = useListen((s) => listPolicy(s.listId, s.context).allowShuffle);
  const page = useListen((s) => s.page);
  const dl = useListen((s) => (s.track ? s.downloads.get(s.track.ref) : undefined));
  const canNext = useListen((s) => hasNext(s) || (s.repeat === 'all' && !s.context.startsWith('wave:')));
  const canPrev = useListen(hasPrev);
  const [busy, setBusy] = useState(false);

  const vm = usePlayerViewModes(desktop, wide);
  const immersionActive = vm.artFocus || vm.mobileImmersion;
  const focusLyrics = useTrackLyrics(immersionActive ? track?.ref : null, immersionActive ? (info?.nd_song_id ?? track?.nd_song_id) : null);
  const hasFocusLyric = immersionActive && !!focusLyrics?.lines?.length;
  const { translation: focusTranslation, prefs: focusTranslatePrefs } = useTrackTranslation(hasFocusLyric ? focusLyrics : null);
  const focusTranslatedLines = focusTranslation?.status === 'ready' ? focusTranslation.lines : null;
  const focusReplace = focusTranslatePrefs.mode === 'replace';
  const hasFocusSub = hasFocusLyric && !focusReplace && !!focusTranslatedLines?.some((x, i) => meaningfulTranslation((focusLyrics?.lines ?? [])[i]?.text, x));

  const panelRef = useRef<HTMLDivElement>(null);
  const side = vm.artFocus || (!wide && !desktop) ? null : vm.queueOpen ? 'queue' : vm.lyrics ? 'lyrics' : null;
  useEffect(() => {
    const panel = panelRef.current;
    if (desktop && panel && panel.getBoundingClientRect().top > window.innerHeight * 0.6) panel.scrollIntoView({ block: 'start' });
  }, [desktop, vm.queueOpen, vm.textShown]);

  const shownWaiting = useLasting(phase === 'resolving' || phase === 'loading');
  const cover = track?.cover_small_url || track?.cover_url;

  if (!track) {
    return (
      <div data-player-panel={hasManual ? 'queue' : undefined} className="pt-safe">
        <div className="flex min-h-14 items-center px-2"><IconButton icon="down" label="Свернуть" onClick={() => closePlayer('/home')} /></div>
        {hasManual ? (
          <div className="mx-auto max-w-xl px-5 pb-6">
            <h1 className="mb-3 text-xl font-bold">Очередь</h1>
            <QueueList queue={queue} index={index} onWave={false} shuffle={false} />
          </div>
        ) : <Empty icon="note" title="Сейчас ничего не играет" text="Выберите трек, альбом или «Мою волну»." />}
      </div>
    );
  }

  const onWave = context.startsWith('wave:');
  const playing = phase === 'playing' || phase === 'resolving' || phase === 'loading';
  const owned = info?.kind === 'library' || !!track.nd_song_id || !!track.file;
  const text = <Lyrics refId={track.ref} songId={info?.nd_song_id ?? track.nd_song_id} />;
  const trackCtx = !isUpload(track) ? trackMenuProps(menuTrackOf(track, info), undefined, true) : {};
  const details = <PlayerDetails track={track} info={info} phase={phase} error={error} waiting={shownWaiting} local={local} />;
  const exitIfSelf = vm.artFocus
    ? (e: React.MouseEvent) => { if (e.target === e.currentTarget) vm.exitArtFocus(false); }
    : vm.mobileImmersion
      ? (e: React.MouseEvent) => { if (e.target === e.currentTarget) vm.exitMobileImmersion(); }
      : undefined;

  return (
    <div
      data-player-panel={side ?? undefined}
      data-focus-lyric={hasFocusLyric ? (hasFocusSub ? 'translated' : '1') : undefined}
      data-mobile-immersion={vm.mobileImmersion ? '1' : undefined}
      className={cx('pt-safe relative isolate mx-auto flex min-h-dvh max-w-2xl flex-col pb-[calc(24px+env(safe-area-inset-bottom))]', desktop && 'hm-stage', vm.artFocus && 'hm-art-focus', side && 'hm-split lg:max-w-6xl')}
    >
      {!(vm.fullLyrics && !desktop) && <PlayerLight cover={cover} />}
      <PlayerHeaderBar desktop={desktop} context={context} page={page} vm={vm} />

      <div className={cx(desktop && 'hm-stage-body', vm.mobileImmersion && 'flex flex-1 flex-col justify-center', side && !desktop && 'grid grid-cols-[minmax(0,24rem)_minmax(0,1fr)] items-start gap-x-8 px-4')} onClick={exitIfSelf}>
        {side && (
          <div ref={panelRef} className={desktop ? 'hm-panel min-w-0' : 'sticky top-2 order-2 h-[calc(100dvh-5.5rem)] min-w-0'}>
            {side === 'queue' ? (
              <section aria-label="Очередь" className="flex h-full flex-col overflow-hidden rounded-2xl bg-surface">
                <div className="flex items-center gap-2 pl-4 pr-1 pt-1">
                  <h2 className="flex-1 text-lg font-bold">Очередь</h2>
                  <IconButton icon="x" label="Закрыть очередь" onClick={() => vm.setQueueOpen(false)} className="text-muted hover:text-fg" />
                </div>
                <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-3"><QueueList queue={queue} index={index} onWave={onWave} shuffle={shuffle} /></div>
              </section>
            ) : text}
          </div>
        )}
        <div className={cx(desktop ? 'hm-stage-col no-scrollbar' : 'contents')} onClick={exitIfSelf}>
          <div className={cx('hm-now min-w-0', vm.mobileImmersion && 'flex w-full flex-col items-center gap-4 pb-6')} onClick={exitIfSelf}>
            <PlayerArtworkStage desktop={desktop} wide={wide} track={track} info={info} trackCtx={trackCtx} vm={vm} />
            {hasFocusLyric && (
              <FocusKaraokeLine
                lines={focusLyrics!.lines!}
                offsetMs={focusLyrics!.offset_ms ?? 0}
                translations={focusTranslatedLines}
                replace={focusReplace}
                hasSub={hasFocusSub}
                onOpenLyrics={desktop ? vm.toggleLyrics : () => vm.setFullLyrics(true)}
              />
            )}
            {vm.mobileImmersion && (
              <div data-mobile-immersion-meta className="w-full max-w-sm px-6 text-center">
                <div className="truncate text-lg font-bold text-fg">{track.title}</div>
                <div className="truncate text-sm text-muted">{track.artist}</div>
              </div>
            )}
            {!desktop && !vm.mobileImmersion && (
              <>
                <MobileTrackSummaryRow
                  track={track}
                  info={info}
                  onWave={onWave}
                  owned={owned}
                  dl={dl}
                  busy={busy}
                  onDownload={async () => { setBusy(true); await downloadRef(track.ref); setBusy(false); }}
                  trackCtx={trackCtx}
                />
                <MobileTransportSection
                  track={track} info={info} phase={phase} playing={playing} pending={pending} onWave={onWave}
                  shuffle={shuffle} smart={smart} allowShuffle={allowShuffle} repeat={repeat}
                  canNext={canNext} canPrev={canPrev} queueOpen={vm.queueOpen} onToggleQueue={() => vm.setQueueOpen((v) => !v)}
                />
              </>
            )}
            {!vm.mobileImmersion && track.rec && (
              <div className="mx-6 mt-4 flex items-center gap-1 text-muted" role="group" aria-label="Рекомендация">
                <span className="min-w-0 flex-1 text-[13px] leading-tight">{track.rec.label}</span>
                <IconButton icon="plus" label={track.rec.liked ? 'В любимое' : 'Добавить в плейлист'} onClick={() => void addRec(track)} className="!text-accent" />
                <IconButton icon="minus" label="Не рекомендовать здесь" onClick={() => void hideRec(track)} className="text-muted" />
              </div>
            )}
            {!desktop && !vm.mobileImmersion && details}
          </div>
          {desktop && !vm.artFocus && <section className="hm-details min-w-0" aria-label="О треке">{details}</section>}
        </div>
      </div>

      <Sheet open={vm.queueOpen && !wide && !desktop} onClose={() => vm.setQueueOpen(false)} title="Очередь" footer={<QueueModes onWave={onWave} />}>
        <QueueList queue={queue} index={index} onWave={onWave} shuffle={shuffle} />
      </Sheet>
      {!desktop && vm.fullLyrics && (
        <MobileFullscreenLyrics
          track={track} trackCtx={trackCtx} cover={cover} songId={info?.nd_song_id ?? track.nd_song_id}
          playing={playing} phase={phase} canNext={canNext} canPrev={canPrev} pendingDir={pending?.dir}
          onClose={() => vm.setFullLyrics(false)}
        />
      )}
    </div>
  );
}

/** The head of the player: what is playing — «Играет из плейлиста · JAPAN», a link to that list. */
function PlayingFrom({ context, page }: { context: string; page: string }) {
  const id = context === 'playlist' ? /^\/playlist\/([^/]+)$/.exec(page)?.[1] : undefined;
  const { data } = usePlaylistIndex(!!id);
  const playlistId = id && decodeURIComponent(id);
  const name = playlistId ? data?.find((p) => p.id === playlistId)?.name : undefined;
  const title = context === 'playlist' ? name : context === 'liked' ? 'Любимое' : null;
  const to = context === 'liked' ? '/liked' : page;
  if (!title) return <div className="min-w-0 flex-1 text-center text-xs uppercase tracking-wide text-muted">{contextLabel(context)}</div>;
  const sameAsBackground = backgroundRoute()?.full === to;
  return (
    <div className="min-w-0 flex-1 text-center leading-tight">
      <div className="text-[11px] uppercase tracking-wide text-muted">{context === 'playlist' ? 'Играет из плейлиста' : 'Играет из'}</div>
      <Link to={to} onClick={sameAsBackground ? (e) => { e.preventDefault(); closePlayer(to); } : undefined} className="block truncate text-sm font-semibold hover:underline">{title}</Link>
    </div>
  );
}

function contextLabel(context: string): string {
  if (context.startsWith('wave:')) return 'Моя волна';
  if (context.startsWith('mix:')) return 'Микс дня';
  return ({ album: 'Альбом', artist: 'Исполнитель', playlist: 'Плейлист', liked: 'Любимое', search: 'Поиск', queue: 'Очередь' } as Record<string, string>)[context] ?? 'Сейчас играет';
}

function QueueModes({ onWave }: { onWave: boolean }) {
  const shuffle = useListen((s) => s.shuffle);
  const smart = useListen((s) => s.smart);
  const repeat = useListen((s) => s.repeat);
  const allowShuffle = useListen((s) => listPolicy(s.listId, s.context).allowShuffle);
  const btn = 'flex flex-1 flex-col items-center gap-1 rounded-xl bg-fg/5 py-2 text-xs font-medium transition active:scale-95 disabled:opacity-40';
  return (
    <div className="flex gap-2">
      <button type="button" onClick={cycleShuffle} disabled={!allowShuffle} aria-pressed={shuffle && allowShuffle} className={cx(btn, shuffle && allowShuffle ? 'text-accent' : 'text-muted')}>
        <Icon name={smart ? 'shuffleSmart' : 'shuffle'} size={20} />
        {smart ? 'Умное перемешивание' : 'Вперемешку'}
      </button>
      <button type="button" onClick={cycleRepeat} disabled={onWave && repeat !== 'one'} aria-pressed={repeat !== 'off'} className={cx(btn, repeat !== 'off' ? 'text-accent' : 'text-muted')}>
        <Icon name={repeat === 'one' ? 'repeat1' : 'repeat'} size={20} />
        {repeat === 'one' ? 'Повтор трека' : repeat === 'all' ? 'Повтор очереди' : 'Повтор'}
      </button>
    </div>
  );
}
