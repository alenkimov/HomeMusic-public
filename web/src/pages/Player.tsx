import { usePlaylistIndex } from '../lib/playlistQueries';
import { NoticeLine } from '../components/Notices';
import { useDesktop } from '../lib/desktop';
import { useDocumentVisible } from '../lib/visibility';
import { tagKey } from '../lib/tags';
import { PlayerDetails } from '../components/PlayerDetails';
import { PlayerLight } from '../components/PlayerLight';
import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react';
import { createPortal, flushSync } from 'react-dom';
import { useBackDismiss } from '../lib/backDismiss';
import { Icon } from '../components/Icon';
import { PlaybackDevicesButton } from '../components/PlaybackDevices';
import { Lyrics } from '../components/Lyrics';
import { InterludeDots, KaraokeWords } from '../components/LyricsKaraoke';
import { activeLine, breakAt, extrapolatedMs, isAfterLastLine, meaningfulTranslation, type LyricsLine } from '../lib/lyrics';
import { useTrackLyrics, useTrackTranslation } from '../lib/trackLyrics';
import { SaveButton } from '../components/PlaylistsButton';
import { TrackMenuButton, menuTrackOf } from '../components/TrackMenu';
import { trackMenuProps } from '../lib/trackMenu';
import { QueueList } from '../components/QueueList';
import { PlayingArtists, PlayingMarks, PlayingTitle } from '../components/NowPlaying';
import { Cover, Empty, IconButton, Sheet, Spinner, cx, playButtonClass } from '../components/ui';
import { fmtDuration } from '../lib/format';
import { useLasting } from '../lib/hooks';
import { lyricsAsked, queueAsked } from '../lib/playerQueue';
import { useSeek, useSeekAim } from '../lib/seek';
import { AimedLine } from '../components/SeekLine';
import { listenTopPull } from '../lib/topPull';
import { cycleRepeat, cycleShuffle, downloadRef, hasNext, hasPrev, next, prev, toggle, useListen } from '../lib/listen';
import { getListenState } from '../lib/listenState';
import { listPolicy } from '../lib/playbackModes';
import { isUpload, type ListenTrack } from '../lib/listenTrack';
import { Link, backgroundRoute, closePlayer } from '../lib/router';
import { openShare } from '../lib/shareTrack';
import { addRec, hideRec } from '../lib/smartShuffle';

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
    <div ref={sheet} role="dialog" aria-modal="true" aria-label="Плеер" className="fixed inset-0 z-[45] bg-bg">
      <div ref={scroller} className="no-scrollbar h-full overflow-y-auto overscroll-y-none">
        <PlayerPage />
      </div>
    </div>
  );
}

/** The full player of the PWA in a plain browser (`/player`, from a tap on the mini player): the big cover (or the
 * text in its place), ♥, seek, the controls; under them ⋯ on the left, «Поделиться» and the queue's button on the
 * right; below — «Участники»: who plays it, a tap away from their pages and their ♥. The queue is shown when asked
 * for: a sheet from below on a phone, the right column on a wide screen — the column of the text too: an open queue stands over
 * the text, which is back when the queue is closed. Desktop keeps the artwork and credits visible. */
