import { TrackTitle } from './TrackTitle';
import { useEffect, useMemo, useState } from 'react';
import { api } from '../api/client';
import { tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { rememberSnapshot } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { navigate } from '../lib/router';
import { copyText } from '../lib/share';
import { closeShare, LINKS_STALE_MS, trackLinksKey, usePrefetchPlayingLinks, useShare } from '../lib/shareTrack';
import { deliverToTelegram, openTelegramSetup, type ShareTrack, type TelegramChat } from '../lib/telegram';
import { attempt, toast } from '../lib/ui';
import { ServiceIcon } from './ServiceBadge';
import { Icon } from './Icon';
import { Checkbox, Cover, Notice, Sheet, Spinner, cx } from './ui';

const KIND: Record<string, string> = { private: 'личный чат', group: 'группа', supergroup: 'группа', channel: 'канал' };

/** Fixed primary service slots shown immediately (muted grey until loaded, full color when available)
 * so the sheet height never shifts while links resolve. */
const BASE_SLOTS: ReadonlyArray<{ service: string; label: string; full: string }> = [
  { service: 'homemusic', label: 'HomeMusic', full: 'HomeMusic' },
  { service: 'spotify', label: 'Spotify', full: 'Spotify' },
  { service: 'yandex', label: 'Яндекс', full: 'Яндекс Музыка' },
  { service: 'ytm', label: 'YT Music', full: 'YouTube Music' },
];

const BASE_SET = new Set(BASE_SLOTS.map((s) => s.service));

export interface ShareLinkSlot {
  service: string;
  label: string;
  full: string;
  url: string | null;
}

/** Build ordered share link slots while filtering out Deezer from user-facing tiles. */
export function buildShareLinkSlots(
  data?: { homemusic?: string | null; links?: ReadonlyArray<{ service: string; title: string; url: string }> | null } | null,
): ShareLinkSlot[] {
  const urls = new Map<string, { url: string; title: string }>();
  if (data?.homemusic) {
    urls.set('homemusic', { url: data.homemusic, title: 'HomeMusic' });
  }
  for (const item of data?.links ?? []) {
    if (item.service === 'deezer') continue;
    urls.set(item.service, { url: item.url, title: item.title });
  }
  const base = BASE_SLOTS.map((slot) => ({
    service: slot.service,
    label: slot.label,
    full: urls.get(slot.service)?.title ?? slot.full,
    url: urls.get(slot.service)?.url ?? null,
  }));
  const extras = (data?.links ?? [])
    .filter((item) => item.service !== 'deezer' && !BASE_SET.has(item.service))
    .map((item) => ({
      service: item.service,
      label: item.title,
      full: item.title,
      url: item.url,
    }));
  return [...base, ...extras];
}

/** «Поделиться»: the private chat («Мне») and the user's available groups and channels. Below,
 * for a single track, a fixed-height row of service icons — tap any colored icon to copy its link. */
export function ShareSheet() {
  usePrefetchPlayingLinks();
  const tracks = useShare();
  if (!tracks.length) return null;
  return <Body key={tracks.map((t) => t.nd_song_id ?? t.ref).join('|')} tracks={tracks} />;
}

function Body({ tracks }: { tracks: readonly ShareTrack[] }) {
  const one = tracks.length === 1 ? tracks[0] : null;
  const online = useHubReachable();
  const stQuery = useHubQuery({
    queryKey: qk.system.telegram(),
    queryFn: (s) => api.telegram(s),
    keep: 'telegram',
    staleTime: 60_000,
  });
  const stOfflineError = !online && !stQuery.data && Boolean(stQuery.error);
  const st = stQuery.data ?? (stQuery.error && online ? { configured: false, ready: false } : null);
  const chatsQuery = useHubQuery({
    queryKey: qk.system.telegramChats(),
    queryFn: (s) => api.telegramChats(s),
    enabled: Boolean(st?.ready),
    keep: 'telegram-chats',
    staleTime: 5 * 60_000,
  });
  const chats = chatsQuery.data ?? (chatsQuery.error ? [] : null);

  const linksKey = one ? trackLinksKey(one) : null;
  const linksQuery = useHubQuery({
    queryKey: qk.system.links(linksKey ?? 'none'),
    queryFn: (s) => api.links({ nd_song_id: one?.nd_song_id, ref: one?.ref }, s),
    enabled: Boolean(one && linksKey && online),
    staleTime: LINKS_STALE_MS,
  });
  const linksLoaded = !online || linksQuery.data !== undefined || linksQuery.error !== undefined;
  const friendsQuery = useHubQuery({
    queryKey: qk.system.shareFriends(linksKey ?? 'none'),
    queryFn: (s) =>
      api.shareFriends(
        {
          track_id: one?.library_track_id,
          nd_song_id: one?.nd_song_id,
          ref: one?.ref,
          artist: one?.artist,
          title: one?.title,
        },
        s,
      ),
    enabled: Boolean(one && linksKey && online),
    staleTime: 2 * 60_000,
  });
  const hasFriends = friendsQuery.data?.has_track ?? [];
  const mayLikeFriends = friendsQuery.data?.may_like ?? [];

  const [withLyricsOverride, setWithLyricsOverride] = useState<boolean | null>(null);
  const withLyrics = withLyricsOverride ?? Boolean(st?.with_lyrics);
  const [anonymous, setAnonymous] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const linkSlots = useMemo(() => buildShareLinkSlots(linksQuery.data), [linksQuery.data]);

  const send = (chat: TelegramChat) => {
    closeShare();
    void deliverToTelegram(tracks, { withLyrics, anonymous, chat });
  };
  const refresh = async () => {
    setRefreshing(true);
    const r = await attempt(() => api.telegramChatsRefresh());
    setRefreshing(false);
    if (r) {
      chatsQuery.setData(r);
      rememberSnapshot('telegram-chats', r);
    }
  };
  const label = 'px-4 pb-1 pt-3 text-xs text-muted';

  return (
    <Sheet open onClose={closeShare} title={one ? <TrackTitle title={`${one.artist ? `${one.artist} — ` : ''}${one.title}`} track={one} /> : `Поделиться: ${tracksWord(tracks.length)}`}>
      <div className="-mx-4 -my-3 flex flex-col pb-2">
        {one && (hasFriends.length > 0 || mayLikeFriends.length > 0) && (
          <div className="space-y-2 border-b border-line px-4 py-3">
            {mayLikeFriends.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="mr-0.5 text-xs text-muted">Понравится:</span>
                {mayLikeFriends.map((f) => (
                  <button
                    key={`like:${f.id}`}
                    type="button"
                    onClick={() => {
                      closeShare();
                      navigate(`/user/${f.id}`);
                    }}
                    className="inline-flex items-center gap-1.5 rounded-full bg-accent/12 py-0.5 pl-1 pr-2.5 text-xs font-medium text-fg transition hover:bg-accent/20"
                  >
                    <Cover src={f.avatar_url} size={20} round icon="user" alt="" />
                    <span className="max-w-28 truncate">{f.username}</span>
                    {f.match_pct != null && (
                      <span className="font-semibold text-accent tabular-nums">{f.match_pct}%</span>
                    )}
                  </button>
                ))}
              </div>
            )}
            {hasFriends.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="mr-0.5 text-xs text-muted">Уже знают:</span>
                {hasFriends.map((f) => (
                  <button
                    key={`has:${f.id}`}
                    type="button"
                    onClick={() => {
                      closeShare();
                      navigate(`/user/${f.id}`);
                    }}
                    className="inline-flex items-center gap-1.5 rounded-full bg-raised py-0.5 pl-1 pr-2.5 text-xs text-muted transition hover:bg-hover hover:text-fg"
                  >
                    <Cover src={f.avatar_url} size={20} round icon="user" alt="" />
                    <span className="max-w-28 truncate">{f.username}</span>
                    {f.liked && <Icon name="heart" size={11} filled className="text-accent" />}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        <div className={label}><ServiceIcon service="telegram" /> Отправить {one ? 'файлом' : 'файлами'} в Telegram</div>
        {stOfflineError || (!online && !st) ? (
          <div className="px-4 py-2">
            <Notice>Нет связи с сервером — отправка в Telegram и ссылки станут доступны онлайн.</Notice>
          </div>
        ) : !st ? (
          <div className="flex h-24 items-center px-4 text-muted"><Spinner size={16} /></div>
        ) : !st.configured ? (
          <p className="px-4 pb-2 text-sm text-muted">Бот Telegram недоступен. Его настраивает администратор Хаба.</p>
        ) : !st.ready ? (
          <button
            type="button"
            disabled={!online}
            onClick={() => {
              closeShare();
              openTelegramSetup([...tracks], { anonymous });
            }}
            className="flex min-h-14 items-center gap-4 px-4 py-2 text-left transition hover:bg-fg/5 disabled:opacity-45"
          >
            <ServiceIcon service="telegram" size={22} />
            <span className="min-w-0 flex-1">
              <span className="block text-[15px]">Подключить Telegram</span>
              <span className="block text-[13px] text-muted">Откройте @{st.bot_username} и нажмите Start</span>
            </span>
          </button>
        ) : (
          <>
            {!online && (
              <div className="px-4 pb-1 pt-1">
                <Notice>Нет связи с сервером — отправка в чаты сейчас недоступна.</Notice>
              </div>
            )}
            <div className="flex gap-1 overflow-x-auto px-3 pb-1 pt-1">
              {!chats && <div className="flex h-24 items-center px-1 text-muted"><Spinner size={16} /></div>}
              {chats?.map((c) => <ChatTile key={c.id} chat={c} disabled={!online} onClick={() => send(c)} />)}
              {chats && (
                <button type="button" onClick={() => void refresh()} disabled={refreshing || !online} title="Обновить список чатов" className="flex w-[4.75rem] shrink-0 flex-col items-center rounded-xl px-1 py-2 text-center transition hover:bg-fg/5 disabled:opacity-45">
                  <span className="flex h-[52px] w-[52px] items-center justify-center rounded-full border border-dashed border-line text-muted">
                    {refreshing ? <Spinner size={16} /> : <Icon name="refresh" size={20} />}
                  </span>
                  <span className="mt-1.5 block w-full truncate text-xs text-muted">Обновить</span>
                  <span className="block text-[11px] text-dim">чаты</span>
                </button>
              )}
            </div>
            {chats && chats.length < 2 && (
              <p className="px-4 pb-1 text-xs text-dim">Группа появится здесь, когда @{st.bot_username} станет её администратором и подтвердит ваше членство.</p>
            )}
            <label className="flex cursor-pointer items-center justify-between gap-3 px-4 py-2 text-sm">
              <span>
                С текстом песни
                <span className="block text-xs text-muted">Свёрнутой цитатой под треком</span>
              </span>
              <Checkbox
                checked={withLyrics}
                label="С текстом песни"
                onChange={(v) => {
                  setWithLyricsOverride(v);
                  if (stQuery.data) {
                    const next = { ...stQuery.data, with_lyrics: v };
                    stQuery.setData(next);
                    rememberSnapshot('telegram', next);
                  }
                  void api.telegramPrefs(v).catch((e) => console.warn('telegram prefs save failed', e));
                }}
              />
            </label>
          </>
        )}
        {st?.configured && (
          <label className="flex cursor-pointer items-center justify-between gap-3 px-4 py-2 text-sm">
            <span>
              Анонимно
              <span className="block text-xs text-muted">Скрыть ваш Telegram-ник</span>
            </span>
            <Checkbox checked={anonymous} label="Анонимно" onChange={setAnonymous} />
          </label>
        )}

        {one && (
          <>
            <div className={cx(label, 'mt-1 border-t border-line')}>Скопировать ссылку</div>
            <div className="no-scrollbar flex gap-1.5 overflow-x-auto px-4 pb-2 pt-1">
              {linkSlots.map((slot) => (
                <ServiceLinkTile
                  key={slot.service}
                  service={slot.service}
                  label={slot.label}
                  full={slot.full}
                  url={slot.url}
                  loading={!linksLoaded}
                />
              ))}
            </div>
          </>
        )}
      </div>
    </Sheet>
  );
}

export function ServiceLinkTile({
  service,
  label,
  full,
  url,
  loading,
}: {
  service: string;
  label: string;
  full: string;
  url: string | null;
  loading: boolean;
}) {
  const [copies, setCopies] = useState(0);
  const copied = copies > 0;
  const ready = url !== null;

  useEffect(() => {
    if (!copies) return;
    const timer = window.setTimeout(() => setCopies(0), 1200);
    return () => window.clearTimeout(timer);
  }, [copies]);

  const copy = async () => {
    if (!url) return;
    const ok = await copyText(url);
    if (ok) setCopies((n) => n + 1);
    else toast('Не получилось скопировать ссылку', 'error');
  };

  return (
    <button
      type="button"
      disabled={!ready}
      onClick={() => void copy()}
      aria-label={ready ? `Скопировать ссылку: ${full}` : loading ? `${full}: загружается` : `${full}: нет ссылки`}
      title={ready ? (copied ? 'Скопировано' : `Скопировать: ${full}`) : loading ? full : `Нет ссылки на ${full}`}
      className={cx(
        'group flex w-[4.9rem] shrink-0 flex-col items-center rounded-xl px-1 py-2 text-center transition',
        ready ? 'cursor-pointer hover:bg-fg/5 active:scale-95' : 'cursor-default',
      )}
    >
      <span
        className={cx(
          'flex h-11 w-11 items-center justify-center rounded-full transition-all duration-200',
          copied && 'bg-accent/20 text-accent ring-1 ring-accent/40',
        )}
      >
        {copied ? (
          <Icon name="check" size={22} stroke={2.6} />
        ) : (
          <ServiceIcon
            service={service}
            size={38}
            className={cx(
              'block !align-baseline transition-all duration-200',
              ready ? 'opacity-100' : 'opacity-25 grayscale',
            )}
          />
        )}
      </span>
      <span
        className={cx(
          'mt-1.5 block w-full truncate text-[11px] transition-colors duration-200',
          copied
            ? 'font-medium text-accent'
            : ready
              ? 'text-fg/85'
              : loading
                ? 'text-dim'
                : 'text-dim/50',
        )}
      >
        {copied ? 'Скопировано' : label}
      </span>
      <span role="status" className="sr-only">{copied ? `Ссылка ${full} скопирована` : ''}</span>
    </button>
  );
}

/** Strip `@handle` mentions and punctuation/parentheses before extracting up to 2 avatar initials. */
export function chatInitials(title: string): string {
  const cleanTitle = title.replace(/@\S+/g, '').replace(/[^\p{L}\p{N}\s]+/gu, ' ').trim();
  return cleanTitle.split(/\s+/).slice(0, 2).map((w) => Array.from(w)[0] ?? '').join('').toLocaleUpperCase('ru') || '?';
}

/** A chat of the bot: its picture (or its letters on a colour of its own), its name, what it is. */
export function ChatTile({ chat, disabled, onClick }: { chat: TelegramChat; disabled?: boolean; onClick: () => void }) {
  const mine = chat.kind === 'private';
  const [loadedPhotoUrl, setLoadedPhotoUrl] = useState<string | null>(null);
  const [failedPhotoUrl, setFailedPhotoUrl] = useState<string | null>(null);
  const photoUrl = chat.photo ? `/api/telegram/chats/${chat.id}/photo?v=${encodeURIComponent(chat.photo)}` : null;
  const showPhoto = Boolean(photoUrl && failedPhotoUrl !== photoUrl);
  const photoLoaded = Boolean(showPhoto && loadedPhotoUrl === photoUrl);
  const letters = chatInitials(chat.title);
  return (
    <button type="button" disabled={disabled} onClick={onClick} title={`Отправить: ${chat.title}`} className="flex w-[4.75rem] shrink-0 flex-col items-center rounded-xl px-1 py-2 text-center transition hover:bg-fg/5 active:bg-fg/10 disabled:pointer-events-none disabled:opacity-40">
      <span
        className="relative flex h-[52px] w-[52px] items-center justify-center overflow-hidden rounded-full text-base font-semibold text-white"
        style={{ background: `hsl(${(chat.id * 67) % 360} 45% 42%)` }}
      >
        <span aria-hidden={photoLoaded || undefined}>{letters}</span>
        {showPhoto && photoUrl && (
          <img
            src={photoUrl}
            alt=""
            onLoad={() => setLoadedPhotoUrl(photoUrl)}
            onError={() => setFailedPhotoUrl(photoUrl)}
            className={cx(
              'absolute inset-0 h-full w-full object-cover transition-opacity duration-150',
              photoLoaded ? 'opacity-100' : 'opacity-0',
            )}
          />
        )}
      </span>
      <span className="mt-1.5 block w-full truncate text-xs">{mine ? 'Мне' : chat.title}</span>
      <span className="block text-[11px] text-dim">{KIND[chat.kind] ?? 'чат'}</span>
    </button>
  );
}
