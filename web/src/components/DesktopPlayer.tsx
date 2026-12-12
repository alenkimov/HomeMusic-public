import { useInlineNotice } from '../lib/ui';
import { PlayingArtists, PlayingMarks, PlayingTitle } from './NowPlaying';
import { askForLyrics, askForQueue } from '../lib/playerQueue';
import { openTagsSheet, tagKey } from '../lib/tags';
import { useEffect, useRef, type CSSProperties } from 'react';
import { fmtDuration } from '../lib/format';
import { cycleRepeat, cycleShuffle, getListenState, hasNext, hasPrev, next, prev, setVolume, toggle, useListen } from '../lib/listen';
import { listPolicy } from '../lib/playbackModes';
import { isUpload } from '../lib/listenTrack';
import { useSeek } from '../lib/seek';
import { Link } from '../lib/router';
import { openShare, prefetchTrackLinks } from '../lib/shareTrack';
import { PlayLine } from './FileInfo';
import { PlaybackDevicesButton } from './PlaybackDevices';
import { ChoosePlaybackFile } from './FindFile';
import { Icon } from './Icon';
import { SaveButton } from './PlaylistsButton';
import { SeekLine } from './SeekLine';
import { TrackMenuButton, menuTrackOf, type MenuTrack } from './TrackMenu';
import { trackMenuAt } from '../lib/trackMenu';
import { Cover, IconButton, Marquee, cx } from './ui';