export function PlayerPage() {
  const track = useListen((s) => s.track);
  const phase = useListen((s) => s.phase);
  const info = useListen((s) => s.info);
  const pending = useListen((s) => s.pending);
  const local = useListen((s) => s.local);
  const error = useListen((s) => s.error);
  const desktop = useDesktop();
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
  // asked for by the bar's lyrics button: open with the text, whatever was chosen last; else as it was left
  const [lyricsWanted] = useState(lyricsAsked);
  const [lyricsOn, setLyrics] = useState(() => {
    if (lyricsWanted) return true;
    try {
      const saved = localStorage.getItem('hm-player-lyrics');
      return saved == null ? desktop && !!WIDE?.matches : saved === '1';
    } catch {
      return false;
    }
  });
  const lyrics = lyricsOn;
  const wide = useWide();
  const [fullLyrics, setFullLyrics] = useState(false);
  const [queueOpen, setQueueOpen] = useState(() => queueAsked() && !lyricsWanted);
  const [artFocusOn, setArtFocusOn] = useState(false);
  const artFocus = desktop && artFocusOn;
  const artRef = useRef<HTMLButtonElement>(null);
  const focusLyrics = useTrackLyrics(artFocus ? track?.ref : null, artFocus ? (info?.nd_song_id ?? track?.nd_song_id) : null);
  const hasFocusLyric = artFocus && !!focusLyrics?.lines?.length;
  const { translation: focusTranslation, prefs: focusTranslatePrefs } = useTrackTranslation(hasFocusLyric ? focusLyrics : null);
  const focusTranslatedLines = focusTranslation?.status === 'ready' ? focusTranslation.lines : null;
  const focusReplace = focusTranslatePrefs.mode === 'replace';
  const focusRawLines = focusLyrics?.lines ?? [];
  const hasFocusSub = hasFocusLyric && !focusReplace && !!focusTranslatedLines?.some((x, i) => meaningfulTranslation(focusRawLines[i]?.text, x));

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
    if (!desktop) return;
    runArtTransition(() => setArtFocusOn((v) => !v), refocus);
  }, [desktop, runArtTransition]);

  const exitArtFocus = useCallback((refocus = false) => {
    if (!artFocusOn) return;
    runArtTransition(() => setArtFocusOn(false), refocus);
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
  // «Во весь экран» (a wide screen): the page takes the whole screen and keeps it awake. What is so is read from the
  // browser: the whole screen is also left by Esc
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
  // a wide screen has one column for the text and the queue: the queue, while open, stands over the text
  const textHidden = (desktop || wide) && queueOpen;
  const textShown = lyrics && !textHidden;
  const panelRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const panel = panelRef.current;
    if (!desktop || !panel) return;
    if (panel.getBoundingClientRect().top > window.innerHeight * .6) panel.scrollIntoView({ block: 'start' });
  }, [desktop, queueOpen, textShown]);
  const setLyricsState = useCallback((on: boolean) => {
    setLyrics(on);
    try {
      localStorage.setItem('hm-player-lyrics', on ? '1' : '0');
    } catch {
      /* the choice lives until the page is closed */
    }
  }, []);
  const toggleLyrics = useCallback(() => {
    if (artFocus) {
      runArtTransition(() => {
        setArtFocusOn(false);
        setQueueOpen(false);
        setLyrics(true);
      });
      try { localStorage.setItem('hm-player-lyrics', '1'); } catch { /* optional */ }
      return;
    }
    const on = !textShown; // under the queue the text is not seen: its button then asks for it, and the queue closes
    if (textHidden) setQueueOpen(false);
    setLyricsState(on);
  }, [artFocus, runArtTransition, textShown, textHidden, setLyricsState]);

  useEffect(() => {
    const queue = () => {
      if (artFocus) {
        runArtTransition(() => {
          setArtFocusOn(false);
          setQueueOpen(true);
        });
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

  const shownWaiting = useLasting(phase === 'resolving' || phase === 'loading'); // a wait one notices
  const cover = track?.cover_small_url || track?.cover_url;

  if (!track)
    return (
      <div data-player-panel={hasManual ? 'queue' : undefined} className="pt-safe">
        <div className="flex min-h-14 items-center px-2">
          <IconButton icon="down" label="Свернуть" onClick={() => closePlayer('/home')} />
        </div>
        {hasManual ? (
          <div className="mx-auto max-w-xl px-5 pb-6">
            <h1 className="mb-3 text-xl font-bold">Очередь</h1>
            <QueueList queue={queue} index={index} onWave={false} shuffle={false} />
          </div>
        ) : <Empty icon="note" title="Сейчас ничего не играет" text="Выберите трек, альбом или «Мою волну»." />}
      </div>
    );

  const onWave = context.startsWith('wave:');
  const waiting = phase === 'resolving' || phase === 'loading';
  const playing = phase === 'playing' || waiting;
  const owned = info?.kind === 'library' || !!track.nd_song_id || !!track.file;
  const download = async () => {
    setBusy(true);
    await downloadRef(track.ref);
    setBusy(false);
  };
  const side = artFocus || (!wide && !desktop) ? null : queueOpen ? 'queue' : lyrics ? 'lyrics' : null;
  const text = <Lyrics refId={track.ref} songId={info?.nd_song_id ?? track.nd_song_id} />;
  const trackCtx = !isUpload(track) ? trackMenuProps(menuTrackOf(track, info), undefined, true) : {};

  const downloadButton = owned || dl === 'done' ? null : dl ? (
    <span className="flex h-11 w-11 shrink-0 items-center justify-center text-info" title="Скачивается в библиотеку">
      <Spinner size={18} />
    </span>
  ) : (
    <IconButton icon="download" label="Скачать в библиотеку" onClick={download} busy={busy} />
  );
  const details = (
    <PlayerDetails
      track={track}
      info={info}
      phase={phase}
      error={error}
      waiting={shownWaiting}
      local={local}
    />
  );

  return (
    <div
      data-player-panel={side ?? undefined}
      data-focus-lyric={hasFocusLyric ? (hasFocusSub ? 'translated' : '1') : undefined}
      className={cx('pt-safe relative isolate mx-auto flex min-h-dvh max-w-2xl flex-col pb-[calc(24px+env(safe-area-inset-bottom))]', desktop && 'hm-stage', artFocus && 'hm-art-focus', side && 'hm-split lg:max-w-6xl')}
    >
      {/* the page's own light: paused under the opaque fullscreen lyrics overlay so Android WebView doesn't run 6 blur-3xl layers */}
      {!(fullLyrics && !desktop) && <PlayerLight cover={cover} />}
      <div className="grid h-14 shrink-0 grid-cols-[1fr_auto_1fr] items-center gap-1 px-2">
        <div className="flex items-center gap-1 justify-self-start">
          <IconButton icon="down" label="Свернуть" onClick={() => closePlayer('/home')} />
          {desktop && canFull && (
            <IconButton icon={full ? 'shrink' : 'expand'} label={full ? 'Выйти из полноэкранного режима' : 'Во весь экран'} aria-pressed={full} onClick={toggleFull} className={full ? '!text-accent' : 'text-muted hover:text-fg'} />
          )}
        </div>
        <div className="min-w-0 max-w-[min(60vw,28rem)] text-center">
          {desktop ? <PlayingFrom context={context} page={page} /> :
            <NoticeLine place="full" className="min-w-0 text-center text-sm">
              <PlayingFrom context={context} page={page} />
            </NoticeLine>}
        </div>
        <div className="flex items-center gap-0.5 justify-self-end">
          {!desktop && (
            <>
              <IconButton
                icon="expand"
                label="Текст во весь экран"
                aria-pressed={fullLyrics}
                onClick={() => setFullLyrics(true)}
                className={fullLyrics ? '!text-accent' : 'text-muted hover:text-fg'}
              />
              <IconButton
                icon="lyrics"
                label={textShown ? 'Скрыть текст' : 'Показать текст'}
                aria-pressed={textShown}
                onClick={toggleLyrics}
                className={textShown ? '!text-accent' : 'text-muted hover:text-fg'}
              />
            </>
          )}
        </div>
      </div>

      <div
        className={cx(desktop && 'hm-stage-body', side && !desktop && 'grid grid-cols-[minmax(0,24rem)_minmax(0,1fr)] items-start gap-x-8 px-4')}
        onClick={artFocus ? (e) => { if (e.target === e.currentTarget) exitArtFocus(false); } : undefined}
      >
        {side && (
          <div ref={panelRef} className={desktop ? 'hm-panel min-w-0' : 'sticky top-2 order-2 h-[calc(100dvh-5.5rem)] min-w-0'}>
            {side === 'queue' ? (
              <section aria-label="Очередь" className="flex h-full flex-col overflow-hidden rounded-2xl bg-surface">
                <div className="flex items-center gap-2 pl-4 pr-1 pt-1">
                  <h2 className="flex-1 text-lg font-bold">Очередь</h2>
                  <IconButton icon="x" label="Закрыть очередь" onClick={() => setQueueOpen(false)} className="text-muted hover:text-fg" />
                </div>
                <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-3">
                  <QueueList queue={queue} index={index} onWave={onWave} shuffle={shuffle} />
                </div>
              </section>
            ) : text}
          </div>
        )}
        <div
          className={cx(desktop ? 'hm-stage-col no-scrollbar' : 'contents')}
          onClick={artFocus ? (e) => { if (e.target === e.currentTarget) exitArtFocus(false); } : undefined}
        >
        <div
          className="hm-now min-w-0"
          onClick={artFocus ? (e) => { if (e.target === e.currentTarget) exitArtFocus(false); } : undefined}
        >
      {desktop ? (
        <div className="pt-0">
          <button
            ref={artRef}
            type="button"
            {...trackCtx}
            onMouseDown={(e) => e.preventDefault()}
            onClick={(e) => toggleArtFocus(e.detail === 0)}
            aria-pressed={artFocus}
            aria-label={artFocus ? 'Вернуть текст и информацию о треке' : 'Увеличить обложку'}
            title={artFocus ? 'Нажмите, чтобы вернуть текст и информацию' : 'Нажмите, чтобы увеличить обложку'}
            className="hm-art hm-art-trigger relative mx-auto aspect-square w-full overflow-hidden rounded-lg"
          >
            <Cover src={track.cover_url || track.cover_small_url} alt={track.title} className="h-full w-full !rounded-none" />
          </button>
        </div>
      ) : wide ? (
        <div className="px-6 pt-2">
          <div {...trackCtx} className="hm-art relative mx-auto aspect-square w-full max-w-[22rem] overflow-hidden rounded-lg">
            <Cover src={track.cover_url || track.cover_small_url} alt={track.title} className="h-full w-full" />
            <MobileCoverLyric refId={track.ref} songId={info?.nd_song_id ?? track.nd_song_id} paused={textShown || fullLyrics} hidden={textShown} />
          </div>
        </div>
      ) : (
        <MobileCoverLyricsStage
          lyricsOpen={lyrics}
          onChangeLyrics={setLyricsState}
          cover={(
            <div {...trackCtx} className="hm-art relative mx-auto aspect-square w-full max-w-[22rem] overflow-hidden rounded-lg">
              <Cover src={track.cover_url || track.cover_small_url} alt={track.title} className="h-full w-full" />
              <MobileCoverLyric refId={track.ref} songId={info?.nd_song_id ?? track.nd_song_id} paused={lyrics || fullLyrics} />
            </div>
          )}
          lyrics={<Lyrics refId={track.ref} songId={info?.nd_song_id ?? track.nd_song_id} showControls={false} />}
        />
      )}
      {hasFocusLyric && (
        <FocusKaraokeLine
          lines={focusLyrics!.lines!}
          offsetMs={focusLyrics!.offset_ms ?? 0}
          translations={focusTranslatedLines}
          replace={focusReplace}
          hasSub={hasFocusSub}
          onOpenLyrics={toggleLyrics}
        />
      )}

      {!desktop && (
      <div className="flex items-center gap-2 px-6 pt-6">
        <div className="min-w-0 flex-1">
          <div {...trackCtx} data-menu-title className="min-w-0"><PlayingTitle track={track} info={info} mark className="block truncate text-xl font-bold" /></div>
          <div className="flex items-center gap-1.5 text-[15px] text-muted">
            <PlayingMarks track={track} onWave={onWave} size={16} />
            {/* every credited artist opens their own page */}
            <span className="truncate"><PlayingArtists track={track} /></span>
          </div>
        </div>
        {/* a track that is not in the library yet can be downloaded into it; one that is needs no mark */}
        {downloadButton}
        {!isUpload(track) && <SaveButton songId={info?.nd_song_id ?? track.nd_song_id} refId={track.ref} listKey={tagKey({ library_track_id: info?.track_id ?? track.library_track_id })} title={track.title} data={{ ...track }} size={26} />}
      </div>
      )}

      {!desktop && <>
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
        <button
          type="button"
          onClick={toggle}
          aria-label={phase === 'error' ? 'Повторить' : playing ? 'Пауза' : 'Слушать'}
          className={playButtonClass('solid', 'h-16 w-16')}
        >
          {phase === 'error' ? (
            <Icon name="refresh" size={28} stroke={2.4} />
          ) : playing ? (
            <Icon name="pause" size={28} stroke={3} />
          ) : (
            <Icon name="play" size={28} filled />
          )}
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
          {!isUpload(track) && <IconButton icon="share" label="Поделиться" onClick={() => openShare({ title: track.title, artist: track.artist, ref: track.ref, nd_song_id: info?.nd_song_id ?? track.nd_song_id })} className="text-muted hover:text-fg" />}
          <PlaybackDevicesButton />
          <IconButton icon="queue" label={queueOpen ? 'Скрыть очередь' : 'Очередь'} aria-pressed={queueOpen} onClick={() => setQueueOpen((v) => !v)} className={queueOpen ? '!text-accent' : 'text-muted hover:text-fg'} />
        </div>
      </div>
      </>}
      {track.rec && (
        <div className="mx-6 mt-4 flex items-center gap-1 text-muted" role="group" aria-label="Рекомендация">
          <span className="min-w-0 flex-1 text-[13px] leading-tight">{track.rec.label}</span>
          <IconButton icon="plus" label={track.rec.liked ? 'В любимое' : 'Добавить в плейлист'} onClick={() => void addRec(track)} className="!text-accent" />
          <IconButton icon="minus" label="Не рекомендовать здесь" onClick={() => void hideRec(track)} className="text-muted" />
        </div>
      )}

      {!desktop && details}
        </div>
        {desktop && !artFocus && <section className="hm-details min-w-0" aria-label="О треке">{details}</section>}
        </div>
      </div>

      <Sheet open={queueOpen && !wide && !desktop} onClose={() => setQueueOpen(false)} title="Очередь" footer={<QueueModes onWave={onWave} />}>
        <QueueList queue={queue} index={index} onWave={onWave} shuffle={shuffle} />
      </Sheet>
      {!desktop && fullLyrics && (
        <MobileFullscreenLyrics
          track={track}
          cover={cover}
          songId={info?.nd_song_id ?? track.nd_song_id}
          playing={playing}
          phase={phase}
          canNext={canNext}
          canPrev={canPrev}
          pendingDir={pending?.dir}
          onClose={() => setFullLyrics(false)}
        />
      )}
    </div>
  );
}

const SWIPE_EDGE_PX = 24;

/**
 * Unified mobile cover/lyrics stage: the album cover dictates the exact intrinsic square height,
 * while inline lyrics sit in an absolute-inset sibling slide so toggling between them shifts the
 * lower player controls by 0px. Horizontal swipe smoothly slides between cover and lyrics.
 */
function MobileCoverLyricsStage({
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
  const stageRef = useRef<HTMLDivElement>(null);
  const [dx, setDx] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [peekLyrics, setPeekLyrics] = useState(lyricsOpen);
  const unmountTimer = useRef<number | undefined>(undefined);
  const swiped = useRef(false);

  useEffect(() => {
    window.clearTimeout(unmountTimer.current);
    if (lyricsOpen) {
      queueMicrotask(() => setPeekLyrics(true));
      return;
    }
    unmountTimer.current = window.setTimeout(() => setPeekLyrics(false), 320);
    return () => window.clearTimeout(unmountTimer.current);
  }, [lyricsOpen]);
  const drag = useRef<{
    x: number;
    y: number;
    lock: 'x' | 'y' | null;
    dx: number;
    lastX: number;
    lastTime: number;
    velocity: number;
    width: number;
  } | null>(null);

  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!e.isPrimary || (e.pointerType === 'mouse' && e.button !== 0)) return;
    if (e.clientX < SWIPE_EDGE_PX || e.clientX > window.innerWidth - SWIPE_EDGE_PX) return;
    const width = stageRef.current?.offsetWidth || window.innerWidth || 360;
    drag.current = {
      x: e.clientX,
      y: e.clientY,
      lock: null,
      dx: 0,
      lastX: e.clientX,
      lastTime: performance.now(),
      velocity: 0,
      width,
    };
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
        try {
          e.currentTarget.setPointerCapture(e.pointerId);
        } catch {
          /* pointer already ended */
        }
      }
    }
    if (d.lock !== 'x') return;
    const now = performance.now();
    const dt = now - d.lastTime;
    if (dt > 0) {
      const instant = (e.clientX - d.lastX) / dt;
      d.velocity = d.velocity * 0.4 + instant * 0.6;
      d.lastX = e.clientX;
      d.lastTime = now;
    }
    if (!lyricsOpen) {
      if (mx < 0) {
        if (!peekLyrics) setPeekLyrics(true);
        d.dx = Math.max(-d.width, mx);
      } else {
        // Gentle rubber-band feedback when pulling past the cover edge
        d.dx = Math.min(44, mx * 0.2);
      }
    } else {
      if (mx > 0) {
        d.dx = Math.min(d.width, mx);
      } else {
        d.dx = Math.max(-44, mx * 0.2);
      }
    }
    setDx(d.dx);
  };

  const finish = (commit: boolean) => {
    const d = drag.current;
    drag.current = null;
    if (!d || d.lock !== 'x') return;
    swiped.current = true;
    window.setTimeout(() => {
      swiped.current = false;
    }, 0);
    const threshold = Math.min(72, d.width * 0.22);
    let nextOpen = lyricsOpen;
    if (commit) {
      if (!lyricsOpen && (d.dx <= -threshold || (d.dx <= -24 && d.velocity <= -0.35))) {
        nextOpen = true;
      } else if (lyricsOpen && (d.dx >= threshold || (d.dx >= 24 && d.velocity >= 0.35))) {
        nextOpen = false;
      }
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
          transform: dx
            ? `translateX(calc(${lyricsOpen ? '-100%' : '0%'} + ${dx}px))`
            : lyricsOpen
              ? 'translateX(-100%)'
              : 'translateX(0%)',
        }}
      >
        <div className="w-full shrink-0 px-6" aria-hidden={lyricsOpen && !dragging} inert={lyricsOpen && !dragging}>
          {cover}
        </div>
        <div
          className="relative w-full shrink-0"
          aria-hidden={!lyricsOpen && !dragging}
          inert={!lyricsOpen && !dragging}
        >
          <div className="absolute inset-0 px-3">
            {mountLyrics ? lyrics : null}
          </div>
        </div>
      </div>
    </div>
  );
}

