import { NoticeLine } from './Notices';
import { PlayingArtists, PlayingMarks, PlayingTitle } from './NowPlaying';
import { askForLyrics, askForQueue } from '../lib/playerQueue';
import { openTagsSheet, tagKey } from '../lib/tags';
import { useEffect, useRef, useState, useId, type CSSProperties } from 'react';
import { fmtDuration } from '../lib/format';
import { cycleRepeat, cycleShuffle, getListenState, hasNext, hasPrev, next, prev, previewStep, restartsFirst, setVolume, toggle, useListen } from '../lib/listen';
import { listPolicy } from '../lib/playbackModes';
import { isUpload } from '../lib/listenTrack';
import { useSeek } from '../lib/seek';
import { Link } from '../lib/router';
import { openShare, prefetchTrackLinks } from '../lib/shareTrack';
import { PlayLine } from './FileInfo';
import { PlaybackDevicesButton } from './PlaybackDevices';
import { filePickerTarget, openFindFile } from '../lib/findFile';
import { Icon } from './Icon';
import { SaveButton } from './PlaylistsButton';
import { DockLyric, SeekLine } from './SeekLine';
import { TrackMenuButton, menuTrackOf, type MenuTrack } from './TrackMenu';
import { trackMenuAt } from '../lib/trackMenu';
import { Button, Cover, IconButton, Marquee, cx, iconButtonClass, playButtonClass } from './ui';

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
  const shuffle = useListen((s) => s.shuffle);
  const smart = useListen((s) => s.smart);
  const repeat = useListen((s) => s.repeat);
  const onWave = useListen((s) => s.context.startsWith('wave:'));
  const allowShuffle = useListen((s) => listPolicy(s.listId, s.context).allowShuffle);
  const canNext = useListen((s) => hasNext(s) || (s.repeat === 'all' && !s.context.startsWith('wave:')));
  const hasManual = useListen((s) => s.manualQueue.length > 0);
  const canPrev = useListen(hasPrev);
  const volumeControl = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const control = volumeControl.current;
    if (!control) return;
    const adjust = (event: WheelEvent) => {
      if (!event.deltaY || event.ctrlKey) return;
      event.preventDefault();
      const percent = Math.round(getListenState().volume * 100);
      setVolume((percent - Math.sign(event.deltaY) * 5) / 100);
    };
    control.addEventListener('wheel', adjust, { passive: false });
    return () => control.removeEventListener('wheel', adjust);
  }, []);

  const waiting = phase === 'resolving' || phase === 'loading';
  const playing = phase === 'playing' || waiting;

  // what the menu of the track gets: the same whether it is opened here or from a row (`components/TrackMenu.tsx`)
  const menuTrack: MenuTrack | null = track && !isUpload(track) ? menuTrackOf(track, info) : null;
  const trackTags = track ? tagKey({ library_track_id: info?.track_id ?? track.library_track_id }) : null;
  return (
    <div data-empty={!track || undefined} className="hm-dock pb-safe fixed inset-x-0 bottom-0 z-40 bg-bg" role="region" aria-label="Плеер">
      <div className="grid h-(--tabbar-h) items-center gap-4 px-4">
        <div className="hm-dock-track flex min-w-0 items-center gap-1" onContextMenu={menuTrack ? trackMenuAt(menuTrack, undefined, true) : undefined}>
          {track ? (
            <>
              <Link to="/player" title="Открыть плеер" className="shrink-0">
                <Cover src={track.cover_small_url || track.cover_url} size={52} alt="" />
              </Link>
              {/* the name leads to the album, each artist to their page; a long line runs under the mouse (`Marquee`) */}
              <span className="ml-2 min-w-0 flex-1">
                <Marquee className="text-sm font-medium leading-5">
                  <PlayingTitle track={track} info={info} mark />
                </Marquee>
                <span className="flex items-center gap-1.5 text-xs text-muted">
                  <PlayingMarks track={track} onWave={onWave} size={13} />
                  {/* the artists, always: what the player is doing is said by the line under them */}
                  <Marquee>
                    <PlayingArtists track={track} />
                  </Marquee>
                </span>
                {/* the file's line: what plays — its source's mark, what it is, its bitrate — or what the player is
                    doing about it */}
                <NoticeLine place="dock" className="block text-xs leading-4">
                  {pending ? (
                    <span className="block truncate text-[11px] leading-4 text-accent" role="status" title={`Загрузка: «${pending.track.title}»`}>
                      <span className="hm-spin mr-1.5 inline-block h-2.5 w-2.5 rounded-full border-[1.5px] border-accent/30 border-t-accent align-[-0.1em]" />
                      Загрузка: «{pending.track.title}»…
                    </span>
                  ) : (
                    <PlayLine phase={phase} info={info} error={error} file={track.file} className="block truncate text-[11px] leading-4 text-dim" />
                  )}
                </NoticeLine>
              </span>
              <ChoosePlaybackFile compact />
              {!isUpload(track) && <SaveButton songId={info?.nd_song_id ?? track.nd_song_id} refId={track.ref} listKey={tagKey({ library_track_id: info?.track_id ?? track.library_track_id })} title={track.title} data={{ ...track }} className="ml-1 !w-9" />}
            </>
          ) : (
            <NoticeLine place="idle" className="min-w-0 flex-1 text-sm"><span className="block truncate text-muted">Ничего не играет</span></NoticeLine>
          )}
        </div>

        <div className="hm-dock-controls flex min-w-0 flex-col items-center gap-0.5">
          <div className="flex items-center gap-1">
            <IconButton
              icon={smart ? 'shuffleSmart' : 'shuffle'}
              size={18}
              label={!allowShuffle ? 'Перемешивание недоступно для этого списка' : smart ? 'Умное перемешивание включено' : shuffle ? 'Перемешивание включено' : 'Перемешать'}
              aria-pressed={shuffle && allowShuffle}
              disabled={!track || !allowShuffle}
              onClick={cycleShuffle}
              className={cx('!h-9 !w-9', shuffle && allowShuffle ? '!text-accent' : 'text-muted hover:text-fg')}
            />
            <StepButton direction="prev" label={canPrev ? 'Предыдущий трек' : 'Сначала'} disabled={!track} pending={pending?.dir === 'prev'} />
            <button
              type="button"
              onClick={toggle}
              disabled={!track}
              aria-label={phase === 'error' ? 'Повторить' : playing ? 'Пауза' : 'Слушать'}
              className={playButtonClass('solid', 'mx-1 h-9 w-9')}
            >
              {phase === 'error' ? <Icon name="refresh" size={18} stroke={2.4} /> : playing ? <Icon name="pause" size={18} stroke={3} /> : <Icon name="play" size={18} filled />}
            </button>
            <StepButton direction="next" label="Следующий трек" disabled={!track || !canNext} pending={pending?.dir === 'next'} />
            <IconButton
              icon={repeat === 'one' ? 'repeat1' : 'repeat'}
              size={18}
              label={repeat === 'off' ? 'Повтор выключен' : repeat === 'all' ? 'Повтор очереди' : 'Повтор трека'}
              disabled={!track || (onWave && repeat !== 'one')}
              onClick={cycleRepeat}
              className={cx('!h-9 !w-9', repeat !== 'off' ? '!text-accent' : 'text-muted hover:text-fg')}
            />
          </div>
          <DockSeek />
        </div>

        <div className="hm-dock-tools flex min-w-0 items-center justify-end gap-1">
          {/* the buttons stand close: a narrower place each, no gap between them */}
          <div className="hm-dock-actions flex items-center [&_button]:!w-8 [&>a]:!w-8">
          {track && !isUpload(track) && <TrackMenuButton track={menuTrack!} className="!h-9 !w-9" inPlayer />}
          {track && !isUpload(track) && (
            <IconButton
              icon="share"
              size={18}
              label="Поделиться"
              onPointerEnter={() => prefetchTrackLinks({ ref: track.ref, nd_song_id: info?.nd_song_id ?? track.nd_song_id })}
              onClick={() => openShare({ title: track.title, artist: track.artist, ref: track.ref, nd_song_id: info?.nd_song_id ?? track.nd_song_id })}
              className="!h-9 !w-9 text-muted hover:text-fg"
            />
          )}
          {/* the tags of the track: its own mark here, not a line of ⋯ (a track the library has not got has none) */}
          {track && !isUpload(track) && (
            <IconButton
              icon="tag"
              size={18}
              label={trackTags ? 'Теги' : 'Теги появятся, когда трек будет в библиотеке'}
              disabled={!trackTags}
              onClick={() => trackTags && openTagsSheet([trackTags], track.title)}
              className="!h-9 !w-9 text-muted hover:text-fg"
            />
          )}
          <PlaybackDevicesButton />
          {/* the full player, opened with the text of the song */}
          {track && <Link to="/player" onClick={(e) => { if (location.hash === '#/player') { e.preventDefault(); window.dispatchEvent(new Event('hm:lyrics')); } else askForLyrics(); }} data-panel="lyrics" title="Текст песни" aria-label="Текст песни" className={iconButtonClass('!h-9 !w-9 text-muted hover:text-fg')}>
            <Icon name="lyrics" size={19} />
          </Link>}
          {(track || hasManual) && <Link to="/player" onClick={(e) => { if (location.hash === '#/player') { e.preventDefault(); window.dispatchEvent(new Event('hm:queue')); } else askForQueue(); }} data-panel="queue" title="Очередь" aria-label="Очередь" className={iconButtonClass('!h-9 !w-9 text-muted hover:text-fg')}>
            <Icon name="queue" size={20} />
          </Link>}
          </div>
          <div ref={volumeControl} className="-mx-1 flex h-11 min-w-0 items-center gap-1 px-2">
            <Icon name="volume" size={18} className="shrink-0 text-muted" />
            <input
              type="range"
              className="hm-dock-volume hm-range w-28 min-w-0"
              aria-label="Громкость"
              aria-valuetext={`${Math.round(volume * 100)}%`}
              min={0}
              max={100}
              step={1}
              value={Math.round(volume * 100)}
              style={{ '--p': `${volume * 100}%` } as CSSProperties}
              onChange={(e) => setVolume(Number(e.target.value) / 100)}
            />
          </div>
        </div>
      </div>
    </div>
  );
}


