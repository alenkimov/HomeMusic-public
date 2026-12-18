import { TrackTitle } from './TrackTitle';
import { useEffect, useMemo, useState } from 'react';
import { api } from '../api/client';
import { tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { rememberSnapshot } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { copyText } from '../lib/share';
import { closeShare, LINKS_STALE_MS, trackLinksKey, usePrefetchPlayingLinks, useShare } from '../lib/shareTrack';
import { deliverToTelegram, openTelegramSetup, type ShareTrack, type TelegramChat } from '../lib/telegram';
import { attempt, toast } from '../lib/ui';
import { ServiceIcon } from './ServiceBadge';
import { Icon } from './Icon';
import { Checkbox, Sheet, Spinner, cx } from './ui';

const KIND: Record<string, string> = { private: 'личный чат', group: 'группа', supergroup: 'группа', channel: 'канал' };

/** Fixed primary service slots shown immediately (muted grey until loaded, full color when available)
 * so the sheet height never shifts while links resolve. */
const BASE_SLOTS: ReadonlyArray<{ service: string; label: string; full: string }> = [
  { service: 'homemusic', label: 'HomeMusic', full: 'HomeMusic' },
  { service: 'spotify', label: 'Spotify', full: 'Spotify' },
  { service: 'yandex', label: 'Яндекс', full: 'Яндекс Музыка' },
  { service: 'ytm', label: 'YT Music', full: 'YouTube Music' },
  { service: 'deezer', label: 'Deezer', full: 'Deezer' },
];

const BASE_SET = new Set(BASE_SLOTS.map((s) => s.service));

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
  const stQuery = useHubQuery({
    queryKey: qk.system.telegram(),
    queryFn: (s) => api.telegram(s),
    keep: 'telegram',
    staleTime: 60_000,
  });
  const st = stQuery.data ?? (stQuery.error ? { configured: false, ready: false } : null);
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
    enabled: Boolean(one && linksKey),
    staleTime: LINKS_STALE_MS,
  });
  const linksLoaded = linksQuery.data !== undefined || linksQuery.error !== undefined;

  const [withLyricsOverride, setWithLyricsOverride] = useState<boolean | null>(null);
  const withLyrics = withLyricsOverride ?? Boolean(st?.with_lyrics);
  const [anonymous, setAnonymous] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const linkSlots = useMemo(() => {
    const urls = new Map<string, { url: string; title: string }>();
    if (linksQuery.data?.homemusic) {
      urls.set('homemusic', { url: linksQuery.data.homemusic, title: 'HomeMusic' });
    }
    for (const item of linksQuery.data?.links ?? []) {
      urls.set(item.service, { url: item.url, title: item.title });
    }
    const base = BASE_SLOTS.map((slot) => ({
      service: slot.service,
      label: slot.label,
      full: urls.get(slot.service)?.title ?? slot.full,
      url: urls.get(slot.service)?.url ?? null,
    }));
    const extras = (linksQuery.data?.links ?? [])
      .filter((item) => !BASE_SET.has(item.service))
      .map((item) => ({
        service: item.service,
        label: item.title,
        full: item.title,
        url: item.url,
      }));
    return [...base, ...extras];
  }, [linksQuery.data]);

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
        <div className={label}><ServiceIcon service="telegram" /> Отправить {one ? 'файлом' : 'файлами'} в Telegram</div>
        {!st ? (
          <div className="flex h-24 items-center px-4 text-muted"><Spinner size={16} /></div>
        ) : !st.configured ? (
          <p className="px-4 pb-2 text-sm text-muted">Бот Telegram недоступен. Его настраивает администратор Хаба.</p>
        ) : !st.ready ? (
          <button
            type="button"
            onClick={() => {
              closeShare();
              openTelegramSetup([...tracks], { anonymous });
            }}
            className="flex min-h-14 items-center gap-4 px-4 py-2 text-left transition hover:bg-fg/5"
          >
            <ServiceIcon service="telegram" size={22} />
            <span className="min-w-0 flex-1">
              <span className="block text-[15px]">Подключить Telegram</span>
              <span className="block text-[13px] text-muted">Откройте @{st.bot_username} и нажмите Start</span>
            </span>
          </button>
        ) : (
          <>
            <div className="flex gap-1 overflow-x-auto px-3 pb-1 pt-1">
              {!chats && <div className="flex h-24 items-center px-1 text-muted"><Spinner size={16} /></div>}
              {chats?.map((c) => <ChatTile key={c.id} chat={c} onClick={() => send(c)} />)}
              {chats && (
                <button type="button" onClick={() => void refresh()} disabled={refreshing} title="Обновить список чатов" className="flex w-[4.75rem] shrink-0 flex-col items-center rounded-xl px-1 py-2 text-center transition hover:bg-fg/5">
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
            <div className="no-scrollbar flex gap-1 overflow-x-auto px-3 pb-2 pt-1">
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
        'group flex w-[4.5rem] shrink-0 flex-col items-center rounded-xl px-1 py-2 text-center transition',
        ready ? 'cursor-pointer hover:bg-fg/5 active:scale-95' : 'cursor-default',
      )}
    >
      <span
        className={cx(
          'flex h-11 w-11 items-center justify-center rounded-full transition-all duration-200',
          copied
            ? 'bg-accent/20 text-accent'
            : ready
              ? 'bg-raised group-hover:bg-hover'
              : loading
                ? 'bg-raised/60'
                : 'bg-raised/35',
        )}
      >
        {copied ? (
          <Icon name="check" size={20} stroke={2.6} />
        ) : (
          <ServiceIcon
            service={service}
            size={22}
            className={cx(
              'block !align-baseline transition-all duration-200',
              ready
                ? service === 'homemusic' ? 'text-accent' : undefined
                : loading
                  ? 'opacity-35 grayscale'
                  : 'opacity-20 grayscale',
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

/** A chat of the bot: its picture (or its letters on a colour of its own), its name, what it is. */
export function ChatTile({ chat, onClick }: { chat: TelegramChat; onClick: () => void }) {
  const mine = chat.kind === 'private';
  const letters = chat.title.replace(/@\S+/g, '').trim().split(/\s+/).slice(0, 2).map((w) => Array.from(w)[0] ?? '').join('').toLocaleUpperCase('ru') || '?';
  return (
    <button type="button" onClick={onClick} title={`Отправить: ${chat.title}`} className="flex w-[4.75rem] shrink-0 flex-col items-center rounded-xl px-1 py-2 text-center transition hover:bg-fg/5 active:bg-fg/10">
      {chat.photo ? (
        <img src={`/api/telegram/chats/${chat.id}/photo?v=${encodeURIComponent(chat.photo)}`} alt="" className="h-[52px] w-[52px] rounded-full bg-raised object-cover" />
      ) : (
        <span className="flex h-[52px] w-[52px] items-center justify-center rounded-full text-base font-semibold text-white" style={{ background: `hsl(${(chat.id * 67) % 360} 45% 42%)` }}>
          {letters}
        </span>
      )}
      <span className="mt-1.5 block w-full truncate text-xs">{mine ? 'Мне' : chat.title}</span>
      <span className="block text-[11px] text-dim">{KIND[chat.kind] ?? 'чат'}</span>
    </button>
  );
}
