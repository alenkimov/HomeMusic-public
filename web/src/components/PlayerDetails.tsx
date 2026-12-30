import { useEffect, useState } from 'react';
import { api } from '../api/client';
import { currentApiAccount } from '../api/http';
import type { ListenOut } from '../api/types';
import {
  PLAYER_CARD_STYLES,
  getAppearanceSnapshot,
  hasLastCachedAppearance,
  readLegacyPlayerCardStyle,
  readLegacyPlayerCardUnified,
  updateAppearanceUi,
  useAppearanceField,
  type PlayerCardStyle,
} from '../lib/appearance';
import { useKeptImage } from '../lib/deviceFiles';
import {
  SPOTIFY_FRESH_MS,
  VIDEO_FRESH_MS,
  isEnrichmentTimestampFresh,
  rememberMusicVideo,
  rememberSpotifyPlays,
  useCachedEnrichment,
  useEnrichmentHydrated,
} from '../lib/enrichmentStore';
import { filePickerTarget, openFindFile } from '../lib/findFile';
import { fmtDuration, fmtNum } from '../lib/format';
import { imageUrl } from '../lib/img';
import { artistTo, creditedOf, isUpload, type ListenTrack } from '../lib/listenTrack';
import { openMusicVideo, videoThumbnailCandidates } from '../lib/musicVideo';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { albumPath, enc, Link } from '../lib/router';
import { copyImage, copyText } from '../lib/share';
import { openTagsSheet, tagKey, tagLabel, useTrackTags, type Tag } from '../lib/tags';
import { toast } from '../lib/ui';
import { ArtistRow } from './Artist';
import { ContextMenu, menuPressProps, useContextMenu } from './ContextMenu';
import { AlbumMenu, CreditedArtistMenu, NdAlbumMenu } from './EntityMenus';
import { FileRow } from './FileInfo';
import { Icon } from './Icon';
import { GeniusSongFactsCard } from './GeniusSongFactsCard';
import { LikeButton } from './LikeButton';
import { ServiceBadge } from './ServiceBadge';
import { Cover, cx } from './ui';
import { cascadeStyle } from './Skeletons';
import { OtherVersions } from './Versions';

export { PLAYER_CARD_STYLES, type PlayerCardStyle };

export function readPlayerCardStyle(): PlayerCardStyle {
  const uid = currentApiAccount();
  if (uid != null || hasLastCachedAppearance()) {
    return getAppearanceSnapshot(uid ?? undefined).player_card_style;
  }
  return readLegacyPlayerCardStyle();
}

export function setPlayerCardStyle(style: PlayerCardStyle): void {
  updateAppearanceUi({ player_card_style: style });
}

export function usePlayerCardStyle(): PlayerCardStyle {
  return useAppearanceField('player_card_style');
}

export function isPlayerCardUnified(): boolean {
  const uid = currentApiAccount();
  if (uid != null || hasLastCachedAppearance()) {
    return getAppearanceSnapshot(uid ?? undefined).player_card_unified;
  }
  return readLegacyPlayerCardUnified();
}

export function setPlayerCardUnified(next: boolean): void {
  updateAppearanceUi({ player_card_unified: next });
}

export function usePlayerCardUnified(): boolean {
  return useAppearanceField('player_card_unified');
}

const CARD_SURFACE: Record<PlayerCardStyle, string> = {
  solid: 'rounded-2xl bg-surface',
  liquid: 'rounded-2xl hm-player-card-liquid',
  smoked: 'rounded-2xl hm-player-card-smoked',
};

const UNIFIED_CONTAINER: Record<PlayerCardStyle, string> = {
  solid: 'bg-surface [&>*+*]:border-line/70',
  liquid: 'hm-player-card-liquid [&>*+*]:border-white/[0.07]',
  smoked: 'hm-player-card-smoked [&>*+*]:border-white/[0.07]',
};

const TAGS_INTERACTIVE_STYLE: Record<PlayerCardStyle, string> = {
  solid: 'transition-colors hover:bg-hover',
  liquid: 'transition-colors hover:bg-white/[0.10] active:bg-white/[0.14]',
  smoked: 'transition-colors hover:bg-[#1c1c24]/70 active:bg-[#22222c]/80',
};