/** The player of a computer: a bar along the bottom of the window (where a phone has its tab bar), always there —
 * empty and inactive until something plays. On the left the track (a click opens the full player with the queue)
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

  const notice = useInlineNotice();
  const waiting = phase === 'resolving' || phase === 'loading';
  const playing = phase === 'playing' || waiting;

  // what the menu of the track gets: the same whether it is opened here or from a row (`components/TrackMenu.tsx`)
  const menuTrack: MenuTrack | null = track && !isUpload(track) ? menuTrackOf(track, info) : null;
  const trackTags = track ? tagKey({ library_track_id: info?.track_id ?? track.library_track_id }) : null;
  return (
    <div className="hm-dock pb-safe fixed inset-x-0 bottom-0 z-40 bg-bg" role="region" aria-label="Плеер">
      <div className="grid h-(--tabbar-h) items-center gap-4 px-4">
        <div className="hm-dock-track flex min-w-0 items-center gap-1" onContextMenu={menuTrack ? trackMenuAt(menuTrack, undefined, true) : undefined}>
          {track ? (
            <>
              <Link to="/player" title="Открыть плеер и очередь" className="shrink-0">
                <Cover src={track.cover_small_url || track.cover_url} size={52} alt="" />
              </Link>
              {/* the name leads to the album, each artist to their page; a long line runs under the mouse (`Marquee`) */}
              <span className="ml-2 min-w-0">
                <Marquee className="text-sm font-medium leading-5">
                  <PlayingTitle track={track} info={info} mark />
                </Marquee>
                <span className={cx('flex items-center gap-1.5 text-xs text-muted', (notice || pending || waiting || phase === 'error') && 'hm-dock-secondary')}>
                  <PlayingMarks track={track} onWave={onWave} size={13} />
                  {/* the artists, always: what the player is doing is said by the line under them */}
                  <Marquee>
                    <PlayingArtists track={track} />
                  </Marquee>
                </span>
                {/* the file's line: what plays — its source's mark, what it is, its bitrate — or what the player is
                    doing about it */}
                {notice ? (
                  <span role="status" title={notice} className="block truncate text-xs leading-4 text-accent">{notice}</span>
                ) : pending ? (
                  <span className="block truncate text-[11px] leading-4 text-accent" role="status" title={`Загрузка: «${pending.track.title}»`}>
                    <span className="hm-spin mr-1.5 inline-block h-2.5 w-2.5 rounded-full border-[1.5px] border-accent/30 border-t-accent align-[-0.1em]" />
                    Загрузка: «{pending.track.title}»…
                  </span>
                ) : (
                  <PlayLine phase={phase} info={info} error={error} file={track.file} className={cx('block truncate text-[11px] leading-4 text-dim', !waiting && phase !== 'error' && 'hm-dock-secondary')} />
                )}
              </span>
              <ChoosePlaybackFile compact />
              {!isUpload(track) && <SaveButton songId={info?.nd_song_id ?? track.nd_song_id} refId={track.ref} listKey={tagKey({ library_track_id: info?.track_id ?? track.library_track_id })} title={track.title} data={{ ...track }} className="ml-1 !w-9" />}
            </>
          ) : (
            <span className="flex items-center gap-3 text-sm text-dim">
              <span className="flex h-13 w-13 items-center justify-center rounded-md bg-surface">
                <Icon name="note" size={22} />
              </span>
              Ничего не играет
            </span>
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
              className={cx('!h-9 !w-9', shuffle && allowShuffle ? '!text-accent' : 'text-muted')}
            />
            <span className="relative inline-flex items-center justify-center">
              <IconButton icon="prev" filled size={20} label={canPrev ? 'Предыдущий трек' : 'Сначала'} disabled={!track} onClick={prev} className={cx('!h-9 !w-9 hover:text-fg', pending?.dir === 'prev' ? '!text-accent' : 'text-muted')} />
              {pending?.dir === 'prev' && <span aria-hidden="true" className="hm-spin pointer-events-none absolute inset-0.5 rounded-full border-2 border-accent/25 border-t-accent" />}
            </span>
            <button
              type="button"
              onClick={toggle}
              disabled={!track}
              aria-label={phase === 'error' ? 'Повторить' : playing ? 'Пауза' : 'Слушать'}
              className="mx-1 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-fg text-bg transition hover:scale-110 active:scale-95 disabled:opacity-40"
            >
              {phase === 'error' ? <Icon name="refresh" size={18} stroke={2.4} /> : playing ? <Icon name="pause" size={18} stroke={3} /> : <Icon name="play" size={18} filled className="translate-x-px" />}
            </button>
            <span className="relative inline-flex items-center justify-center">
              <IconButton icon="next" filled size={20} label="Следующий трек" disabled={!track || !canNext} onClick={() => void next()} className={cx('!h-9 !w-9 hover:text-fg', pending?.dir === 'next' ? '!text-accent' : 'text-muted')} />
              {pending?.dir === 'next' && <span aria-hidden="true" className="hm-spin pointer-events-none absolute inset-0.5 rounded-full border-2 border-accent/25 border-t-accent" />}
            </span>
            <IconButton
              icon={repeat === 'one' ? 'repeat1' : 'repeat'}
              size={18}
              label={repeat === 'off' ? 'Повтор выключен' : repeat === 'all' ? 'Повтор очереди' : 'Повтор трека'}
              disabled={!track || (onWave && repeat !== 'one')}
              onClick={cycleRepeat}
              className={cx('!h-9 !w-9', repeat !== 'off' ? '!text-accent' : 'text-muted')}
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
          <Link to="/player" onClick={(e) => { if (location.hash === '#/player') { e.preventDefault(); window.dispatchEvent(new Event('hm:lyrics')); } else askForLyrics(); }} title="Текст песни" aria-label="Текст песни" className={cx('flex h-9 w-9 items-center justify-center rounded-full text-muted transition hover:scale-115 hover:text-fg', !track && 'pointer-events-none opacity-40')}>
            <Icon name="lyrics" size={19} />
          </Link>
          <Link to="/player" onClick={(e) => { if (location.hash === '#/player') { e.preventDefault(); window.dispatchEvent(new Event('hm:queue')); } else askForQueue(); }} title="Очередь" aria-label="Очередь" className={cx('flex h-9 w-9 items-center justify-center rounded-full text-muted transition hover:scale-115 hover:text-fg', !track && !hasManual && 'pointer-events-none opacity-40')}>
            <Icon name="queue" size={20} />
          </Link>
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
    </>
  );
}