// Keep playback ticks and pointer scrubbing local to the timeline.
function StepButton({ direction, label, disabled, pending }: {
  direction: 'prev' | 'next'; label: string; disabled: boolean; pending: boolean;
}) {
  const id = useId();
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  const show = !disabled && (hover || focus);
  return (
    <span className="relative inline-flex items-center justify-center">
      <button type="button" aria-label={label} aria-describedby={show ? id : undefined} disabled={disabled}
        onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}
        onFocus={(e) => setFocus(e.currentTarget.matches(':focus-visible'))} onBlur={() => setFocus(false)}
        onKeyDown={(e) => { if (e.key === 'Escape') { setFocus(false); setHover(false); } }}
        onClick={() => direction === 'prev' ? prev() : void next()}
        className={iconButtonClass(cx('!h-9 !w-9', pending ? '!text-accent' : 'text-muted hover:text-fg'))}>
        <Icon name={direction} filled size={20} />
      </button>
      {pending && <span aria-hidden className="hm-spin pointer-events-none absolute inset-0.5 rounded-full border-2 border-accent/25 border-t-accent" />}
      {show && <StepPreview direction={direction} id={id} />}
    </span>
  );
}

function StepPreview({ direction, id }: { direction: 'prev' | 'next'; id: string }) {
  const track = useListen(() => previewStep(direction));
  const restart = useListen(() => direction === 'prev' && restartsFirst());
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const align = () => {
      const node = ref.current;
      if (!node?.parentElement) return;
      const rect = node.parentElement.getBoundingClientRect();
      const center = rect.left + rect.width / 2;
      const edge = node.offsetWidth / 2 + 8;
      node.style.marginLeft = (Math.min(window.innerWidth - edge, Math.max(edge, center)) - center) + 'px';
    };
    align();
    window.addEventListener('resize', align);
    return () => window.removeEventListener('resize', align);
  }, [track]);
  if (!track && direction === 'next') return null;
  return (
    <span ref={ref} id={id} role="tooltip" className="pointer-events-none absolute bottom-full left-1/2 z-10 mb-2 flex w-max max-w-[min(22rem,90vw)] -translate-x-1/2 items-center gap-2 rounded-lg bg-raised p-1.5 pr-3 text-[13px] text-fg shadow-lg">
      {track ? <>
        <Cover size={28} src={track.cover_small_url || track.cover_url} alt="" />
        <span className="min-w-0">
          <span className="block truncate font-semibold">{track.title}<span className="font-normal text-muted"> · {track.artist}</span></span>
          {restart && <span className="block text-xs text-muted">Нажмите дважды для перехода</span>}
        </span>
      </> : 'С начала трека'}
    </span>
  );
}