const TAGS_UNIFIED_INTERACTIVE_STYLE: Record<PlayerCardStyle, string> = {
  solid: 'transition-colors hover:bg-hover',
  liquid: 'transition-colors hover:bg-white/[0.06] active:bg-white/[0.10]',
  smoked: 'transition-colors hover:bg-[#1c1c24]/70 active:bg-[#22222c]/80',
};

/** Bottom details section of the full player: credited artists, album, playing file, tags, Spotify plays, and other versions. */
export function PlayerDetails({
  track,
  info,
  phase,
  error,
  waiting,
  local,
}: {
  track: ListenTrack;
  info: ListenOut | null | undefined;
  phase: string;
  error: string | null;
  waiting: boolean;
  local: boolean;
}) {
  const cardStyle = usePlayerCardStyle();
  const unified = usePlayerCardUnified();
  const libraryId = info?.track_id ?? track.library_track_id;
  const { tags: trackTags } = useTrackTags(libraryId);
  const versionTrackId = info?.track_id ?? track.library_track_id;
  const versionSongId = versionTrackId == null ? (info?.nd_song_id ?? track.nd_song_id) : null;

  const blocks = (
    <>
      <Credits track={track} info={info} phase={phase} error={error} waiting={waiting} local={local} cardStyle={cardStyle} unified={unified} />
      <PlayerTags tags={trackTags} tagsKey={tagKey({ library_track_id: libraryId })} title={track.title} cardStyle={cardStyle} unified={unified} />
      {!isUpload(track) && (
        <SpotifyTrackPlays
          key={track.ref}
          track={track}
          libraryId={libraryId}
          songId={info?.nd_song_id || track.nd_song_id}
          cardStyle={cardStyle}
          unified={unified}
        />
      )}
      {!isUpload(track) && (
        <MusicVideoCard
          key={`video:${track.ref}`}
          track={track}
          libraryId={libraryId}
          songId={info?.nd_song_id || track.nd_song_id}
          cardStyle={cardStyle}
          unified={unified}
        />
      )}
      {!isUpload(track) && (
        <GeniusSongFactsCard
          key={`facts:${track.ref}`}
          track={track}
          libraryId={libraryId}
          songId={info?.nd_song_id || track.nd_song_id}
          cardStyle={cardStyle}
          unified={unified}
        />
      )}
      {!isUpload(track) && (versionTrackId != null || versionSongId) && (
        <OtherVersions
          key={versionTrackId ?? versionSongId}
          trackId={versionTrackId}
          songId={versionSongId}
          embedded={unified}
          cardClass={unified ? undefined : CARD_SURFACE[cardStyle]}
        />
      )}
    </>
  );

  if (unified) {
    return (
      <div className={cx('mx-4 mt-5 overflow-hidden rounded-[20px] [&>*+*]:border-t', UNIFIED_CONTAINER[cardStyle])}>
        {blocks}
      </div>
    );
  }
  return blocks;
}

const GENRES_SHOWN = 8;

/** The track's genres and the listener's own tags, under the credits (its language is not said: «Без слов» is the
 * domra on top). A tap: the tags of the track, to change. */
function PlayerTags({
  tags,
  tagsKey,
  title,
  cardStyle,
  unified,
}: {
  tags: Tag[];
  tagsKey: string | null;
  title: string;
  cardStyle: PlayerCardStyle;
  unified: boolean;
}) {
  // the own tags first, then auto genres/contexts/moods — the most of the library's first
  const auto = tags.filter((t) => t.group === 'genre' || t.group === 'context' || t.group === 'mood').sort((a, b) => b.count - a.count);
  const all = [...tags.filter((t) => t.group === 'own'), ...auto];
  if (!all.length) return null;
  const shown = all.slice(0, GENRES_SHOWN);
  const chips = shown.map((t) => (
    <span key={t.id} className={cx('rounded-full px-3 py-1 text-[13px]', t.group === 'own' ? 'bg-accent/15 text-accent' : 'bg-fg/10')}>{tagLabel(t)}</span>
  ));
  if (all.length > shown.length) chips.push(<span key="more" className="px-1 py-1 text-[13px] text-muted">ещё {all.length - shown.length}</span>);
  const body = <><Icon name="tag" size={18} className="mt-1 shrink-0 text-muted" /><span className="flex min-w-0 flex-wrap gap-1.5">{chips}</span></>;
  const shell = unified ? 'px-4 py-3' : cx('mx-4 mt-3 px-4 py-3', CARD_SURFACE[cardStyle]);
  const interactive = unified ? TAGS_UNIFIED_INTERACTIVE_STYLE[cardStyle] : TAGS_INTERACTIVE_STYLE[cardStyle];
  return tagsKey ? (
    <button
      type="button"
      onClick={() => openTagsSheet([tagsKey], title)}
      aria-label="Теги трека"
      style={cascadeStyle(1)}
      className={cx('hm-cascade-item flex items-start gap-3 text-left', unified ? 'w-full' : 'w-[calc(100%-2rem)]', shell, interactive)}
    >
      {body}
    </button>
  ) : (
    <section aria-label="Теги трека" style={cascadeStyle(1)} className={cx('hm-cascade-item flex items-start gap-3', shell)}>{body}</section>
  );
}