/** Live karaoke lyric line overlaid over the bottom of the mobile album cover during playback. */
function MobileCoverLyric({
  refId,
  songId,
  paused = false,
  hidden = false,
}: {
  refId: string;
  songId?: string | null;
  paused?: boolean;
  hidden?: boolean;
}) {
  const docVisible = useDocumentVisible();
  const text = useTrackLyrics(refId, songId);
  const lines = text?.lines;
  const hasTimed = Boolean(lines?.length);
  const { translation, prefs } = useTrackTranslation(hasTimed ? text : null);
  const position = useListen((s) => s.position);
  const playing = useListen((s) => s.phase === 'playing');
  const aim = useSeekAim();
  const aiming = aim !== null;

  const [ms, setMs] = useState(() => getListenState().position * 1000);
  const clock = useRef({ pos: position, at: 0 });
  const [prevPosition, setPrevPosition] = useState(position);

  if (prevPosition !== position) {
    setPrevPosition(position);
    setMs(position * 1000);
  }

  useEffect(() => {
    clock.current = { pos: position, at: performance.now() };
  }, [position, playing]);

  const wordy = text?.kind === 'word';
  useEffect(() => {
    if (!playing || !hasTimed || paused || hidden || !docVisible || aiming) return;
    let raf = 0;
    let last = 0;
    const tick = (now: number) => {
      if (now - last >= (wordy ? 33 : 100)) {
        last = now;
        const { pos, at } = clock.current;
        setMs(extrapolatedMs(pos, at, now));
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing, hasTimed, paused, hidden, docVisible, aiming, wordy]);

  if (hidden || !lines?.length) return null;

  const offsetMs = text?.offset_ms ?? 0;
  const atMs = (aiming ? aim * 1000 : ms) - offsetMs;
  const at = activeLine(lines, atMs);
  const pause = breakAt(lines, at, atMs);
  const outro = isAfterLastLine(lines, at, atMs);
  const line = at >= 0 ? lines[at] : null;
  const tl = translation?.status === 'ready' ? translation.lines : null;
  const trans = at >= 0 ? meaningfulTranslation(line?.text, tl?.[at]) : null;
  const replace = prefs.mode === 'replace';
  const showTrans = Boolean(!replace && trans && line);
  const wait = pause ? pause.left : at < 0 ? lines[0].t - atMs : 0;

  // During normal playback, let the artwork breathe cleanly during intros, breaks, and long outros.
  const visible = aiming || Boolean(line && !pause && !outro);

  return (
    <div
      aria-hidden="true"
      className={cx(
        'pointer-events-none absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/92 via-black/68 to-transparent px-4 pb-3 pt-14 text-center transition-opacity duration-200',
        visible ? 'opacity-100' : 'opacity-0',
      )}
    >
      {aiming && (
        <div className="mb-0.5 text-[11px] font-medium tabular-nums text-accent/80">
          {fmtDuration(aim) || '0:00'}
        </div>
      )}
      <div
        className={cx(
          'line-clamp-2 text-[15px] font-semibold leading-snug',
          aiming ? 'text-accent' : 'text-white',
        )}
      >
        {aiming ? (
          pause || !line ? (
            <span className="font-normal text-accent/85">
              ♪ {pause ? 'проигрыш' : 'вступление'}{wait >= 1000 ? `, до текста ${Math.ceil(wait / 1000)} с` : ''}
            </span>
          ) : replace && trans ? (
            trans
          ) : line.words?.length ? (
            <AimedLine line={line} ms={atMs} dim="text-accent/45" bright="text-accent" />
          ) : (
            line.text || '♪'
          )
        ) : line && !pause ? (
          replace && trans ? (
            trans
          ) : line.words?.length ? (
            <KaraokeWords line={line} ms={atMs} glow={false} />
          ) : (
            line.text || '♪'
          )
        ) : (
          '\u00a0'
        )}
      </div>
      {showTrans && !pause && line && (
        <div
          className={cx(
            'mt-0.5 line-clamp-2 text-[12.5px] font-medium leading-snug',
            aiming ? 'text-accent/70' : 'text-white/75',
          )}
        >
          {trans}
        </div>
      )}
    </div>
  );
}

/** Dedicated fullscreen lyrics screen on mobile with lyrics controls (source, offset, translation, look) and compact playback bar. */
function MobileFullscreenLyrics({
  track,
  cover,
  songId,
  playing,
  phase,
  canNext,
  canPrev,
  pendingDir,
  onClose,
}: {
  track: ListenTrack;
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
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Текст песни во весь экран"
      data-scroll-lock
      className="hm-fs-lyrics fixed inset-0 z-[48] overflow-hidden overscroll-contain bg-bg"
    >
      <div className="pt-safe pb-safe relative isolate flex h-full flex-col">
        <PlayerLight cover={cover} />
        <header className="flex h-14 shrink-0 items-center gap-3 px-4">
          <Cover src={track.cover_small_url || track.cover_url} size={38} alt="" />
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm font-bold text-fg">{track.title}</div>
            <div className="truncate text-xs text-muted">{track.artist}</div>
          </div>
          <IconButton icon="shrink" label="Свернуть текст" onClick={onClose} className="text-muted hover:text-fg" />
        </header>

        <div className="min-h-0 flex-1 px-2">
          <Lyrics refId={track.ref} songId={songId} showControls />
        </div>

        <footer className="shrink-0 px-2 pb-2 pt-1">
          <MobileTimeline compact />
          <div className="flex items-center justify-center gap-6 pt-1">
            <span className="relative inline-flex items-center justify-center">
              <IconButton icon="prev" filled label={canPrev ? 'Предыдущий трек' : 'Сначала'} onClick={prev} size={24} className={cx('h-11 w-11', pendingDir === 'prev' && '!text-accent')} />
              {pendingDir === 'prev' && <span aria-hidden="true" className="hm-spin pointer-events-none absolute inset-0.5 rounded-full border-2 border-accent/25 border-t-accent" />}
            </span>
            <button
              type="button"
              onClick={toggle}
              aria-label={phase === 'error' ? 'Повторить' : playing ? 'Пауза' : 'Слушать'}
              className={playButtonClass('solid', 'h-12 w-12')}
            >
              {phase === 'error' ? (
                <Icon name="refresh" size={22} stroke={2.4} />
              ) : playing ? (
                <Icon name="pause" size={22} stroke={3} />
              ) : (
                <Icon name="play" size={22} filled />
              )}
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
function FocusKaraokeLine({
  lines,
  offsetMs,
  translations,
  replace,
  hasSub,
  onOpenLyrics,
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
  const seekAim = useSeekAim();
  const [ms, setMs] = useState(() => getListenState().position * 1000);
  const clock = useRef({ pos: position, at: 0 });
  const [prevPosition, setPrevPosition] = useState(position);

  if (prevPosition !== position) {
    setPrevPosition(position);
    setMs(position * 1000);
  }

  useEffect(() => {
    clock.current = { pos: position, at: performance.now() };
  }, [position, playing]);

  useEffect(() => {
    if (!playing) return;
    let raf = 0;
    const tick = (now: number) => {
      const { pos, at } = clock.current;
      setMs(extrapolatedMs(pos, at, now));
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing]);

  const aiming = seekAim !== null;
  const atMs = (aiming ? seekAim * 1000 : ms) - offsetMs;
  const at = activeLine(lines, atMs);
  const pause = breakAt(lines, at, atMs);
  const outro = isAfterLastLine(lines, at, atMs);
  const line = at >= 0 ? lines[at] : null;
  const trans = at >= 0 ? meaningfulTranslation(line?.text, translations?.[at]) : null;
  const introLeft = at < 0 && lines[0].t > atMs ? lines[0].t - atMs : 0;
  const wait = pause ? pause.left : introLeft;

  const mainLine = aiming ? (
    pause || !line ? (
      <span className="block max-w-full truncate px-4 font-medium text-accent/80">
        ♪ {pause ? 'проигрыш' : 'вступление'}{wait >= 1000 ? `, до текста ${Math.ceil(wait / 1000)} с` : ''}
      </span>
    ) : replace && trans ? (
      <span className="block max-w-full truncate px-4 text-accent">{trans}</span>
    ) : line.words?.length ? (
      <span className="block max-w-full truncate px-4 text-accent">
        <AimedLine line={line} ms={atMs} dim="text-accent/45" bright="text-accent" />
      </span>
    ) : (
      <span className="block max-w-full truncate px-4 text-accent">{line.text || '\u00a0'}</span>
    )
  ) : pause ? (
    <InterludeDots left={pause.left} total={pause.total} />
  ) : outro ? (
    <span className="truncate text-fg/35">&nbsp;</span>
  ) : !line ? (
    introLeft >= 1000 ? (
      <InterludeDots left={introLeft} total={Math.max(introLeft, lines[0].t)} />
    ) : (
      <span className="truncate text-fg/35">&nbsp;</span>
    )
  ) : replace && trans ? (
    <span className="block max-w-full truncate px-4 text-fg/95">{trans}</span>
  ) : line.words?.length ? (
    <span className="block max-w-full truncate px-5 py-4 -my-4">
      <KaraokeWords line={line} ms={atMs} />
    </span>
  ) : (
    <span className="block max-w-full truncate px-4 text-fg/95">{line.text || '\u00a0'}</span>
  );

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
        <span className={cx('mt-0.5 block max-w-full truncate px-4 text-[0.68em] font-semibold leading-snug tracking-normal', aiming ? 'text-accent/70' : 'text-fg/60')}>
          {trans || '\u00a0'}
        </span>
      )}
    </button>
  );
}

function MobileTimeline({ compact = false }: { compact?: boolean }) {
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

/** The head of the player: what is playing — «Играет из плейлиста · JAPAN», a link to that list. */
function PlayingFrom({ context, page }: { context: string; page: string }) {
  const id = context === 'playlist' ? /^\/playlist\/([^/]+)$/.exec(page)?.[1] : undefined;
  const { data } = usePlaylistIndex(!!id);
  const playlistId = id && decodeURIComponent(id);
  const name = playlistId ? data?.find((p) => p.id === playlistId)?.name : undefined;
  const title = context === 'playlist' ? name : context === 'liked' ? 'Любимое' : null;
  const to = context === 'liked' ? '/liked' : page;
  if (!title)
    return <div className="min-w-0 flex-1 text-center text-xs uppercase tracking-wide text-muted">{contextLabel(context)}</div>;
  const sameAsBackground = backgroundRoute()?.full === to;
  return (
    <div className="min-w-0 flex-1 text-center leading-tight">
      <div className="text-[11px] uppercase tracking-wide text-muted">{context === 'playlist' ? 'Играет из плейлиста' : 'Играет из'}</div>
      <Link
        to={to}
        onClick={sameAsBackground ? (e) => { e.preventDefault(); closePlayer(to); } : undefined}
        className="block truncate text-sm font-semibold hover:underline"
      >
        {title}
      </Link>
    </div>
  );
}

function contextLabel(context: string): string {
  if (context.startsWith('wave:')) return 'Моя волна';
  if (context.startsWith('mix:')) return 'Микс дня';
  return (
    { album: 'Альбом', artist: 'Исполнитель', playlist: 'Плейлист', liked: 'Любимое', search: 'Поиск', queue: 'Очередь' } as Record<string, string>
  )[context] ?? 'Сейчас играет';
}

/** «Вперемешку» and «Повтор» at the foot of a phone's queue: the same switches as by the controls — here the new
 * order is seen at once. */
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
