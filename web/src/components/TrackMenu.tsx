import { menuGroup } from '../lib/menuLayout';
import { useEffect, useState, type MouseEvent } from 'react';
import { api } from '../api/client';
import type { ListenOut } from '../api/types';
import { deleteFile } from '../lib/deleteFile';
import { activeEqLabel, openEqualizer, useEqualizer } from '../lib/equalizer';
import { editTrackArtwork } from '../lib/coverPicker';
import { openFindFile } from '../lib/findFile';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { openTrackEdit } from '../lib/trackEdit';
import { openVersions } from '../lib/versions';
import { setDisliked, useDisliked, type DislikeTarget } from '../lib/dislikes';
import { next, stopListening, useListen } from '../lib/listen';
import { type ListenTrack } from '../lib/listenTrack';
import { addToQueue, addToQueueNext } from '../lib/manualQueue';
import { openMusicVideo } from '../lib/musicVideo';
import { albumPath, artistPath, enc, navigate } from '../lib/router';
import { hasPerm } from '../lib/permissions';
import { openReportTrack } from '../lib/reportTrack';
import { useSession } from '../lib/session';
import { imageUrl } from '../lib/img';
import { copyImage, copyText } from '../lib/share';
import { openShare, prefetchTrackLinks } from '../lib/shareTrack';
import { toast } from '../lib/ui';
import { toggleLike, useLiked, type LikeTarget } from '../lib/stars';
import { openTagsSheet, tagCompact, tagKey, tagLabel, useTags } from '../lib/tags';
import { isTrackExcludedFromTaste, toggleTrackTasteExclusion, useTasteExclusions } from '../lib/tasteExclusions';
import { tidyPath, useTidyMarks } from '../lib/tidyMarks';
import { closeTrackMenu, openTrackMenu, useTrackMenu, type TrackMenuState } from '../lib/trackMenu';
import { artistSeed, startWave, trackSeed } from '../lib/wave';
import { ContextMenu, MenuDetailBadge, menuPoint, menuAtButton, type MenuEntry } from './ContextMenu';
import { FileInfo, type FileLook } from './FileInfo';
import { type IconName } from './Icon';
import { useMenuDestination } from './MenuDestination';
import { KIND_TITLE } from './TidyMark';
import { detachTrackAlbum, TrackAlbum } from './TrackAlbum';
import { PlaylistsSubmenu, TrackPlaylists } from './PlaylistsButton';
import { Cover, IconButton, cx } from './ui';

export interface MenuTrack {
  title: string;
  artist: string;
  ref?: string | null;
  nd_song_id?: string | null;
  /** what the Hub calls the track (`lib/tags.ts` `tagKey`), if it knows it: given as is, or as the track's id */
  key?: string | null;
  library_track_id?: number | null;
  /** the library has a file of it: «Скачано», «Найти другой файл» and «Удалить файл» */
  has_file?: boolean;
  /** that file: where it came from, what it is — said beside «Найти другой файл», as everywhere a file is */
  file?: FileLook | null;
  /** known by its name alone — no file, no record of the catalog: «Выбрать файл» is offered, what plays is not */
  unknown?: boolean;
  onFindFile?: () => void;
  /** gets the file into the library («Скачать»); none — not offered */
  onDownload?: () => void;
  /** the file is being got now */
  downloading?: boolean;
  artist_ref?: string | null;
  hub_artist_id?: number | null;
  album_ref?: string | null;
  album_title?: string | null;
  release_id?: number | null;
  /** the song's Navidrome album and artist (the library pages of a browser) */
  nd_album_id?: string | null;
  nd_artist_id?: string | null;
  /** the track for the page player's queue («В очередь»); none — not offered */
  listen?: ListenTrack;
  /** what a ♥ of a track the Hub has not met yet remembers of it (the row's data) */
  data?: Record<string, unknown>;
  /** the cover for the head of the sheet on a phone */
  cover?: string | null;
}

/** An action a screen adds to the menu (a playlist's «Убрать из плейлиста»). `hint` is not shown: the menu has no
 * explanations. */
export interface MenuExtra {
  icon: IconName;
  label: string;
  hint?: string;
  shortcut?: string;
  onClick: () => void;
}

/** ⋯ of a track (a row, the players). It and a right click on the row open the same menu (`lib/trackMenu.ts`).
 * While rows are being picked (`onPick`) the button picks this row or takes it out, and the menu is a right click away. */
