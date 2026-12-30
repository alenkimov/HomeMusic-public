import { useState, type ReactNode } from 'react';
import { api } from '../api/client';
import { useHubQuery } from '../lib/query';
import { rememberSnapshot } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import type { TelegramChat, TelegramStatus } from '../lib/telegram';
import { attempt } from '../lib/ui';
import { Icon } from './Icon';
import { ServiceIcon } from './ServiceBadge';
import { Notice, Spinner, cx } from './ui';

const KIND: Record<string, string> = { private: 'личный чат', group: 'группа', supergroup: 'группа', channel: 'канал' };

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
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      title={`Отправить: ${chat.title}`}
      className="flex w-[4.75rem] shrink-0 flex-col items-center rounded-xl px-1 py-2 text-center transition hover:bg-fg/5 active:bg-fg/10 disabled:pointer-events-none disabled:opacity-40"
    >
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

/** Shared Telegram status query + reachability state for share sheets. */
export function useTelegramShareStatus() {
  const online = useHubReachable();
  const stQuery = useHubQuery({
    queryKey: qk.system.telegram(),
    queryFn: (s) => api.telegram(s),
    keep: 'telegram',
    staleTime: 60_000,
  });
  const stOfflineError = !online && !stQuery.data && Boolean(stQuery.error);
  const st: TelegramStatus | null = stQuery.data ?? (stQuery.error && online ? { configured: false, ready: false } : null);
  return { online, stQuery, st, stOfflineError };
}

/** Shared Telegram chat carousel, refresh button, bot-setup CTA, and offline guard used across share sheets. */
export function TelegramShareSection({
  heading,
  offlineNotice,
  online,
  st,
  stOfflineError,
  onOpenSetup,
  onSendChat,
  children,
}: {
  heading: string;
  offlineNotice: string;
  online: boolean;
  st: TelegramStatus | null;
  stOfflineError: boolean;
  onOpenSetup: () => void;
  onSendChat: (chat: TelegramChat) => void;
  children?: ReactNode;
}) {
  const [refreshing, setRefreshing] = useState(false);
  const chatsQuery = useHubQuery({
    queryKey: qk.system.telegramChats(),
    queryFn: (s) => api.telegramChats(s),
    enabled: Boolean(st?.ready),
    keep: 'telegram-chats',
    staleTime: 5 * 60_000,
  });
  const chats = chatsQuery.data ?? (chatsQuery.error ? [] : null);

  const refresh = async () => {
    setRefreshing(true);
    const r = await attempt(() => api.telegramChatsRefresh());
    setRefreshing(false);
    if (r) {
      chatsQuery.setData(r);
      rememberSnapshot('telegram-chats', r);
    }
  };

  return (
    <>
      <div className="px-4 pb-1 pt-3 text-xs text-muted">
        <ServiceIcon service="telegram" /> {heading}
      </div>
      {stOfflineError || (!online && !st) ? (
        <div className="px-4 py-2">
          <Notice>{offlineNotice}</Notice>
        </div>
      ) : !st ? (
        <div className="flex h-24 items-center px-4 text-muted"><Spinner size={16} /></div>
      ) : !st.configured ? (
        <p className="px-4 pb-2 text-sm text-muted">Бот Telegram недоступен. Его настраивает администратор Хаба.</p>
      ) : !st.ready ? (
        <button
          type="button"
          disabled={!online}
          onClick={onOpenSetup}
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
            {chats?.map((c) => <ChatTile key={c.id} chat={c} disabled={!online} onClick={() => onSendChat(c)} />)}
            {chats && (
              <button
                type="button"
                onClick={() => void refresh()}
                disabled={refreshing || !online}
                title="Обновить список чатов"
                className="flex w-[4.75rem] shrink-0 flex-col items-center rounded-xl px-1 py-2 text-center transition hover:bg-fg/5 disabled:opacity-45"
              >
                <span className="flex h-[52px] w-[52px] items-center justify-center rounded-full border border-dashed border-line text-muted">
                  {refreshing ? <Spinner size={16} /> : <Icon name="refresh" size={20} />}
                </span>
                <span className="mt-1.5 block w-full truncate text-xs text-muted">Обновить</span>
                <span className="block text-[11px] text-dim">чаты</span>
              </button>
            )}
          </div>
          {chats && chats.length < 2 && (
            <p className="px-4 pb-1 text-xs text-dim">
              Группа появится здесь, когда @{st.bot_username} станет её администратором и подтвердит ваше членство.
            </p>
          )}
          {children}
        </>
      )}
    </>
  );
}
