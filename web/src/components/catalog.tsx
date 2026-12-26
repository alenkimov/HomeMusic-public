import { TrackTitle } from './TrackTitle';
import { CatalogCorrectionMark } from './CatalogCorrectionMark';
import { titleWithVersion, useVersionLabel } from '../lib/versionLabels';
import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { useOfHiddenArtist } from '../lib/dislikes';
import { KeptMark, useUnreachable } from './Offline';
import { FileInfo } from './FileInfo';
import { filePickerTarget, needsTrackFile, openFindFile } from '../lib/findFile';
import type { AlbumOut, CatalogArtist, TrackOut } from '../api/types';
import { fmtAdded, fmtCompactCount, fmtDuration, fmtNum, parseTime } from '../lib/format';
import { useWideTable } from '../lib/desktop';
import { useLasting } from '../lib/hooks';
import { downloadRef, listen, touchTrack, useListen, useTrackListenPhase, watchOnScreen } from '../lib/listen';
import { listenTrack } from '../lib/playList';
import { type ListenTrack } from '../lib/listenTrack';
import { addToQueue, addToQueueNext } from '../lib/manualQueue';
import { Link, albumPath, artistPath, enc } from '../lib/router';
import { beginDragAction, dragActionOver, useDragMark } from '../lib/dragAction';
import { beginDragSelect, dragSelectMoved, dragSelectOver, selectRange, showList, toggleSelected, useSelected, useSelectionCount, type SelTrack } from '../lib/selection';
import { useInPlaylists } from '../lib/inPlaylists';
import { openTagsSheet, tagCompact, tagKey, tagLabel } from '../lib/tags';
import { useLiked } from '../lib/stars';
import { usePlayCounts } from '../lib/stats';
import { PlaysCell } from './PlaysCell';
import { GenreCell } from './GenreSources';
import { ServiceIcon } from './ServiceBadge';
import { AlbumSourceMarks, CatalogSourceMarks } from './CatalogSourceMarks';
import { TRACK_COLUMN_LABELS, setTrackColumn, trackGrid, useTrackColumns, type TrackColumns } from '../lib/trackColumns';
import { audienceKey } from '../lib/trackAudience';
import { toast } from '../lib/ui';
import { Icon } from './Icon';
import { openShare, prefetchTrackLinks } from '../lib/shareTrack';
import { useTags } from '../lib/tags';
import { QueueButton } from './QueueButton';
import { SwipeRow } from './SwipeRow';
import { SaveButton } from './PlaylistsButton';
import { TrackMenuButton, type MenuExtra, type MenuTrack } from './TrackMenu';
import { openTrackMenu, trackMenuAt } from '../lib/trackMenu';
import { menuPressProps, useContextMenu } from './ContextMenu';
import { AlbumMenu, ArtistMenu } from './EntityMenus';
import { AlbumCard, AlbumLink, catalogLook } from './Album';
import { LikeButton } from './LikeButton';
import { playCatalogAlbum } from '../lib/quickPlay';
import { ArtistCard } from './Artist';
import { Chip } from './Chip';
import { useTrackTable } from './TrackTable';
import { Checkbox, Cover, IconButton, PlayingBars, Spinner, cx, playButtonClass } from './ui';

export { listenTrack, playAll } from '../lib/playList';

/** A track of the catalog or the library for its menu where there is no row of `TrackRow` (the history, the
 * statistics): the same lines, but «Скачать» and «Выбрать файл» — those belong to a row. */
export function menuTrackOfOut(t: TrackOut & { nd_album_id?: string | null; nd_artist_id?: string | null; page_url?: string | null }): MenuTrack {
  return {
    title: t.title,
    artist: t.artists?.length ? t.artists.join(', ') : t.artist,
    ref: t.ref,
    nd_song_id: t.nd_song_id,
    key: tagKey(t),
    library_track_id: t.library_track_id,
    has_file: t.owned,
    file: t.file,
    unknown: t.unknown,
    artist_ref: t.artist_ref,
    hub_artist_id: t.hub_artist_id,
    album_ref: t.album_ref,
    album_title: t.album_title,
    release_id: t.release_id,
    nd_album_id: t.nd_album_id,
    nd_artist_id: t.nd_artist_id,
    listen: needsTrackFile(t) ? undefined : listenTrack(t),
    data: { ...t },
    cover: t.cover_small_url || t.cover_url,
  };
}

/** ▷ for a track that is not downloaded yet (or a provider's file): listens in the page (⏸ while it plays). */
export function ListenButton({ track, onListen }: { track: { ref: string; title: string }; onListen: () => void }) {
  const phase = useTrackListenPhase(track.ref);
  const waiting = phase === 'resolving' || phase === 'loading';
  const on = phase === 'playing' || waiting;
  return (
    <IconButton
      icon={on ? 'pause' : 'play'}
      label={on ? 'Пауза' : `Послушать «${track.title}»`}
      onClick={onListen}
      className={phase ? '!text-accent' : 'text-muted hover:text-fg'}
    />
  );
}

/** A catalog track with ♥, ownership status and a download button. Owned tracks play, the rest can be listened to
 * before downloading (a tap on the row or ▷), and the player goes on through `queue` (the album or the list). */
/** A track of a list as what is picked of it (`lib/selection.ts`). */
const asSel = (t: TrackOut): SelTrack => ({ ref: t.ref, title: t.title, nd_song_id: t.owned ? t.nd_song_id : null, tag_key: tagKey(t), listen: listenTrack(t) });