export function TrackMenuButton({ track, extra, className, inPlayer, picked, onPick }: { track: MenuTrack; extra?: MenuExtra[]; className?: string; inPlayer?: boolean; picked?: boolean; onPick?: () => void }) {
  const open = (at: TrackMenuState['at']) => openTrackMenu({ track, extra, inPlayer, at });
  const atMouse = (e: MouseEvent) => {
    e.preventDefault();
    open(menuPoint(e));
  };
  return picked ? (
    <IconButton
      icon="check"
      size={18}
      label={`Снять выделение: «${track.title}» (меню — правой кнопкой)`}
      onClick={() => onPick?.()}
      onContextMenu={atMouse}
      className={cx(className, '!text-accent !opacity-100')}
    />
  ) : (
    <IconButton
      icon="more"
      data-row-more={inPlayer ? undefined : ''}
      label={onPick ? `Выбрать «${track.title}» (меню — правой кнопкой)` : `Ещё: «${track.title}»`}
      onClick={(e) => (onPick ? onPick() : open(menuAtButton(e.currentTarget)))}
      onContextMenu={atMouse}
      className={cx('text-muted transition-opacity duration-150 hover:text-fg', className)}
    />
  );
}

/** The track menu of the page, drawn once (`components/Overlays.tsx`). */
export function TrackMenuHost() {
  const open = useTrackMenu();
  const [picking, setPicking] = useState<TrackMenuState['track'] | null>(null);
  const [albumTrackId, setAlbumTrackId] = useState<number | null>(null);
  return (
    <>
      {open && <TrackMenu key={`${open.track.ref ?? ''}|${open.track.library_track_id ?? ''}|${open.track.title}`} {...open} onPlaylists={() => setPicking(open.track)} onAlbum={setAlbumTrackId} />}
      {picking && <TrackPlaylists track={picking} onClose={() => setPicking(null)} />}
      {albumTrackId != null && <TrackAlbum trackId={albumTrackId} onClose={() => setAlbumTrackId(null)} />}
    </>
  );
}

/** The lines, in groups: keep it (playlists, «Любимое», the queue); go from it (waves, the artist, the album); change
 * it (tags, the name, the cover, the record, the file); the file; what the mixes take; share. A line not possible
 * for this track is not drawn, except «Скачано» — it says the state. */