export function shouldAnimateSpotifyReveal(wasWaiting: boolean, count: number | null | undefined): boolean {
  return wasWaiting && count != null;
}

function SpotifyTrackPlays({
  track,
  libraryId,
  songId,
  cardStyle,
  unified,
}: {
  track: ListenTrack;
  libraryId?: number | null;
  songId?: string | null;
  cardStyle: PlayerCardStyle;
  unified: boolean;
}) {
  const online = useHubReachable();
  const enrichmentHydrated = useEnrichmentHydrated();
  const cached = useCachedEnrichment({
    trackId: libraryId ?? null,
    songId: songId ?? null,
    ref: track.ref,
    artist: track.artist,
    title: track.title,
  });
  const freshSpotify =
    track.spotify_plays != null ||
    isEnrichmentTimestampFresh(cached?.spotifyAt, SPOTIFY_FRESH_MS);
  const fetched = useHubQuery({
    queryKey: qk.system.player('spotify-track', `${track.ref}:${songId ?? ''}`),
    queryFn: (signal) => api.spotifyTrack({ nd_song_id: songId, ref: track.ref }, signal),
    enabled: enrichmentHydrated && online && !isUpload(track) && !freshSpotify,
  });

  useEffect(() => {
    if (track.spotify_plays != null) {
      rememberSpotifyPlays(
        {
          trackId: libraryId ?? null,
          songId: songId ?? null,
          ref: track.ref,
          artist: track.artist,
          title: track.title,
        },
        track.spotify_plays,
        fetched.data?.spotify_id,
      );
      return;
    }
    if (fetched.data !== undefined) {
      rememberSpotifyPlays(
        {
          trackId: libraryId ?? null,
          songId: songId ?? null,
          ref: track.ref,
          artist: track.artist,
          title: track.title,
        },
        fetched.data.spotify_plays ?? null,
        fetched.data.spotify_id ?? null,
        { markChecked: true },
      );
    }
  }, [track.spotify_plays, fetched.data, libraryId, songId, track.ref, track.artist, track.title]);

  const count = track.spotify_plays ?? fetched.data?.spotify_plays ?? cached?.spotifyPlays;
  const [wasWaiting] = useState(() => count == null);
  const [revealed, setRevealed] = useState(() => count != null);
  const animate = shouldAnimateSpotifyReveal(wasWaiting, count);

  useEffect(() => {
    if (count == null || revealed) return;
    if (typeof requestAnimationFrame !== 'function') {
      const timer = setTimeout(() => setRevealed(true), 0);
      return () => clearTimeout(timer);
    }
    const frame = requestAnimationFrame(() => setRevealed(true));
    return () => cancelAnimationFrame(frame);
  }, [count, revealed]);

  if (count == null) return null;

  return (
    <div
      className={cx(
        'grid',
        animate && 'transition-[grid-template-rows,opacity,margin-top,margin-bottom,border-color] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
        revealed ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0',
        unified
          ? cx('mt-0', !revealed && '!border-transparent')
          : cx('mx-4', revealed ? 'mt-3 [.hm-details>&]:mb-0' : 'mt-0 [.hm-details>&]:-mb-3'),
      )}
    >
      <div className="min-h-0 overflow-hidden">
        <div
          className={cx(
            unified ? 'px-4 py-3' : cx('px-4 py-3', CARD_SURFACE[cardStyle]),
            animate && 'transition-transform duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
            revealed ? 'translate-y-0' : '-translate-y-1.5',
          )}
        >
          <ServiceBadge service="spotify" label={`${fmtNum(count)} прослушиваний в Spotify`} size={16} />
        </div>
      </div>
    </div>
  );
}