export function TrackRow({
  track,
  number,
  showCover = true,
  showAlbum = false,
  showAdded = false,
  showPlays = false,
  playsOf,
  showTags = false,
  queue,
  rows,
  listId,
  menuExtra,
  note,
  primaryAction,
  onFindFile,
  index,
  foundIn,
  releaseFeed = false,
}: {
  track: TrackOut & { nd_album_id?: string | null; nd_artist_id?: string | null; nd_artist_ids?: (string | null)[]; page_url?: string | null };
  number?: number;
  showCover?: boolean;
  showAlbum?: boolean;
  /** the «Дата добавления» column of a playlist (`added_at`) */
  showAdded?: boolean;
  /** the «Прослушивания» column: how many times the user listened to the track */
  showPlays?: boolean;
  /** the number that column shows instead (an «автоплейлист»: the listens of its period); the column is then always there */
  playsOf?: number;
  /** the «Язык», «Жанр» and «Теги» columns of a library list (`lib/tags.ts`) */
  showTags?: boolean;
  /** The list this row is in: the page player plays on through it. */
  queue?: readonly TrackOut[];
  /** Every row of the list as shown, the grey ones (no file yet) too, where `queue` leaves them out: what a pick
   * (Ctrl+A, Shift+click, a drag of ⋯) and a button dragged over the rows go through. By default `queue`. */
  rows?: readonly TrackOut[];
  /** Optional playback listId override (e.g. `:filtered` when search/tag filters narrow a playlist). */
  listId?: string | null;
  /** More actions of the row's ⋯ menu (a playlist's «Убрать из плейлиста»). */
  menuExtra?: MenuExtra[];
  note?: ReactNode;
  primaryAction?: ReactNode;
  onFindFile?: () => void | Promise<void>;
  foundIn?: readonly string[];
  /** Compact rows with wrapped titles and duration inside the release feed. */
  releaseFeed?: boolean;
  /** The row's place in its list, for the «#» column of the table on a computer (next to the cover; `number` is
   * drawn instead of the cover everywhere). */
  index?: number;
}) {
  const [busy, setBusy] = useState(false);
  const dl = useListen((s) => s.downloads.get(track.ref));
  const phase = useTrackListenPhase(track.ref);
  const current = useListen((s) => s.track?.ref === track.ref);
  const waiting = phase === 'resolving' || phase === 'loading';
  const shownWaiting = useLasting(waiting); // the ring over the cover / the number: only a wait one notices
  const playing = phase === 'playing' || waiting;
  const rowRef = useRef<HTMLDivElement>(null);
  const desktop = useWideTable();
  const table = useTrackTable();
  const unknown = !!track.unknown;
  const needsFile = needsTrackFile(track);
  const grey = needsFile && '[&_img]:opacity-40 [&_img]:grayscale';
  const titleColor = needsFile ? 'text-dim' : current ? 'text-accent' : 'text-fg';
  const pickerTarget = filePickerTarget(track);
  const findFile = !track.owned && ((unknown && onFindFile) || pickerTarget) ? async () => {
    if (busy) return;
    if (!unknown || !onFindFile) {
      if (pickerTarget) openFindFile(pickerTarget);
      return;
    }
    setBusy(true);
    try {
      await onFindFile();
    } finally {
      setBusy(false);
    }
  } : undefined;
  const searchOnCover = !!findFile && (needsFile || phase === 'error');
  const spotify = track.spotify_plays != null ? (
    <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap tabular-nums text-dim"
      title={`${fmtNum(track.spotify_plays)} прослушиваний в Spotify`}
      aria-label={`${fmtNum(track.spotify_plays)} прослушиваний в Spotify`}>
      <ServiceIcon service="spotify" size={13} />
      {fmtNum(track.spotify_plays)}
    </span>
  ) : null;
  // on screen: the Hub picks the file in the background, so a tap starts at once
  useEffect(() => (rowRef.current && !track.owned && !needsFile ? watchOnScreen(rowRef.current, track.ref) : undefined), [track.ref, track.owned, needsFile]);
  const download = async () => {
    setBusy(true);
    await downloadRef(track.ref);
    setBusy(false);
  };
  const listenHere = () => listen(listenTrack(track), queue?.map(listenTrack), undefined, undefined, listId);
  const play = track.owned ? listenHere : undefined;
  const label = useVersionLabel(track);
  const displayTitle = titleWithVersion(track.title, track, label);
  const playLabel = waiting && !current ? `Отменить загрузку «${displayTitle}»` : playing ? `Пауза «${displayTitle}»` : `Слушать «${displayTitle}»`;
  const findLabel = `Найти файл: «${displayTitle}»`;
  const trackName = <TrackTitle title={releaseFeed ? <span className="line-clamp-2 whitespace-normal wrap-anywhere">{track.title}</span> : track.title} label={label} mark={track.owned ? track.library_track_id : null} />;
  const sourceMarks = foundIn?.length ? <CatalogSourceMarks services={foundIn} /> : null;
  const canRetryStream = !track.owned && !track.unknown && !searchOnCover;
  const action = (needsFile && !canRetryStream) || searchOnCover ? undefined : !track.owned ? listenHere : play;
  // a tap on a track plays it, in every list: its album is a link of its own (the album column, «Перейти к альбому»)
  const openTrack = action;
  const tap = (className: string, children: ReactNode) =>
    action ? (
      <button type="button" onClick={(e) => { e.stopPropagation(); action(); }} onPointerDown={track.owned ? undefined : () => touchTrack(track.ref)} className={cx(className, 'cursor-pointer')} aria-label={playLabel}>
        {children}
      </button>
    ) : (
      <div className={className}>{children}</div>
    );
  const missingCover = (size: number) => (
    <button
      type="button"
      data-row-actions
      aria-label={findLabel}
      title={findLabel}
      aria-busy={busy || undefined}
      disabled={busy}
      onClick={(e) => { e.stopPropagation(); void findFile?.(); }}
      className="relative shrink-0 cursor-pointer rounded-md"
    >
      <Cover src={track.cover_small_url || track.cover_url} size={size} alt="" />
      <span aria-hidden="true" className={cx('absolute inset-0 flex items-center justify-center rounded-md bg-black/60 text-white transition-opacity', desktop && !busy && 'opacity-0 group-hover/track:opacity-100 group-focus-within/track:opacity-100')}>
        {busy ? <Spinner size={18} /> : <Icon name="search" size={18} />}
      </span>
    </button>
  );
  const cols = useTrackColumns();

  const likeTarget = { targetType: 'track' as const, trackId: track.library_track_id, songId: track.owned ? track.nd_song_id : null, ref: track.ref, data: { ...track } };
  const liked = useLiked(likeTarget);
  const kept = useInPlaylists(tagKey(track)) || liked; // the row's button shows ♥ or ✓
  // no network and not kept on the device, or of an artist the user does not listen to: it does not play by itself
  const offline = useUnreachable(track.ref, track.library_track_id);
  const hiddenArtist = useOfHiddenArtist(track);
  const unreachable = offline || hiddenArtist;
  const artistLine = track.artists?.length ? track.artists.join(', ') : track.artist;
  const menuTrack: MenuTrack = {
    title: track.title,
    artist: artistLine,
    ref: track.ref,
    nd_song_id: track.nd_song_id,
    key: tagKey(track),
    library_track_id: track.library_track_id,
    has_file: track.owned,
    file: track.file,
    unknown: track.unknown,
    onFindFile: findFile ? () => void findFile() : undefined,
    artist_ref: track.artist_ref,
    hub_artist_id: track.hub_artist_id,
    album_ref: track.album_ref,
    album_title: track.album_title,
    release_id: track.release_id,
    nd_album_id: track.nd_album_id,
    nd_artist_id: track.nd_artist_id,
    listen: needsFile ? undefined : listenTrack(track),
    data: { ...track },
    cover: track.cover_small_url || track.cover_url,
    downloading: !needsFile && !track.owned && (track.downloading || dl === 'queued'),
    onDownload: !primaryAction && !track.owned && dl !== 'done' && !needsFile ? () => void download() : undefined,
  };
  // picking several rows to act on together (`lib/selection.ts`)
  const selected = useSelected(track.ref);
  const tagState = useTags();
  const playCounts = usePlayCounts(showPlays || playsOf !== undefined);
  const dragMark = useDragMark(track.ref); // this row is among the rows a button is being dragged over
  const selecting = useSelectionCount() > 0;
  // the row is of this list: Ctrl+A picks all of it (`lib/selection.ts`)
  const shownList = rows ?? queue;
  useEffect(() => (shownList?.length ? showList(shownList, () => shownList.map(asSel)) : undefined), [shownList]);
  const onPick = (e: MouseEvent) => {
    // the row's menu is drawn outside the row (a portal), yet its clicks pass through here: they are not the row's
    if (!(e.currentTarget as HTMLElement).contains(e.target as Node)) return;
    const mod = e.ctrlKey || e.metaKey || e.shiftKey;
    if (!mod && !selecting) return;
    // while rows are being picked the row's own buttons (♥, ⋯) still do their job
    if (!mod && (e.target as HTMLElement).closest('[data-row-actions], [data-row-pick]')) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.shiftKey && queue?.length) selectRange(queue.map(asSel), asSel(track));
    else toggleSelected(asSel(track));
  };
  // a phone has no checkbox in the row: its menu is where picking starts (a computer's table has one)
  const selectExtra: MenuExtra = selected
    ? { icon: 'x', label: 'Снять выделение', onClick: () => toggleSelected(asSel(track)) }
    : { icon: 'check', label: 'Выбрать', hint: 'Отметьте несколько треков, чтобы отправить их разом', onClick: () => toggleSelected(asSel(track)) };
  // a browser draws its own rows: a table on a computer, a row that is swiped aside on a phone
  const downloading = !needsFile && (track.downloading || dl === 'queued');
  // over the cover (or in place of the number): the wheel while the file is being got — the one mark of that in
  // the row — else ▶ / ‖ under the mouse; a track that plays is told by its bars and its name, not by a ‖ left on it
  const playMark = <Icon name={playing ? 'pause' : 'play'} size={18} filled />;
  const lead = (hover: boolean): ReactNode =>
    showCover || searchOnCover ? (
      <>
        {number !== undefined && <span className="w-5 shrink-0 text-center text-sm tabular-nums text-dim">{number}</span>}
        {searchOnCover ? missingCover(40) : (
          <span className={cx('relative flex shrink-0 items-center justify-center', desktop ? 'size-10' : 'size-12')}>
            <Cover src={track.cover_small_url || track.cover_url} size={desktop ? 40 : 48} alt="" />
            <span aria-hidden="true" className={cx('absolute inset-0 flex items-center justify-center rounded-md bg-black/60 text-white', !shownWaiting && !(releaseFeed && current) && 'opacity-0', hover && action && 'group-hover/track:opacity-100', releaseFeed && action && 'group-focus-within/track:opacity-100')}>
              {playMark}
            </span>
          </span>
        )}
      </>
    ) : number !== undefined ? (
      <span className="relative flex h-10 w-8 shrink-0 items-center justify-center text-sm tabular-nums text-dim">
        <span className={cx(hover && action && 'group-hover/track:opacity-0', shownWaiting && 'opacity-0')}>{number}</span>
        <span aria-hidden="true" className={cx('absolute inset-0 flex items-center justify-center', shownWaiting ? 'text-accent' : 'text-fg opacity-0', hover && action && 'group-hover/track:opacity-100')}>
          {playMark}
        </span>
      </span>
    ) : null;
  const nameClass = cx('min-w-0 font-medium', desktop ? 'text-[15px]' : 'text-base', !releaseFeed && 'truncate', titleColor);
  const correctionMark = track.corrections?.length ? <CatalogCorrectionMark corrections={track.corrections} /> : null;
  const names = (sub: ReactNode, separateAction = false) => (
    <span className="block min-w-0 flex-1">
      <span className="flex min-w-0 items-center gap-1.5">
        {/* the track that is playing: on a phone the bars stand before its name (a computer has them in place of
            the row's number, where the row has one) */}
        {current && !needsFile && (!desktop || releaseFeed || (number ?? index) === undefined) && <PlayingBars on={phase === 'playing'} />}
        {separateAction ? (
          <>
            {tap(cx(nameClass, 'text-left'), trackName)}
          </>
        ) : (
          <span className={nameClass}>{trackName}</span>
        )}
        {correctionMark}
      </span>
      <span className={cx('flex items-center gap-1.5 text-sm', needsFile ? 'text-dim' : 'text-muted')}>
        <KeptMark refId={track.ref} libraryId={track.library_track_id} />
        <span className={releaseFeed ? 'line-clamp-2 min-w-0 wrap-anywhere' : 'truncate'}>{sub}</span>
        {sourceMarks}
      </span>
      {note}
    </span>
  );
  const shown = 'opacity-0 focus-visible:opacity-100 group-hover/track:opacity-100';
  const marked = '!opacity-100'; // shown on every row the drag passes, in the accent colour
  const dragList = () => (shownList?.length ? shownList : [track]).map(asSel);
  // Each credited artist opens its own catalog or library page.
  const artistLinks = () => {
    const credited = track.artists?.length ? track.artists : [track.artist];
    return credited.map((name, i) => {
      const ref = track.artist_refs?.[i] ?? (name === track.artist ? track.artist_ref : null);
      const nd = track.nd_artist_ids?.[i] ?? (credited.length === 1 ? track.nd_artist_id : null);
      const id = track.hub_artist_ids?.[i] ?? (name === track.artist ? track.hub_artist_id : null);
      const to = ref || id ? artistPath({ ref: ref ?? '', hub_artist_id: id }) : nd ? `/lib/artist/${enc(nd)}` : null;
      return (
        <span key={`${name}:${i}`}>
          {i > 0 && ', '}
          {to ? <Link to={to} onClick={(e) => e.stopPropagation()} className="hover:text-fg hover:underline">{name}</Link> : name}
        </span>
      );
    });
  };

  if (desktop && !table?.compact && !releaseFeed) {
    const visible = table?.visible ?? {
      ...cols, album: showAlbum && cols.album, added: showAdded && cols.added,
      plays: playsOf !== undefined || (showPlays && cols.plays), spotify: false,
      tagLang: showTags && cols.tagLang, tagGenre: showTags && cols.tagGenre, tagOwn: showTags && cols.tagOwn,
    };
    const audience = table?.audience.get(audienceKey(track));
    const trackTagKey = tagKey(track);
    const myTags = showTags && trackTagKey ? (tagState.map[trackTagKey] ?? []).map((id) => tagState.byId.get(id)).filter((t) => !!t) : [];
    const tagCell = (group: 'lang' | 'own', max: number) => {
      const list = myTags.filter((t) => t.group === group);
      const cap = list.every((t) => t.emoji) ? Math.max(max, 4) : max;
      return (
        <span className="flex min-w-0 items-center gap-1 overflow-hidden" title={list.map((t) => tagLabel(t)).join(', ') || undefined}>
          {list.slice(0, cap).map((t) => (
            <Chip key={t.id} size="xs" title={t.name} className={cx('shrink', t.emoji && '!px-1.5 text-[13px] leading-none')}>
              {tagCompact(t)}
            </Chip>
          ))}
          {list.length > cap && <Chip size="xs">+{list.length - cap}</Chip>}
        </span>
      );
    };
    const rowNumber = number ?? index;
    const albumTo = track.album_ref || track.release_id ? albumPath({ ref: track.album_ref ?? '', release_id: track.release_id })
      : track.nd_album_id ? `/lib/album/${enc(track.nd_album_id)}` : null;
    return (
      <div
        ref={rowRef}
        onClickCapture={onPick}
        onMouseDown={(e) => e.shiftKey && e.preventDefault()}
        onMouseEnter={() => {
          dragSelectOver(asSel(track));
          dragActionOver(asSel(track));
        }}
        onContextMenu={trackMenuAt(menuTrack, menuExtra)}
        data-track-row
        data-track-audience={table ? audienceKey(track) : undefined}
        aria-selected={selected}
        className={cx('group/track mx-2 grid min-h-14 items-center gap-3 rounded-lg px-2 transition-colors duration-150', unreachable && 'opacity-40', grey, selected ? 'bg-accent/15 hover:bg-accent/20' : dragMark ? 'bg-accent/10' : 'hover:bg-fg/[0.06] focus-within:bg-fg/[0.06] active:bg-fg/[0.11]')}
        style={{ gridTemplateColumns: trackGrid(rowNumber !== undefined, visible) }}
      >
        {/* the number is the queue button: «в очередь» on hovering the row, green once the track is queued */}
        {rowNumber !== undefined && needsFile && <span className="flex h-10 w-8 items-center justify-center text-sm tabular-nums text-dim">{rowNumber}</span>}
        {rowNumber !== undefined && !needsFile && (
          <span data-row-actions className="contents" onMouseDown={(e) => e.button === 0 && !e.shiftKey && !e.ctrlKey && !e.metaKey && beginDragAction('queue', dragList(), asSel(track))}>
            <QueueButton
              track={menuTrack.listen as ListenTrack}
              instead={current ? <PlayingBars on={phase === 'playing'} /> : <span>{rowNumber}</span>}
              marked={dragMark === 'queue' || dragMark === 'unqueue'}
              className={cx(dragMark === 'queue' ? cx(marked, '!text-accent') : dragMark === 'unqueue' && cx(marked, '!text-muted'))}
            />
          </span>
        )}
        <div
          onClick={openTrack}
          onPointerDown={!action || track.owned ? undefined : () => touchTrack(track.ref)}
          className={cx('flex min-w-0 items-center gap-3 py-1.5 text-left', action && 'cursor-pointer')}
        >
          {(showCover || searchOnCover) &&
            (searchOnCover ? missingCover(40) : action ? (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  action();
                }}
              aria-label={playLabel}
                data-menu-cover className="relative h-10 w-10 shrink-0 cursor-pointer"
              >
                <Cover src={track.cover_small_url || track.cover_url} size={40} alt="" />
                <span aria-hidden="true" className={cx('absolute inset-0 flex items-center justify-center rounded-md bg-black/60 text-white', !shownWaiting && 'opacity-0 group-hover/track:opacity-100 group-focus-within/track:opacity-100')}>
                  {playMark}
                </span>
              </button>
            ) : (
              <Cover src={track.cover_small_url || track.cover_url} size={40} alt="" />
            ))}
          <span className="block min-w-0 flex-1">
            <span className="flex min-w-0 items-center gap-1">
              {tap(cx('min-w-0 truncate text-left text-[15px]', titleColor), trackName)}
              {correctionMark}
            </span>
            <span className="flex items-center gap-1.5 text-[13px] text-muted">
              <KeptMark refId={track.ref} libraryId={track.library_track_id} />
              <span className="truncate">{artistLinks()}</span>
              {sourceMarks}
              {!table && spotify}
            </span>
            {note}
          </span>
        </div>
        {visible.album &&
          (track.album_title ? <AlbumLink title={track.album_title} to={albumTo} /> : <span />)}
        {visible.tagLang && tagCell('lang', 2)}
        {visible.tagGenre && <GenreCell genres={myTags.filter((t) => t.group === 'genre')}
          trackKey={trackTagKey} title={track.title} />}
        {visible.tagOwn && tagCell('own', 2)}
        {visible.added && <span className="truncate text-sm text-muted" title={track.added_at ? parseTime(track.added_at).toLocaleString('ru-RU') : undefined}>{fmtAdded(track.added_at)}</span>}
        {visible.plays && <PlaysCell songId={track.nd_song_id} count={playsOf ?? ((track.nd_song_id && playCounts[track.nd_song_id]) || 0)} title={track.title} artist={track.artist} />}
        {visible.spotify && <AudienceCell value={track.spotify_plays ?? audience?.spotify_plays} label={TRACK_COLUMN_LABELS.spotify} />}
        {/* always a cell, so the columns line up: a track with no file of its own has it empty */}
        {visible.file && (
          <span className="truncate text-xs text-muted">
            {track.file &&
              (track.library_track_id ? (
                <Link to={`/file/${track.library_track_id}`} onClick={(e) => e.stopPropagation()} className="hover:text-fg hover:underline" title="Файлы трека: откуда каждый, какой играет">
                  <FileInfo info={track.file} />
                </Link>
              ) : track.page_url ? (
                <a href={track.page_url} target="_blank" rel="noreferrer" className="hover:text-fg hover:underline">
                  <FileInfo info={track.file} />
                </a>
              ) : (
                <FileInfo info={track.file} />
              ))}
          </span>
        )}
        <div data-row-actions className="flex h-11 items-center justify-end">
          {primaryAction ?? <>
          {track.owned || dl === 'done' || needsFile ? null : downloading ? (
            <span className="flex h-11 w-9 items-center justify-center text-info" title="Сохраняется в библиотеку"><Spinner size={14} /></span>
          ) : (
            <IconButton icon="download" size={20} label="Скачать трек" onClick={download} busy={busy} className={cx('!w-9 text-muted hover:text-fg', !busy && shown)} />
          )}
          {/* held and dragged over other rows, a button is theirs too: done to all of them when let go (lib/dragAction.ts) */}
          {track.owned && (
            <span className="contents" onMouseDown={(e) => e.button === 0 && beginDragAction('share', dragList(), asSel(track))}>
              <IconButton icon="share" size={19} label={`Поделиться: «${track.title}»`} onPointerEnter={() => prefetchTrackLinks(menuTrack)} onClick={() => openShare(menuTrack)} className={cx('!w-9', dragMark === 'share' ? cx(marked, '!text-accent') : cx('text-muted hover:text-fg', shown))} />
            </span>
          )}
          {/* a list without numbers keeps «в очередь» here */}
          {rowNumber === undefined && !needsFile && (
            <span className="contents" onMouseDown={(e) => e.button === 0 && beginDragAction('queue', dragList(), asSel(track))}>
              <QueueButton track={menuTrack.listen as ListenTrack} className={cx('!w-9', dragMark === 'queue' ? cx(marked, '!text-accent') : dragMark === 'unqueue' && cx(marked, '!text-muted'))} />
            </span>
          )}
          {tagKey(track) && (
            <span className="contents" onMouseDown={(e) => e.button === 0 && beginDragAction('tags', dragList(), asSel(track))}>
              <IconButton icon="tag" size={19} label={`Теги: «${track.title}»`} onClick={() => openTagsSheet([tagKey(track) as string], track.title)} className={cx('!w-9', dragMark === 'tags' ? cx(marked, '!text-accent') : cx('text-muted hover:text-fg', shown))} />
            </span>
          )}
          <span className="contents" onMouseDown={(e) => e.button === 0 && beginDragAction('like', dragList(), asSel(track))}>
            <SaveButton songId={likeTarget.songId} refId={track.ref} listKey={tagKey(track)} title={track.title} data={likeTarget.data} className={cx('!w-9', dragMark === 'like' || dragMark === 'lists' ? cx(marked, '!text-accent') : !kept && shown)} />
          </span>
          </>}
        </div>
        {visible.duration && <span className="text-right text-xs tabular-nums text-dim">{needsFile ? '' : fmtDuration(track.duration_s)}</span>}
        {/* ⋯ held and dragged over other rows picks them all; a row that is picked wears a tick in its place */}
        <span
          data-row-actions
          className="contents"
          onMouseDown={(e) => {
            if (e.button !== 0 || e.shiftKey || e.ctrlKey || e.metaKey) return;
            e.preventDefault(); // no text is selected while the mouse drags
            beginDragSelect(dragList(), asSel(track));
          }}
          onClickCapture={(e) => {
            if (!dragSelectMoved()) return;
            e.stopPropagation(); // the drag came back to where it began: not a click on the button
            e.preventDefault();
          }}
        >
          <TrackMenuButton track={menuTrack} extra={menuExtra} picked={selected} onPick={selecting ? () => toggleSelected(asSel(track)) : undefined} className={cx('!h-8 !w-8', shown)} />
        </span>
      </div>
    );
  }

  const extras: MenuExtra[] = [
    selectExtra,
    ...(menuExtra ?? []),
  ];
  // the right button, or a finger held on the row: its menu
  const press = menuPressProps((at) => openTrackMenu({ track: menuTrack, extra: extras, at }));
  return (
    <div ref={rowRef} {...press} onClickCapture={(e) => {
      press.onClickCapture(e);
      if (!e.defaultPrevented) onPick(e);
    }} aria-selected={selected} data-track-row={releaseFeed || undefined}>
      <SwipeRow
        right={{ icon: 'queue', onAction: () => { void (async () => { if (needsFile) return void toast('У трека нет файла: выберите его в меню', 'info'); if (await addToQueue([menuTrack.listen as ListenTrack])) toast('Добавлено в очередь', 'success', { label: 'Очередь', to: '/player' }, false, { icon: 'queue', sub: `«${displayTitle}»` }); })(); } }}
        left={{ icon: 'queueNext', onAction: () => { void (async () => { if (needsFile) return void toast('У трека нет файла: выберите его в меню', 'info'); if (await addToQueueNext([menuTrack.listen as ListenTrack])) toast('Включится следующим', 'success', { label: 'Очередь', to: '/player' }, false, { icon: 'queueNext', sub: `«${displayTitle}»` }); })(); } }}
      >
        <div className={cx('flex min-h-16 items-center transition-colors duration-150', releaseFeed ? 'group/track min-w-0 gap-1 rounded-lg pl-2 py-1 @min-[27rem]/releases:gap-2 @min-[27rem]/releases:pr-2 hover:bg-fg/[0.06] focus-within:bg-fg/[0.06] active:bg-fg/[0.11]' : 'gap-1 pl-4 pr-1 active:bg-fg/[0.08]', selected && 'bg-accent/15', unreachable && 'opacity-40', grey)}>
          {releaseFeed ? (
            <>
              {tap('flex min-h-11 shrink-0 items-center gap-2 rounded-md', lead(desktop))}
              {names(artistLinks(), true)}
            </>
          ) : (sourceMarks || correctionMark) ? (
            <div className="flex min-w-0 flex-1 items-center gap-3 py-2 text-left" onClick={openTrack}>
              {(showCover || number !== undefined) && tap('flex shrink-0 items-center gap-3', lead(false))}
              {names(artistLine, true)}
            </div>
          ) : tap('flex min-w-0 flex-1 items-center gap-3 py-2 text-left', (
            <>
              {lead(false)}
              {names(artistLine)}
            </>
          ))}
          {downloading && <span className="flex w-6 justify-center text-info" title="Сохраняется в библиотеку"><Spinner size={14} /></span>}
          {selected && <Icon name="check" size={18} stroke={3} className="shrink-0 text-accent" />}
          {releaseFeed && !needsFile && track.duration_s != null && <span className="hidden shrink-0 text-xs tabular-nums text-dim @min-[27rem]/releases:inline">{fmtDuration(track.duration_s)}</span>}
          <span data-row-actions className="contents">
            {primaryAction ?? (!needsFile && !selecting && (
              <SaveButton songId={likeTarget.songId} refId={track.ref} listKey={tagKey(track)} title={track.title} data={likeTarget.data} />
            ))}
            <TrackMenuButton track={menuTrack} extra={extras} className="w-11" />
          </span>
        </div>
      </SwipeRow>
    </div>
  );
}

