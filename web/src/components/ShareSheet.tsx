import { TrackTitle } from './TrackTitle';
import { useEffect, useMemo, useState } from 'react';
import { api } from '../api/client';
import { tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { rememberSnapshot } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { navigate } from '../lib/router';
import { copyText } from '../lib/share';
import { closeShare, LINKS_STALE_MS, trackLinksKey, usePrefetchPlayingLinks, useShare } from '../lib/shareTrack';
import { deliverToTelegram, openTelegramSetup, type ShareTrack, type TelegramChat } from '../lib/telegram';
import { toast } from '../lib/ui';
import { Icon } from './Icon';
import { ServiceIcon } from './ServiceBadge';
import { ChatTile, TelegramShareSection, chatInitials, useTelegramShareStatus } from './TelegramShareSection';
import { Checkbox, Cover, Sheet, cx } from './ui';

export { ChatTile, chatInitials };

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
  const { online, stQuery, st, stOfflineError } = useTelegramShareStatus();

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

  const linkSlots = useMemo(() => buildShareLinkSlots(linksQuery.data), [linksQuery.data]);

  const send = (chat: TelegramChat) => {
    closeShare();
    void deliverToTelegram(tracks, { withLyrics, anonymous, chat });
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

        <TelegramShareSection
          heading={`Отправить ${one ? 'файлом' : 'файлами'} в Telegram`}
          offlineNotice="Нет связи с сервером — отправка в Telegram и ссылки станут доступны онлайн."
          online={online}
          st={st}
          stOfflineError={stOfflineError}
          onOpenSetup={() => {
            closeShare();
            openTelegramSetup([...tracks], { anonymous });
          }}
          onSendChat={send}
        >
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