export function MusicVideoCard({
  track,
  libraryId,
  songId,
  cardStyle,
  unified,
}: {
  track: ListenTrack;
  libraryId?: number | null;
  songId?: string | null;
  cardStyle: PlayerCardStyle;
  unified: boolean;
}) {
  const online = useHubReachable();
  const enrichmentHydrated = useEnrichmentHydrated();
  const cached = useCachedEnrichment({
    trackId: libraryId ?? null,
    songId: songId ?? null,
    ref: track.ref,
    artist: track.artist,
    title: track.title,
  });
  const cachedVideo = cached?.video ?? undefined;
  const freshVideo = cachedVideo !== undefined && isEnrichmentTimestampFresh(cached?.videoAt, VIDEO_FRESH_MS);
  const key = `${libraryId ?? ''}:${songId ?? ''}:${track.ref}:${track.artist}:${track.title}`;
  const { data: queryData } = useHubQuery({
    queryKey: qk.system.musicVideo(key),
    queryFn: (signal) =>
      api.musicVideoInfo(
        {
          track_id: libraryId ?? null,
          nd_song_id: songId ?? null,
          ref: track.ref,
          artist: track.artist,
          title: track.title,
          duration_s: track.duration_s ?? null,
        },
        signal,
      ),
    enabled: enrichmentHydrated && online && !isUpload(track) && !freshVideo,
    staleTime: 10 * 60_000,
  });

  useEffect(() => {
    if (!queryData) return;
    rememberMusicVideo(
      {
        trackId: libraryId ?? null,
        songId: songId ?? null,
        ref: track.ref,
        artist: track.artist,
        title: track.title,
      },
      queryData,
      { cacheThumb: true },
    );
  }, [queryData, libraryId, songId, track.ref, track.artist, track.title]);

  const data = queryData ?? cachedVideo;
  const keptThumb = useKeptImage(data?.thumbnail_url ?? null);
  const found = !!data?.found;
  const [wasWaiting] = useState(() => !found);
  const [revealed, setRevealed] = useState(() => found);
  const animate = wasWaiting && found;
  const baseThumbs = videoThumbnailCandidates(data, online);
  const thumbCandidates =
    keptThumb && keptThumb !== data?.thumbnail_url
      ? [keptThumb, ...baseThumbs.filter((u) => u !== keptThumb)]
      : baseThumbs;
  const thumbScope = `${key}:${online ? 1 : 0}:${thumbCandidates.join('|')}`;
  const [failedThumbState, setFailedThumbState] = useState<{ scope: string; urls: readonly string[] } | null>(null);
  const failedThumbs = failedThumbState?.scope === thumbScope ? failedThumbState.urls : [];
  const activeThumb = thumbCandidates.find((u) => !failedThumbs.includes(u)) ?? null;

  useEffect(() => {
    if (!found || revealed) return;
    if (typeof requestAnimationFrame !== 'function') {
      const timer = setTimeout(() => setRevealed(true), 0);
      return () => clearTimeout(timer);
    }
    const frame = requestAnimationFrame(() => setRevealed(true));
    return () => cancelAnimationFrame(frame);
  }, [found, revealed]);

  if (isUpload(track) || !data?.found) return null;

  const duration = fmtDuration(data.duration_s);

  return (
    <div
      className={cx(
        'grid',
        animate &&
          'transition-[grid-template-rows,opacity,margin-top,margin-bottom,border-color] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
        revealed ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0',
        unified
          ? cx('mt-0', !revealed && '!border-transparent')
          : cx('mx-4', revealed ? 'mt-3 [.hm-details>&]:mb-0' : 'mt-0 [.hm-details>&]:-mb-3'),
      )}
    >
      <div className="min-h-0 overflow-hidden">
        <button
          type="button"
          onClick={() =>
            openMusicVideo({
              track_id: libraryId ?? null,
              nd_song_id: songId ?? null,
              ref: track.ref,
              title: track.title,
              artist: track.artist,
              duration_s: track.duration_s ?? null,
              preloaded: data,
            })
          }
          className={cx(
            'group flex items-center gap-3.5 text-left transition-colors',
            unified ? 'w-full px-4 py-3 hover:bg-fg/[0.05]' : cx('w-full px-4 py-3 hover:brightness-110', CARD_SURFACE[cardStyle]),
            animate && 'transition-transform duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
            revealed ? 'translate-y-0' : '-translate-y-1.5',
          )}
        >
          <div className="relative aspect-video w-24 shrink-0 overflow-hidden rounded-lg bg-raised">
            {activeThumb && (
              <img
                key={activeThumb}
                src={activeThumb}
                alt=""
                referrerPolicy="no-referrer"
                onError={() => setFailedThumbState({ scope: thumbScope, urls: [...failedThumbs, activeThumb] })}
                className="h-full w-full object-cover transition-transform duration-200 group-hover:scale-105"
              />
            )}
            <span className="absolute inset-0 flex items-center justify-center bg-black/35 text-white">
              <span className="flex h-8 w-8 items-center justify-center rounded-full bg-black/60 backdrop-blur-sm">
                <Icon name="play" size={15} filled className="translate-x-[1px]" />
              </span>
            </span>
          </div>
          <div className="min-w-0 flex-1">
            <ServiceBadge service="youtube" label="Официальный клип" size={14} className="text-xs font-semibold text-muted" />
            <div className="mt-0.5 truncate text-sm font-medium text-fg">{data.title || track.title}</div>
            {(data.channel || duration) && (
              <div className="mt-0.5 truncate text-xs text-muted">
                {data.channel}
                {data.channel && duration ? ' · ' : ''}
                {duration && <span className="tabular-nums">{duration}</span>}
              </div>
            )}
          </div>
          <Icon name="chevron" size={18} className="shrink-0 text-muted transition-transform group-hover:translate-x-0.5" />
        </button>
      </div>
    </div>
  );
}