export function ArtistBubble({ artist, search }: { artist: CatalogArtist; search?: { hidden: boolean; onChange: (hidden: boolean) => void } }) {
  const menu = useContextMenu();
  return (
    <>
      <ArtistCard size={search ? 80 : undefined} sub={search ? false : undefined} artist={{ name: artist.name, to: artistPath(artist), photo: artist.picture_small_url || artist.picture_url }} onMenu={menu.openAt} />
      {menu.shown && <ArtistMenu artist={artist} at={menu.at} onClose={menu.close} search={search} />}
    </>
  );
}

/** A catalog release as a card (`AlbumCard`): instant play and like actions on hover, what the library has of it
 * under its line, the services that know it, and an optional download button on its cover. */
export function ReleaseCard({ album, showArtist = false, onDownload, busy, showSources = false }: {
  album: AlbumOut; showArtist?: boolean; onDownload?: () => void; busy?: boolean; showSources?: boolean;
}) {
  const [playBusy, setPlayBusy] = useState(false);
  const albumRef = String(album.release_id ?? album.ref);
  const albumLiked = useLiked({ targetType: 'album', ref: albumRef, data: { title: album.title, artist: album.artist, cover_url: album.cover_small_url || album.cover_url } });
  const handlePlay = async () => {
    if (playBusy) return;
    setPlayBusy(true);
    try {
      await playCatalogAlbum(albumRef, albumPath(album));
    } finally {
      setPlayBusy(false);
    }
  };
  return (
    <AlbumCard
      album={catalogLook(album)}
      showArtist={showArtist}
      menu={(at, onClose) => <AlbumMenu album={album} at={at} onClose={onClose} />}
      overlay={
        <>
          <div
            onClick={(e) => { e.preventDefault(); e.stopPropagation(); }}
            className={cx(
              'absolute right-2 top-2 transition duration-150 focus-within:opacity-100',
              albumLiked ? 'opacity-100' : 'opacity-0 group-hover/card:opacity-100',
            )}
          >
            <LikeButton
              targetType="album"
              refId={albumRef}
              title={album.title}
              size={16}
              data={{ title: album.title, artist: album.artist, cover_url: album.cover_small_url || album.cover_url }}
              className="!h-8 !w-8 bg-black/65 backdrop-blur-sm hover:bg-black/80"
            />
          </div>
          {onDownload && album.owned_status !== 'full' && (
            <IconButton icon="download" label={`Скачать «${album.title}»`} onClick={onDownload} busy={busy} size={17}
              className="!absolute bottom-2 left-2 !h-9 !w-9 bg-black/65 !text-white backdrop-blur-sm hover:bg-black/80" />
          )}
          <button
            type="button"
            aria-label={`Слушать альбом «${album.title}»`}
            title={`Слушать «${album.title}»`}
            disabled={playBusy}
            onClick={(e) => { e.preventDefault(); e.stopPropagation(); void handlePlay(); }}
            className={playButtonClass('accent', cx(
              'absolute bottom-2 right-2 h-10 w-10 shadow-xl focus-visible:opacity-100',
              playBusy ? 'opacity-100' : 'translate-y-1 opacity-0 group-hover/card:translate-y-0 group-hover/card:opacity-100',
            ))}
          >
            {playBusy ? <Spinner size={18} /> : <Icon name="play" size={19} filled />}
          </button>
        </>
      }
      extra={showSources ? <AlbumSourceMarks album={album} className="mt-1" /> : undefined}
    />
  );
}

