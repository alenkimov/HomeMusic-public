import { useMemo, useState } from 'react';
import { api } from '../api/client';
import { tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import {
  closePlaylistShare,
  DEFAULT_SHARE_TRACKS,
  MAX_PLAYLIST_SHARE_TRACKS,
  usePlaylistShare,
  type SharePlaylistTarget,
  type ShareTrackItem,
} from '../lib/sharePlaylist';
import {
  deliverAlbumToTelegram,
  deliverPlaylistToTelegram,
  openTelegramSetup,
  type TelegramChat,
} from '../lib/telegram';
import { attempt } from '../lib/ui';
import { SearchPill } from './SearchPill';
import { ServiceLinkTile } from './ShareSheet';
import { TelegramShareSection, useTelegramShareStatus } from './TelegramShareSection';
import { TrackTitle } from './TrackTitle';
import { Button, Checkbox, Cover, Sheet, Spinner, cx } from './ui';

type Preset = 'none' | 'recent' | 'first' | 'random' | 'manual';

const EMPTY_TRACKS: readonly ShareTrackItem[] = [];

const isSendable = (t: ShareTrackItem): t is ShareTrackItem & { library_track_id: number; nd_song_id: string } =>
  t.library_track_id != null && Boolean(t.nd_song_id);

function pickRecent(tracks: readonly (ShareTrackItem & { library_track_id: number })[], limit: number): number[] {
  const dated = tracks.some((t) => t.added_at);
  const ordered = dated
    ? [...tracks].sort((a, b) => (b.added_at ?? '').localeCompare(a.added_at ?? ''))
    : [...tracks].reverse();
  return ordered.slice(0, limit).map((t) => t.library_track_id);
}

function pickFirst(tracks: readonly (ShareTrackItem & { library_track_id: number })[], limit: number): number[] {
  return tracks.slice(0, limit).map((t) => t.library_track_id);
}

function pickRandom(tracks: readonly (ShareTrackItem & { library_track_id: number })[], limit: number): number[] {
  const pool = [...tracks];
  for (let i = pool.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [pool[i], pool[j]] = [pool[j], pool[i]];
  }
  return pool.slice(0, limit).map((t) => t.library_track_id);
}

export function SharePlaylistSheet() {
  const target = usePlaylistShare();
  if (!target) return null;
  const key = `${target.kind ?? 'playlist'}:${target.id}:${(target.initialTrackIds ?? []).join(',')}`;
  return <Body key={key} target={target} />;
}

function Body({ target }: { target: SharePlaylistTarget }) {
  const isAlbum = target.kind === 'album';
  const needPlaylistFetch = !isAlbum && (target.tracks === undefined || target.is_public === undefined);
  const needAlbumFetch = isAlbum && target.tracks === undefined && Boolean(target.albumRef || target.ndAlbumId);

  const plQuery = useHubQuery({
    queryKey: qk.library.playlist(target.id),
    queryFn: (s) => api.playlist(target.id, s),
    enabled: needPlaylistFetch,
    staleTime: 30_000,
  });

  const albumQuery = useHubQuery({
    queryKey: ['share-album', target.albumRef ?? '', target.ndAlbumId ?? ''],
    queryFn: async (s) => {
      if (target.albumRef) {
        const a = await api.album(target.albumRef, s);
        return { title: a.title, artist: a.artist, tracks: a.tracks ?? [] };
      }
      const a = await api.ndAlbum(target.ndAlbumId!, s);
      return { title: a.title, artist: a.artist, tracks: a.tracks ?? [] };
    },
    enabled: needAlbumFetch,
    staleTime: 30_000,
  });

  const tracks: readonly ShareTrackItem[] =
    target.tracks ?? (isAlbum ? albumQuery.data?.tracks : plQuery.data?.tracks) ?? EMPTY_TRACKS;
  const rawName = (isAlbum ? albumQuery.data?.title : plQuery.data?.name) ?? target.name;
  const artist = isAlbum ? (albumQuery.data?.artist ?? target.artist ?? null) : null;
  const displayName = isAlbum && artist ? `${artist} — ${rawName}` : rawName;
  const editable = isAlbum ? false : (target.editable ?? plQuery.data?.editable);
  const serverPublic = isAlbum ? true : (plQuery.data?.is_public ?? target.is_public);

  const [publicOverride, setPublicOverride] = useState<boolean | null>(null);
  const [makingPublic, setMakingPublic] = useState(false);
  const isPublic = publicOverride ?? serverPublic;

  const { online, st, stOfflineError } = useTelegramShareStatus();
  const maxTracks = Math.max(5, Math.min(MAX_PLAYLIST_SHARE_TRACKS, st?.max_tracks ?? DEFAULT_SHARE_TRACKS));

  const sendable = useMemo(() => tracks.filter(isSendable), [tracks]);
  const initialIds = useMemo(
    () => (target.initialTrackIds ?? []).slice(0, MAX_PLAYLIST_SHARE_TRACKS),
    [target.initialTrackIds],
  );

  const [selectedIds, setSelectedIds] = useState<number[]>(initialIds);
  const [preset, setPreset] = useState<Preset>(initialIds.length > 0 ? 'manual' : 'none');
  const [picking, setPicking] = useState(false);
  const [query, setQuery] = useState('');
  const [anonymous, setAnonymous] = useState(false);

  const activeSelectedIds = useMemo(() => selectedIds.slice(0, maxTracks), [selectedIds, maxTracks]);

  const shareUrl = isAlbum
    ? target.albumRef
      ? `${window.location.origin}/open?album=${encodeURIComponent(target.albumRef)}`
      : `${window.location.origin}/open?nd_album=${encodeURIComponent(target.ndAlbumId ?? target.id)}`
    : `${window.location.origin}/open?pl=${encodeURIComponent(target.id)}`;

  const makePublic = async () => {
    if (isAlbum) return;
    setMakingPublic(true);
    const updated = await attempt(
      () => api.playlistSetVisibility(target.id, true),
      'Плейлист стал публичным',
    );
    setMakingPublic(false);
    if (updated) {
      setPublicOverride(true);
      void queryClient.invalidateQueries({ queryKey: qk.library.playlist(target.id) });
      void queryClient.invalidateQueries({ queryKey: qk.library.playlists() });
    }
  };

  const applyPreset = (next: Preset) => {
    setPreset(next);
    if (next === 'none') {
      setSelectedIds([]);
      setPicking(false);
    } else if (next === 'recent') {
      setSelectedIds(pickRecent(sendable, maxTracks));
    } else if (next === 'first') {
      setSelectedIds(pickFirst(sendable, maxTracks));
    } else if (next === 'random') {
      setSelectedIds(pickRandom(sendable, maxTracks));
    }
  };

  const toggleTrack = (trackId: number) => {
    setPreset('manual');
    setSelectedIds((prev) => {
      const current = prev.slice(0, maxTracks);
      if (current.includes(trackId)) return current.filter((id) => id !== trackId);
      if (current.length >= maxTracks) return current;
      return [...current, trackId];
    });
  };

  const send = (chat: TelegramChat) => {
    const ids = [...activeSelectedIds];
    closePlaylistShare();
    if (isAlbum) {
      void deliverAlbumToTelegram(
        { albumRef: target.albumRef ?? null, ndAlbumId: target.ndAlbumId ?? null },
        displayName,
        ids,
        { anonymous, chat },
      );
    } else {
      void deliverPlaylistToTelegram(target.id, rawName, ids, { anonymous, chat });
    }
  };

  const loadingList = (needPlaylistFetch && plQuery.loading) || (needAlbumFetch && albumQuery.loading);

  return (
    <Sheet open onClose={closePlaylistShare} title={`Поделиться: ${rawName}`}>
      <div className="-mx-4 -my-3 flex flex-col pb-2">
        {!isAlbum && isPublic === false && editable !== false && (
          <div
            role="status"
            className="mx-4 mt-2 flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3.5 py-2.5 text-xs"
          >
            <span className="min-w-0 flex-1 text-fg/90">
              Плейлист скрыт — другие не смогут открыть его по ссылке или сохранить в медиатеку.
            </span>
            <Button small variant="primary" busy={makingPublic} onClick={() => void makePublic()}>
              Сделать публичным
            </Button>
          </div>
        )}

        <TelegramShareSection
          heading="Отправить в Telegram"
          offlineNotice="Нет связи с сервером — отправка в Telegram станет доступна онлайн."
          online={online}
          st={st}
          stOfflineError={stOfflineError}
          onOpenSetup={() => {
            closePlaylistShare();
            openTelegramSetup([], { anonymous });
          }}
          onSendChat={send}
        >
          <PlaylistTrackPicker
            isAlbum={isAlbum}
            artist={artist}
            tracks={tracks}
            sendable={sendable}
            activeSelectedIds={activeSelectedIds}
            maxTracks={maxTracks}
            loadingList={loadingList}
            preset={preset}
            picking={picking}
            query={query}
            onTogglePicking={() => setPicking((v) => !v)}
            onApplyPreset={applyPreset}
            onQueryChange={setQuery}
            onToggleTrack={toggleTrack}
          />
        </TelegramShareSection>

        {st?.configured && (
          <label className="flex cursor-pointer items-center justify-between gap-3 px-4 py-2 text-sm">
            <span>
              Анонимно
              <span className="block text-xs text-muted">Скрыть ваш Telegram-ник</span>
            </span>
            <Checkbox checked={anonymous} label="Анонимно" onChange={setAnonymous} />
          </label>
        )}

        <div className="mt-1 border-t border-line px-4 pb-1 pt-3 text-xs text-muted">Скопировать ссылку</div>
        <div className="flex gap-1 px-3 pb-2 pt-1">
          <ServiceLinkTile
            service="homemusic"
            label="HomeMusic"
            full={`HomeMusic — ${displayName}`}
            url={shareUrl}
            loading={false}
          />
        </div>
      </div>
    </Sheet>
  );
}

function PlaylistTrackPicker({
  isAlbum,
  artist,
  tracks,
  sendable,
  activeSelectedIds,
  maxTracks,
  loadingList,
  preset,
  picking,
  query,
  onTogglePicking,
  onApplyPreset,
  onQueryChange,
  onToggleTrack,
}: {
  isAlbum: boolean;
  artist: string | null;
  tracks: readonly ShareTrackItem[];
  sendable: readonly (ShareTrackItem & { library_track_id: number; nd_song_id: string })[];
  activeSelectedIds: readonly number[];
  maxTracks: number;
  loadingList: boolean;
  preset: Preset;
  picking: boolean;
  query: string;
  onTogglePicking: () => void;
  onApplyPreset: (next: Preset) => void;
  onQueryChange: (q: string) => void;
  onToggleTrack: (trackId: number) => void;
}) {
  const selectedSet = useMemo(() => new Set(activeSelectedIds), [activeSelectedIds]);
  const filteredTracks = useMemo(() => {
    const q = query.trim().toLocaleLowerCase('ru');
    if (!q) return tracks;
    return tracks.filter(
      (t) =>
        t.title.toLocaleLowerCase('ru').includes(q)
        || (t.artist ?? '').toLocaleLowerCase('ru').includes(q),
    );
  }, [tracks, query]);

  const count = activeSelectedIds.length;
  const batchesCount = Math.ceil(count / 10);
  const formatSummary =
    count === 0
      ? isAlbum
        ? 'Одним сообщением: обложка и ссылка на альбом'
        : 'Одним сообщением: обложка, ссылка и кнопка ❤️'
      : count === 1
        ? isAlbum
          ? 'Одним сообщением: трек и ссылка на альбом'
          : 'Одним сообщением: трек, ссылка на плейлист и кнопка ❤️'
        : count <= 10
          ? `Одним сообщением: ${tracksWord(count)} и ссылка`
          : `Серией из ${batchesCount} сообщений (${tracksWord(count)}) со ссылкой`;

  const takeCount = Math.min(maxTracks, sendable.length);
  const firstLabel = isAlbum && sendable.length <= maxTracks ? `Все (${sendable.length})` : `Первые (${takeCount})`;
  const pillClass = (active: boolean) =>
    cx(
      'min-h-8 shrink-0 rounded-full border px-3 py-1 text-xs font-medium transition',
      active
        ? 'border-accent bg-accent/15 text-accent'
        : 'border-line bg-raised/70 text-muted hover:border-fg/30 hover:text-fg',
    );

  return (
    <div className="mt-1 border-t border-line/70 px-4 pt-3">
      <div className="flex items-center justify-between gap-2 pb-2">
        <span className="text-xs font-medium text-fg">
          Прикрепить треки
          <span className="ml-1.5 font-normal tabular-nums text-muted">
            {count} / {maxTracks}
          </span>
        </span>
        {loadingList ? (
          <Spinner size={14} />
        ) : sendable.length > 0 ? (
          <button
            type="button"
            aria-expanded={picking}
            onClick={onTogglePicking}
            className="min-h-7 rounded-lg px-2 py-0.5 text-xs font-medium text-accent transition hover:bg-accent/10"
          >
            {picking ? 'Свернуть список' : 'Выбрать вручную'}
          </button>
        ) : (
          <span className="text-xs text-dim">Нет скачанных треков</span>
        )}
      </div>

      {sendable.length > 0 && (
        <div className="no-scrollbar flex gap-1.5 overflow-x-auto pb-1">
          <button type="button" aria-pressed={preset === 'none'} onClick={() => onApplyPreset('none')} className={pillClass(preset === 'none')}>
            Без треков
          </button>
          {!isAlbum && (
            <button type="button" aria-pressed={preset === 'recent'} onClick={() => onApplyPreset('recent')} className={pillClass(preset === 'recent')}>
              Недавние ({takeCount})
            </button>
          )}
          <button type="button" aria-pressed={preset === 'first'} onClick={() => onApplyPreset('first')} className={pillClass(preset === 'first')}>
            {firstLabel}
          </button>
          {sendable.length > 1 && (
            <button type="button" aria-pressed={preset === 'random'} onClick={() => onApplyPreset('random')} className={pillClass(preset === 'random')}>
              Случайные ({takeCount})
            </button>
          )}
        </div>
      )}

      <p className="pt-1.5 text-xs text-muted">{formatSummary}</p>

      {picking && tracks.length > 0 && (
        <div className="mt-2.5 overflow-hidden rounded-xl border border-line bg-raised/50">
          {tracks.length > 6 && (
            <div className="border-b border-line/70 px-2.5 py-2">
              <SearchPill
                size="pill"
                className="w-full"
                value={query}
                onChange={onQueryChange}
                placeholder="Что ищем?"
                ariaLabel={isAlbum ? 'Поиск треков в альбоме' : 'Поиск треков в плейлисте'}
              />
            </div>
          )}
          <div className="max-h-56 overflow-y-auto divide-y divide-line/40">
            {filteredTracks.map((t) => {
              const ok = isSendable(t);
              const checked = ok && selectedSet.has(t.library_track_id);
              const limitReached = !checked && count >= maxTracks;
              const disabled = !ok || limitReached;
              const rowKey = t.library_track_id != null ? String(t.library_track_id) : `${t.ref ?? ''}:${t.title}:${t.artist ?? ''}`;
              return (
                <label
                  key={rowKey}
                  className={cx(
                    'flex min-h-11 items-center gap-2.5 px-3 py-1.5 text-sm transition',
                    disabled ? 'cursor-default opacity-50' : 'cursor-pointer hover:bg-fg/5',
                  )}
                >
                  <Checkbox
                    checked={checked}
                    disabled={disabled}
                    label={`${t.artist ? `${t.artist} — ` : ''}${t.title}`}
                    onChange={() => ok && onToggleTrack(t.library_track_id)}
                  />
                  <Cover src={t.cover_url} size={32} className="shrink-0 rounded-md" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] font-medium text-fg">
                      <TrackTitle title={t.title} track={t} />
                    </span>
                    <span className="block truncate text-[11px] text-muted">
                      {t.artist || artist || 'Неизвестный исполнитель'}
                      {!ok && ' · не скачан'}
                    </span>
                  </span>
                </label>
              );
            })}
            {filteredTracks.length === 0 && (
              <p className="px-3 py-4 text-center text-xs text-muted">Ничего не найдено</p>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