/** Who is credited, the album, and the file with its current state (loading, error, or quality note). */
function Credits({
  track,
  info,
  phase,
  error,
  waiting,
  local,
  cardStyle,
  unified,
}: {
  track: ListenTrack;
  info: ListenOut | null | undefined;
  phase: string;
  error: string | null;
  waiting: boolean;
  local: boolean;
  cardStyle: PlayerCardStyle;
  unified: boolean;
}) {
  const people = creditedOf(track);
  const albumMenu = useContextMenu();
  const albumTo = track.album_ref || track.release_id ? albumPath({ ref: track.album_ref ?? '', release_id: track.release_id })
    : track.nd_album_id ? `/lib/album/${enc(track.nd_album_id)}` : null;
  const album = track.album ? (
    <>
      <Cover src={track.cover_small_url ?? track.cover_url} size={48} alt="" icon="disc" />
      <span className="min-w-0 flex-1">
        <span className={cx('block truncate text-[15px] font-medium', albumTo && 'group-hover/album:underline')}>{track.album}</span>
        <span className="block truncate text-[13px] text-muted">{['Альбом', track.year].filter(Boolean).join(' · ')}</span>
      </span>
    </>
  ) : null;
  const albumRow = 'group/album flex min-w-0 flex-1 items-center gap-3 py-2';
  // another file for the track: the library's, put in place of its own; else the first one for it
  const libraryId = info?.track_id ?? track.library_track_id;
  const target = isUpload(track) ? null
    : info?.kind === 'library' && libraryId != null
      ? { library_track_id: libraryId, title: track.title, artist: track.artist, has_file: true }
      : filePickerTarget({ ...track, library_track_id: libraryId });
  const findFile = target ? () => openFindFile(target) : undefined;
  const albumCover = track.cover_url ?? track.cover_small_url;
  const albumRefId = track.release_id ? String(track.release_id) : track.album_ref ?? undefined;
  const albumNdId = track.nd_album_id ?? undefined;
  const albumLike = track.album && (albumRefId || albumNdId) ? (
    <LikeButton
      targetType="album"
      refId={albumRefId}
      ndId={albumNdId}
      title={track.album}
      data={{ title: track.album, artist: track.artist, cover_url: albumCover }}
      className="-mr-1 shrink-0"
    />
  ) : null;
  return (
    <section
      aria-label="Исполнители, альбом и файл"
      className={unified ? 'px-4 py-1.5' : cx('mx-4 mt-5 px-4 py-1.5', CARD_SURFACE[cardStyle])}
    >
      <ul>
        {people.map((a, i) => <li key={`${a.ref ?? a.name}:${i}`}><Credit a={a} /></li>)}
      </ul>
      {album && (
        <div
          {...menuPressProps(albumMenu.openAt)}
          className="-mx-2.5 flex min-h-16 select-none items-center gap-3 rounded-xl px-2.5 transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11] [-webkit-touch-callout:none]"
        >
          {albumTo
            ? <Link to={albumTo} className={albumRow}>{album}</Link>
            : <div className={albumRow}>{album}</div>}
          {albumLike}
        </div>
      )}
      {albumMenu.shown && track.album && (
        track.album_ref || track.release_id ? (
          <AlbumMenu
            album={{
              ref: track.album_ref ?? '',
              release_id: track.release_id ?? null,
              title: track.album,
              artist: track.artist,
              artist_ref: track.artist_ref ?? null,
              hub_artist_id: track.hub_artist_id ?? null,
              cover_url: track.cover_url ?? null,
              cover_small_url: track.cover_small_url ?? null,
            }}
            at={albumMenu.at}
            onClose={albumMenu.close}
          />
        ) : track.nd_album_id ? (
          <NdAlbumMenu
            album={{
              id: track.nd_album_id,
              title: track.album,
              artist: track.artist,
              artist_id: track.nd_artist_id ?? null,
              cover_url: albumCover ?? null,
            }}
            at={albumMenu.at}
            onClose={albumMenu.close}
          />
        ) : (
          <ContextMenu
            at={albumMenu.at}
            head={{ title: track.album, sub: track.artist, cover: <Cover src={albumCover ?? null} size={44} icon="disc" /> }}
            onClose={albumMenu.close}
            entries={[
              { icon: 'copy', label: 'Скопировать название', onSelect: () => void copyText(track.album!).then((ok) => ok && toast('Название скопировано', 'success')) },
              albumCover && {
                icon: 'image',
                label: 'Скопировать обложку',
                onSelect: () => {
                  const url = imageUrl(albumCover);
                  if (url) void copyImage(url).then((r) => r && toast(r === 'image' ? 'Обложка скопирована' : 'Ссылка на обложку скопирована', 'success'));
                },
              },
            ]}
          />
        )
      )}
      <FileRow info={info} file={track.file} trackId={libraryId} phase={phase} error={error} waiting={waiting} local={local} onFind={findFile} />
    </section>
  );
}