/** The head of a track list on a computer: the names of the columns over `TrackRow`s (the same grid), and the menu
 * that switches the optional ones (a click on ⋯ or a right click on the head). `numbered`, `album` — as the rows
 * of this list are drawn (`number`, `showAlbum`). On a phone there is no table and no head. */
export type ListSort = 'title' | 'artist' | 'album' | 'duration' | '-title' | '-artist' | '-album' | '-duration' | 'new' | 'old' | 'most' | 'least' | null;

/** `added`: the list has «Дата добавления»; a click on that column sorts by it — the newest first, then the oldest
 * first, then the list's own order again (`sort`, `onSort`). `plays`: the «Прослушивания» column, sorted the same
 * way — the most listened to first, then the least, then the list's own order. */
/** `heads`: the columns a list is sorted by with a click on their names beside those two («Все файлы»: the name,
 * the album, the file) — what the column is called just now, the arrow of its order, and the click. */
interface SortHead {
  label?: string;
  mark?: '▲' | '▼' | null;
  title: string;
  onClick: () => void;
}

function AudienceCell({ value, label }: { value?: number | null; label: string }) {
  return (
    <span title={value == null ? undefined : `${label} · ${fmtNum(value)}`} className="text-right text-xs tabular-nums text-muted">
      {value == null ? '—' : fmtCompactCount(value)}
    </span>
  );
}