function DockSeek() {
  const track = useListen((s) => s.track);
  const info = useListen((s) => s.info);
  const phase = useListen((s) => s.phase);
  const position = useListen((s) => s.position);
  const duration = useListen((s) => s.duration);
  const { shownPos, aim, aimPct, range } = useSeek(position, duration);
  return (
    <>
      <SeekLine aim={aim} refId={track?.ref} songId={info?.nd_song_id ?? track?.nd_song_id} className="absolute bottom-full left-1/2 mb-3 w-[min(90vw,40rem)] -translate-x-1/2" />
      <div className="flex w-full flex-col items-center">
        <DockLyric refId={track?.ref} songId={info?.nd_song_id ?? track?.nd_song_id} position={position} playing={phase === 'playing'} hidden={aim !== null} />
        <div className="flex w-full items-center gap-2 text-[11px] tabular-nums text-muted">
          <span className="w-9 shrink-0 text-right">{track ? fmtDuration(shownPos) || '0:00' : ''}</span>
          <span className="relative flex min-w-0 flex-1">
            <input {...range} className="hm-range min-w-0 flex-1" disabled={!track || !duration || phase === 'resolving' || phase === 'error'} />
            {/* the time aimed at goes with the handle (the eye is there anyway); the line of the text stands still, above */}
            {aim !== null && (
              <span className="pointer-events-none absolute bottom-full mb-0.5 -translate-x-1/2 rounded bg-fg px-1.5 py-px text-bg" style={{ left: `calc(6px + (100% - 12px) * ${aimPct / 100})` }}>
                {fmtDuration(aim) || '0:00'}
              </span>
            )}
          </span>
          <span className="w-9 shrink-0">{track ? fmtDuration(duration) || '–:––' : ''}</span>
        </div>
      </div>
    </>
  );
}
