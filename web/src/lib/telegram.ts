import { titleWithVersion } from './versionLabels';
import { useSyncExternalStore } from 'react';
import { api, apiSessionSignal, errorMessage } from '../api/client';
import { tracksWord } from './format';
import { attempt, toast } from './ui';

export interface TelegramStatus {
  configured: boolean;
  ready: boolean;
  bot_username?: string | null;
  chat_name?: string | null;
  /** «Отправить в Telegram» sends the track's text with it */
  with_lyrics?: boolean;
  /** Per-user quota (5..100) for tracks attached to a shared playlist or album */
  max_tracks?: number;
}

/** A chat the bot can send to. */
export interface TelegramChat {
  id: number;
  kind: string; // private / group / supergroup / channel
  title: string;
  /** the key of its picture (`/api/telegram/chats/{id}/photo`); none — no picture */
  photo?: string | null;
}

export interface ShareTrack {
  title: string;
  artist?: string | null;
  nd_song_id?: string | null;
  ref?: string | null;
  library_track_id?: number | null;
}

interface DeliveryOptions {
  withLyrics?: boolean | null;
  anonymous?: boolean;
  chat?: TelegramChat | null;
}

interface SetupState {
  open: boolean;
  /** the tracks to send once the bot is ready */
  pending: ShareTrack[];
  options: Omit<DeliveryOptions, 'chat'>;
}

let state: SetupState = { open: false, pending: [], options: {} };
const subs = new Set<() => void>();
const set = (next: SetupState) => {
  state = next;
  subs.forEach((f) => f());
};
const subscribe = (cb: () => void) => {
  subs.add(cb);
  return () => void subs.delete(cb);
};

export const useTelegramSetup = (): SetupState => useSyncExternalStore(subscribe, () => state, () => state);
export const openTelegramSetup = (pending: ShareTrack[] = [], options: SetupState['options'] = {}) => set({ open: true, pending, options });
export const closeTelegramSetup = () => set({ open: false, pending: [], options: {} });

let sending = false;

/** Sends the files (the bot is ready): one by one, so a big selection neither times out nor trips Telegram's limits.
 * `chat`: one of the bot's chats; none — the private chat with the user. */
export async function deliverToTelegram(tracks: readonly ShareTrack[], { withLyrics = null, anonymous = false, chat = null }: DeliveryOptions = {}): Promise<void> {
  if (!tracks.length) return;
  const session = apiSessionSignal();
  const to = chat && chat.kind !== 'private' ? `в «${chat.title}»` : 'в Telegram';
  const chatId = chat?.kind === 'private' ? null : chat?.id ?? null;
  if (sending) return void toast('Предыдущая отправка в Telegram ещё идёт', 'info', undefined, true);
  const settings = { with_lyrics: withLyrics, chat: chatId, anonymous };
  const send = (track: ShareTrack) => api.telegramSend({ nd_song_id: track.nd_song_id ?? null, ref: track.ref ?? null, ...settings });
  sending = true;
  try {
    if (tracks.length === 1) {
      const r = await attempt(() => send(tracks[0]));
      if (r && !session.aborted) {
        const shownTitle = titleWithVersion(r.title, tracks[0], r.version_label ?? undefined);
        if (r.queued) {
          toast(`Скачиваю — отправлю ${to} сам`, 'info', undefined, true, {
            brand: 'telegram',
            sub: `«${shownTitle}»`,
          });
        } else {
          const details = [
            `«${shownTitle}»`,
            r.lyrics ? 'с текстом' : null,
            r.light ? 'сжато до 50 МБ' : null,
          ].filter(Boolean).join(' · ');
          toast(`Отправлено ${to}`, 'success', undefined, true, {
            brand: 'telegram',
            sub: details,
          });
        }
      }
      return;
    }
    toast(`Отправляю ${to}: ${tracksWord(tracks.length)}…`, 'info', undefined, true, { brand: 'telegram' });
    let ok = 0;
    let queued = 0;
    let firstError = '';
    for (const t of tracks) {
      if (session.aborted) return;
      try {
        const res = await send(t);
        if (res.queued) queued++;
        else ok++;
      } catch (e) {
        firstError ||= `«${titleWithVersion(t.title, t)}»: ${errorMessage(e)}`;
      }
    }
    if (session.aborted) return;
    if (ok + queued === tracks.length) {
      if (queued > 0 && ok > 0) {
        toast(`Отправлено ${to}: ${tracksWord(ok)}`, 'success', undefined, true, {
          brand: 'telegram',
          sub: `Ещё ${tracksWord(queued)} скачиваются и уйдут сами`,
        });
      } else if (queued > 0) {
        toast(`Скачиваю ${tracksWord(queued)} — отправлю ${to} сам`, 'info', undefined, true, { brand: 'telegram' });
      } else {
        toast(`Отправлено ${to}: ${tracksWord(ok)}`, 'success', undefined, true, { brand: 'telegram' });
      }
    } else {
      toast(`Отправлено ${ok + queued} из ${tracks.length}`, ok + queued ? 'info' : 'error', undefined, true, {
        brand: ok + queued ? 'telegram' : undefined,
        sub: firstError,
      });
    }
  } finally {
    sending = false;
  }
}