export function TrackTableHeader({ numbered = false, album = false, added = false, tags = false, plays = false, playsLabel, sort = null, onSort, heads }: { heads?: Partial<Record<'title' | 'album' | 'file', SortHead>>; numbered?: boolean; album?: boolean; added?: boolean; tags?: boolean; plays?: boolean; playsLabel?: string; sort?: ListSort; onSort?: (next: ListSort) => void }) {
  const desktop = useWideTable();
  const table = useTrackTable();
  const cols = useTrackColumns();
  const visible = table?.visible ?? {
    ...cols, album: album && cols.album, added: added && cols.added, plays: !!playsLabel || (plays && cols.plays),
    tagLang: tags && cols.tagLang, tagGenre: tags && cols.tagGenre, tagOwn: tags && cols.tagOwn, spotify: false,
  };
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const showTable = desktop && !table?.compact;
  const menuOpen = open && showTable;
  useEffect(() => {
    if (!menuOpen) return;
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === 'Escape' : !ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', close);
    document.addEventListener('keydown', close);
    document.body.dataset.colsMenu = '1'; // the list's floating search button steps aside (ListSearch.tsx)
    return () => {
      delete document.body.dataset.colsMenu;
      document.removeEventListener('pointerdown', close);
      document.removeEventListener('keydown', close);
    };
  }, [menuOpen]);
  if (!showTable) return null;
  const head = (h: SortHead | undefined, label: string, hint?: string) =>
    h ? (
      <button type="button" onClick={h.onClick} title={h.title} className={cx('flex items-center gap-1.5 text-left transition hover:text-fg', h.mark && 'text-fg')}>
        {h.label ?? label}
        {h.mark && <span className="text-[10px] text-accent" aria-hidden="true">{h.mark}</span>}
      </button>
    ) : (
      <span title={hint}>{label}</span>
    );
  const offered = (Object.keys(TRACK_COLUMN_LABELS) as (keyof TrackColumns)[]).filter((c) => (c !== 'album' || album)
    && (c !== 'added' || added) && (c !== 'plays' || (plays && !playsLabel)) && (!c.startsWith('tag') || tags)
    && (c !== 'spotify' || table));
  const audienceHeader = (metric: 'spotify', name: string) => (
    <span title={TRACK_COLUMN_LABELS[metric]} className="flex items-center justify-end gap-1 whitespace-nowrap">
      <ServiceIcon service={metric} size={13} />
      <span aria-hidden="true">{name}</span>
      <span className="sr-only">{TRACK_COLUMN_LABELS[metric]}</span>
    </span>
  );
  return (
    <div
      ref={ref}
      onContextMenu={(e) => {
        e.preventDefault();
        setOpen(true);
      }}
      className="group/head relative mx-2 mb-1 grid h-9 items-center gap-3 border-b border-line/60 px-2 text-xs text-dim"
      style={{ gridTemplateColumns: trackGrid(numbered, visible) }}
    >
      {numbered && <span className="text-center">#</span>}
      {head(heads?.title, 'Название')}
      {visible.album && head(heads?.album, 'Альбом')}
      {visible.tagLang && <span>Язык</span>}
      {visible.tagGenre && <span>Жанр</span>}
      {visible.tagOwn && <span>Теги</span>}
      {visible.added && (
        <button
          type="button"
          onClick={() => onSort?.(sort === 'new' ? 'old' : sort === 'old' ? null : 'new')}
          title={sort === 'new' ? 'Сначала новые — нажмите: сначала старые' : sort === 'old' ? 'Сначала старые — нажмите: порядок плейлиста' : 'Сортировать: сначала новые'}
          className={cx('flex items-center gap-1.5 text-left transition hover:text-fg', (sort === 'new' || sort === 'old') && 'text-fg')}
        >
          Дата добавления
          {(sort === 'new' || sort === 'old') && <span className="text-[10px] text-accent" aria-hidden="true">{sort === 'new' ? '▼' : '▲'}</span>}
        </button>
      )}
      {visible.plays && (playsLabel ? (
        <span title="Сколько раз вы слушали трек за период этого списка">{playsLabel}</span>
      ) : (
        <button
          type="button"
          onClick={() => onSort?.(sort === 'most' ? 'least' : sort === 'least' ? null : 'most')}
          title={sort === 'most' ? 'Сначала самые слушаемые — нажмите: сначала редкие' : sort === 'least' ? 'Сначала редкие — нажмите: обычный порядок' : 'Сколько раз вы слушали трек (от 30 секунд). Нажмите, чтобы отсортировать'}
          className={cx('flex items-center gap-1.5 text-left transition hover:text-fg', (sort === 'most' || sort === 'least') && 'text-fg')}
        >
          Мои прослушивания
          {(sort === 'most' || sort === 'least') && <span className="text-[10px] text-accent" aria-hidden="true">{sort === 'most' ? '▼' : '▲'}</span>}
        </button>
      ))}
      {visible.spotify && audienceHeader('spotify', 'Spotify')}
      {visible.file && head(heads?.file, 'Файл', 'Откуда файл, его формат и битрейт')}
      <span />
      {visible.duration && <span className="text-right">Время</span>}
      <IconButton icon="more" size={18} label="Колонки таблицы" aria-expanded={open} onClick={() => setOpen((v) => !v)} className={cx('!h-8 !w-8 text-dim hover:text-fg focus-visible:opacity-100', !open && 'opacity-0 group-hover/head:opacity-100')} />
      {open && (
        <div role="menu" aria-label="Колонки" className="absolute right-0 top-9 z-20 w-60 rounded-xl border border-line bg-raised p-2 shadow-lg">
          <div className="px-2 pb-1 pt-1 text-xs font-semibold text-muted">Колонки</div>
          {offered.map((c) => (
            <label key={c} className="flex cursor-pointer items-center justify-between rounded-lg pl-2 text-sm text-fg hover:bg-fg/5">
              {TRACK_COLUMN_LABELS[c]}
              <Checkbox checked={cols[c]} onChange={(v) => setTrackColumn(c, v)} label={TRACK_COLUMN_LABELS[c]} />
            </label>
          ))}
        </div>
      )}
    </div>
  );
}