/** One credited artist: their photo, their page, their ♥. Known by the catalog's record of them; else by the Hub's
 * own (`id`); else by the name alone — any of its spellings the Hub keeps («Михаил Круг» of the artist kept as
 * «Mikhail Krug»), else the catalog's artist of that very name — as the link of a bare name finds them. */
function Credit({ a }: { a: { name: string; ref?: string | null; nd?: string | null; id?: number | null } }) {
  const menu = useContextMenu();
  const known = a.ref ?? (a.id ? String(a.id) : undefined);
  const named = useHubQuery({
    queryKey: qk.system.player('artist-named', a.name),
    queryFn: (signal) => api.artistNamed(a.name, signal),
    enabled: !known && !!a.name.trim(),
    keep: `credit:${a.name}`,
    staleTime: 5 * 60_000,
  });
  const who = known ?? named.data?.ref ?? undefined;
  const photo = useHubQuery({
    queryKey: qk.catalog.artistPhoto(who ?? ''),
    queryFn: (signal) => api.catalogArtistPhoto(who!, signal),
    enabled: !!who,
    staleTime: 5 * 60_000,
  });
  // a catalog's record is followed by its ♥; the Hub's own number is no such record
  const followed = a.ref ?? (who && !/^\d+$/.test(who) ? who : undefined);
  return (
    <div {...menuPressProps(menu.openAt)}>
      <ArtistRow
        artist={{ name: a.name, to: artistTo(a.ref || a.id ? a : who ? { ...a, ref: who } : a) }}
        picture={<Cover src={photo.data?.url} size={48} round alt="" icon="user" />}
        actions={followed && <LikeButton targetType="artist" refId={followed} title={a.name} data={{ name: a.name }} className="-mr-1" />}
        className="-mx-2.5 !px-2.5 rounded-xl"
      />
      {menu.shown && (
        <CreditedArtistMenu
          artist={{ ...a, ref: followed ?? a.ref }}
          picture={photo.data?.url}
          at={menu.at}
          onClose={menu.close}
        />
      )}
    </div>
  );
}