function TrackMenu({ track, extra, at, inPlayer, onPlaylists, onAlbum }: TrackMenuState & { onPlaylists: () => void; onAlbum: (id: number) => void }) {
  const { me } = useSession();
  const canMap = !!me.artist_map; // «Карта похожих» is there
  const canEditMeta = hasPerm(me, 'edit_metadata');
  const canEditArt = hasPerm(me, 'edit_artwork');
  const canManageFiles = hasPerm(me, 'manage_files');
  const canDeleteFiles = hasPerm(me, 'delete_files');
  const canTidy = hasPerm(me, 'manage_tidy');
  const eq = useEqualizer();
  const trackWave = trackSeed(track);
  const artistWave = artistSeed(track);
  const key = track.key ?? tagKey(track);
  const { map, byId } = useTags();
  const tags = (key ? map[key] ?? [] : []).flatMap((id) => {
    const tag = byId.get(id);
    return tag?.group === 'own' ? [tag] : [];
  });
  const emojiTags = tags.filter((t) => !!t.emoji);
  const shownTags = emojiTags.length ? emojiTags.slice(0, 3) : tags.slice(0, 1);
  const extraTags = tags.length - shownTags.length;
  const target: DislikeTarget = { track_id: key ? Number(key) : null, ref: track.ref, nd_song_id: track.nd_song_id, artist: track.artist, title: track.title };
  const artist: DislikeTarget | null = track.artist_ref ? { artist_ref: track.artist_ref, artist: track.artist } : null;
  const disliked = useDisliked(target);
  const artistDisliked = useDisliked(artist ?? { artist_ref: '\u0000' });
  const like: LikeTarget = { targetType: 'track', trackId: key ? Number(key) : null, songId: track.has_file ? track.nd_song_id : null, ref: track.ref, data: track.data };
  const liked = useLiked(like);
  const playing = useListen((s) => !!track.ref && s.track?.ref === track.ref);
  // the page's own player plays here (a browser, an app without `playQueue`)
  const queueable = !!track.listen;
  const known = !!(track.library_track_id || track.ref || track.nd_song_id);
  const keepable = !!(track.nd_song_id || track.ref);
  const trackId = track.library_track_id ?? (key && /^\d+$/.test(key) ? Number(key) : null);
  useEffect(() => {
    if (!track.unknown) prefetchTrackLinks(track);
  }, [track]);

  const { data: albumMembership } = useHubQuery({
    queryKey: qk.catalog.trackAlbum(trackId ?? 0, 'membership'),
    queryFn: (signal) => api.trackAlbum(trackId!, signal),
    enabled: trackId != null,
  });
  const localAlbumRef = albumMembership?.album_id ? `lib:${albumMembership.album_id}` : null;
  const albumTo = localAlbumRef ? albumPath({ ref: localAlbumRef })
    : track.album_ref || track.release_id ? albumPath({ ref: track.album_ref ?? '', release_id: track.release_id })
    : track.nd_album_id && albumMembership?.album_id !== null ? `/lib/album/${enc(track.nd_album_id)}` : null;
  const artistTo = track.artist_ref || track.hub_artist_id ? artistPath({ ref: track.artist_ref ?? '', hub_artist_id: track.hub_artist_id })
    : track.nd_artist_id ? `/lib/artist/${enc(track.nd_artist_id)}` : null;
  const mainArtist = track.listen?.artists?.find((credit) =>
    track.hub_artist_id ? credit.id === track.hub_artist_id
      : track.artist_ref ? credit.ref === track.artist_ref : !!track.nd_artist_id && credit.nd === track.nd_artist_id);
  const artistDestination = useMenuDestination('artist',
    { refId: track.hub_artist_id || track.artist_ref || null, ndId: track.nd_artist_id },
    mainArtist?.name ?? (track.artist.includes(',') ? null : track.artist));
  const albumDestination = useMenuDestination('album',
    { refId: localAlbumRef || track.release_id || track.album_ref || null, ndId: track.nd_album_id },
    albumMembership?.title || track.album_title || track.listen?.album);
  const fileId = track.has_file && track.library_track_id != null ? track.library_track_id : null;
  // what «Наведение порядка» offers for it, its name first, then its text: the line that leads there
  const marked = track.library_track_id ? { track: track.library_track_id } : null;
  const nameMarks = useTidyMarks(marked);
  const textMarks = useTidyMarks(marked, true);
  const tidy = nameMarks[0] ?? textMarks[0];

  const dislike = (t: DislikeTarget, on: boolean) =>
    void setDisliked(t, !on).then((ok) => {
      if (ok && !on && playing && !next()) stopListening();
    });

  const coverRaw = track.listen?.cover_url ?? track.cover ?? track.listen?.cover_small_url;
  const fullCover = coverRaw ? imageUrl(coverRaw) : null;
  const online = useHubReachable();
  const { data: tasteExclusions } = useTasteExclusions();
  const tasteExcluded = isTrackExcludedFromTaste(tasteExclusions, {
    track_id: track.library_track_id,
    ref: track.ref,
    nd_song_id: track.nd_song_id,
  });
  const entries: MenuEntry[] = [
    keepable && { icon: 'playlist', label: 'Добавить в плейлист', shortcut: 'P', submenu: (close) => <PlaylistsSubmenu track={track} onClose={close} />, onSelect: onPlaylists },
    keepable && { icon: 'heart', label: liked ? 'Убрать из «Любимого»' : 'Добавить в «Любимое»', shortcut: 'L', active: liked, onSelect: () => void toggleLike(like) },
    queueable && { icon: 'queueNext', label: 'Включить следующим', onSelect: () => { void addToQueueNext([track.listen as ListenTrack]).then((n) => n && toast('Включится следующим', 'success', { label: 'Очередь', to: '/player' }, false, { icon: 'queueNext', sub: `«${track.title}»` })); } },
    queueable && { icon: 'queue', label: 'Добавить в очередь', shortcut: 'Q', onSelect: () => { void addToQueue([track.listen as ListenTrack]).then((n) => n && toast('Добавлено в очередь', 'success', { label: 'Очередь', to: '/player' }, false, { icon: 'queue', sub: `«${track.title}»` })); } },
    ...(extra ?? []).map((x) => ({ icon: x.icon, label: x.label, shortcut: x.shortcut, onSelect: x.onClick })),
    'sep',
    artistTo && {
      ...artistDestination,
      label: 'Перейти к исполнителю', shortcut: 'Alt+A', onSelect: () => navigate(artistTo),
    },
    albumTo && {
      ...albumDestination,
      label: 'Перейти к альбому', shortcut: 'A', onSelect: () => navigate(albumTo),
    },
    !track.unknown && {
      icon: 'play',
      label: 'Смотреть клип',
      disabled: !online,
      onSelect: () => openMusicVideo({
        track_id: track.library_track_id,
        nd_song_id: track.nd_song_id,
        ref: track.ref,
        title: track.title,
        artist: track.artist,
        duration_s: track.listen?.duration_s ?? null,
      }),
    },
    'sep',
    menuGroup('wave', 'Волна и рекомендации', [
      trackWave && !track.unknown && { icon: 'wave', label: 'Волна по треку', shortcut: 'R', disabled: !online, onSelect: () => void startWave(trackWave, inPlayer ? 'player' : trackWave.ref?.startsWith('file:') ? 'search_file' : 'track_menu') },
      artistWave && { icon: 'user', label: 'Волна по исполнителю', disabled: !online, onSelect: () => void startWave(artistWave, inPlayer ? 'player' : 'artist_menu') },
      canMap && /^(sp|am|ym|mb|dz):/.test(track.artist_ref ?? '') && { icon: 'nodes', label: 'Карта похожих', disabled: !online, onSelect: () => navigate(`/map/${enc(track.artist_ref!)}`) },
      'sep',
      { icon: 'ban', label: 'Не нравится', active: disliked, done: disliked, onSelect: () => dislike(target, disliked) },
      artist && { icon: 'user', label: 'Не включать исполнителя', active: artistDisliked, done: artistDisliked, onSelect: () => dislike(artist, artistDisliked) },
      {
        icon: 'eyeOff',
        label: tasteExcluded ? 'Учитывать во вкусе' : 'Не учитывать во вкусе',
        active: tasteExcluded,
        done: tasteExcluded,
        disabled: !online,
        onSelect: () => void toggleTrackTasteExclusion(
          {
            track_id: track.library_track_id,
            ref: track.ref,
            nd_song_id: track.nd_song_id,
            title: track.title,
            artist: track.artist,
          },
          !tasteExcluded,
        ),
      },
    ]),
    key && {
      icon: 'tag', label: 'Теги', shortcut: 'T', onSelect: () => openTagsSheet([key], track.title),
      detail: tags.length ? (
        <span title={tags.map((t) => tagLabel(t)).join(', ')} className="flex min-w-0 items-center gap-1 text-xs">
          {shownTags.map((t) => (
            t.emoji
              ? <span key={t.id} title={t.name} className="inline-flex h-5 items-center justify-center rounded-full bg-fg/10 px-1.5 text-[13px] leading-none">{tagCompact(t)}</span>
              : <MenuDetailBadge key={t.id} text={t.name} />
          ))}
          {extraTags > 0 && <span className="shrink-0 tabular-nums text-muted">+{extraTags}</span>}
        </span>
      ) : undefined,
    },
    'sep',
    menuGroup('edit', 'Редактировать трек', [
      canTidy && tidy && { icon: 'sparkle', label: `Исправить: ${KIND_TITLE[tidy.kind].toLowerCase()}`, disabled: !online, onSelect: () => navigate(tidyPath(tidy)) },
      { icon: 'copy', priority: 'title', label: 'Скопировать название', onSelect: () => void copyText(track.title).then((ok) => ok && toast('Название скопировано', 'success')) },
      canEditMeta && known && { icon: 'edit', priority: 'title', label: 'Переименовать', shortcut: 'F2', disabled: !online, onSelect: () => openTrackEdit({ title: track.title, artist: track.artist, library_track_id: track.library_track_id, ref: track.ref, nd_song_id: track.nd_song_id }) },
      // who a track of the library is by: one's own — the person's to say; a catalog's — the catalog's, others added
      canEditMeta && track.library_track_id && { icon: 'user', label: 'Исполнители…', disabled: !online, onSelect: () => openTrackEdit({ title: track.title, artist: track.artist, library_track_id: track.library_track_id, ref: track.ref, nd_song_id: track.nd_song_id, artists: true }) },
      canEditArt && (track.library_track_id || track.nd_song_id || /^(sp|am|ym|dz):/.test(track.ref ?? '')) && { icon: 'image', priority: 'cover', label: 'Сменить обложку', disabled: !online, onSelect: () => editTrackArtwork({ ...track, src: track.listen?.cover_url ?? track.cover }) },
      canEditMeta && trackId != null && albumMembership?.can_change && { icon: 'disc', label: 'Привязать к альбому', disabled: !online, onSelect: () => onAlbum(trackId) },
      canEditMeta && trackId != null && albumMembership?.can_change && albumMembership.album_id != null && {
        icon: 'unlink', label: 'Убрать из альбома', disabled: !online, onSelect: () => void detachTrackAlbum(trackId, albumMembership.title ?? ''),
      },
      fullCover && {
        icon: 'image',
        priority: 'cover', label: 'Скопировать обложку',
        onSelect: () => void copyImage(fullCover).then((r) => r && toast(r === 'image' ? 'Обложка скопирована' : 'Ссылка на обложку скопирована', 'success')),
      },
    ]),
    menuGroup('folder', 'Версии и файлы', [
      canEditMeta && known && { icon: 'disc', label: 'Версии песни', shortcut: 'V', disabled: !online, onSelect: () => openVersions({ title: track.title, library_track_id: track.library_track_id, ref: track.ref, nd_song_id: track.nd_song_id }) },
      canManageFiles && track.onFindFile && { icon: 'search', label: 'Выбрать файл', disabled: !online, onSelect: () => track.onFindFile?.() },
      canManageFiles && fileId != null && {
        icon: 'search', label: 'Найти другой файл', disabled: !online, onSelect: () => openFindFile({ library_track_id: fileId, title: track.title, artist: track.artist, has_file: true }),
        detail: track.file ? <FileInfo info={track.file} className="whitespace-nowrap text-xs text-muted" /> : undefined,
      },
      trackId != null && { icon: 'history', label: 'История трека', disabled: !online, onSelect: () => navigate(`/file/${trackId}`) },
      canDeleteFiles && fileId != null && 'sep',
      canDeleteFiles && fileId != null && { icon: 'trash', label: 'Удалить файл', danger: true, disabled: !online, onSelect: () => void deleteFile({ library_track_id: fileId, title: track.title, artist: track.artist }) },
    ]),
    'sep',
    track.has_file ? { icon: 'download', label: 'Скачано', active: true, done: true, disabled: true, onSelect: () => {} }
      : track.downloading ? { icon: 'download', label: 'Скачивается', disabled: true, onSelect: () => {} }
      : track.onDownload && { icon: 'download', label: 'Скачать', shortcut: 'D', disabled: !online, onSelect: track.onDownload },
    !track.unknown && keepable && { icon: 'share', label: 'Поделиться', shortcut: 'S', onSelect: () => openShare(track) },
    trackId != null && {
      icon: 'alert',
      label: 'Сообщить о проблеме',
      disabled: !online,
      onSelect: () => openReportTrack({ track_id: trackId, title: track.title, artist: track.artist }),
    },
    inPlayer && {
      icon: 'sliders',
      label: 'Эквалайзер',
      active: eq.enabled,
      detail: eq.enabled ? <MenuDetailBadge text={activeEqLabel(eq)} /> : undefined,
      onSelect: openEqualizer,
    },
  ];

  const cover = track.cover ?? track.listen?.cover_small_url ?? track.listen?.cover_url;
  return (
    <ContextMenu
      at={at}
      head={{ title: track.title, sub: track.artist, cover: <Cover src={cover ?? null} size={44} icon="note" /> }}
      entries={entries}
      onClose={closeTrackMenu}
    />
  );
}

/** A track of the player (the one that plays, the queue) for its menu: the same lines as its row in a list. `songId`
 * and `trackId` — what the player has learned of it since (`useListen().info`). */
export function menuTrackOf(t: ListenTrack, known?: Pick<ListenOut, 'nd_song_id' | 'track_id' | 'kind' | 'source' | 'codec' | 'bitrate_kbps' | 'sounds_like_kbps'> | null): MenuTrack {
  const songId = known?.nd_song_id ?? t.nd_song_id;
  return {
    ...t,
    listen: t,
    data: { ...t },
    cover: t.cover_small_url ?? t.cover_url,
    nd_song_id: songId,
    library_track_id: known?.track_id ?? t.library_track_id,
    has_file: !!songId,
    // the file the player plays — the library's own: the one «Найти другой файл» would put another in place of
    file: known?.kind === 'library' ? known : null,
  };
}