/** Sends a Hub playlist to Telegram: cover + buttons (0 tracks), single audio + buttons (1 track),
 * or batched audio media groups (`<= 10` tracks per group, up to the user's `5..100` quota). */
export async function deliverPlaylistToTelegram(
  playlistId: string,
  name: string,
  trackIds: readonly number[],
  { anonymous = false, chat = null }: Omit<DeliveryOptions, 'withLyrics'> = {},
): Promise<void> {
  const session = apiSessionSignal();
  const to = chat && chat.kind !== 'private' ? `в «${chat.title}»` : 'в Telegram';
  const chatId = chat?.kind === 'private' ? null : chat?.id ?? null;
  if (sending) return void toast('Предыдущая отправка ещё идёт', 'info', undefined, true, { brand: 'telegram' });
  sending = true;
  try {
    if (trackIds.length > 1) {
      toast(`Отправляю ${to}: ${tracksWord(trackIds.length)}…`, 'info', undefined, true, { brand: 'telegram', sub: `Плейлист «${name}»` });
    }
    const r = await attempt(() => api.telegramSendPlaylist({
      playlist_id: playlistId,
      track_ids: [...trackIds],
      chat: chatId,
      anonymous,
    }));
    if (r && !session.aborted) {
      const sub = [`Плейлист «${r.name}»`, r.tracks_sent > 0 ? tracksWord(r.tracks_sent) : null, r.light ? 'сжато до 50 МБ' : null]
        .filter(Boolean)
        .join(' · ');
      toast(`Отправлено ${to}`, 'success', undefined, true, { brand: 'telegram', sub });
    }
  } finally {
    sending = false;
  }
}

/** Sends an album (catalog release or library album) to Telegram with 0..max_tracks selected tracks. */
export async function deliverAlbumToTelegram(
  target: { albumRef?: string | null; ndAlbumId?: string | null },
  name: string,
  trackIds: readonly number[],
  { anonymous = false, chat = null }: Omit<DeliveryOptions, 'withLyrics'> = {},
): Promise<void> {
  const session = apiSessionSignal();
  const to = chat && chat.kind !== 'private' ? `в «${chat.title}»` : 'в Telegram';
  const chatId = chat?.kind === 'private' ? null : chat?.id ?? null;
  if (sending) return void toast('Предыдущая отправка ещё идёт', 'info', undefined, true, { brand: 'telegram' });
  sending = true;
  try {
    if (trackIds.length > 1) {
      toast(`Отправляю ${to}: ${tracksWord(trackIds.length)}…`, 'info', undefined, true, { brand: 'telegram', sub: `Альбом «${name}»` });
    }
    const r = await attempt(() => api.telegramSendAlbum({
      album_ref: target.albumRef ?? null,
      nd_album_id: target.ndAlbumId ?? null,
      track_ids: [...trackIds],
      chat: chatId,
      anonymous,
    }));
    if (r && !session.aborted) {
      const sub = [`Альбом «${r.name}»`, r.tracks_sent > 0 ? tracksWord(r.tracks_sent) : null, r.light ? 'сжато до 50 МБ' : null]
        .filter(Boolean)
        .join(' · ');
      toast(`Отправлено ${to}`, 'success', undefined, true, { brand: 'telegram', sub });
    }
  } finally {
    sending = false;
  }
}

