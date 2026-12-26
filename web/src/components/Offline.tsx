import { useEffect, useState } from 'react';
import type { TrackOut } from '../api/types';
import { fmtSize, percent, tracksWord } from '../lib/format';
import { useHeard } from '../lib/heard';
import { estimateDeviceStorage } from '../lib/nativeIosFs';
import {
  dropList,
  keepList,
  offlineSupported,
  retryFailedInList,
  sizeOf,
  syncList,
  useDeviceRoom,
  useDownloadedPlaylist,
  useKept,
  useKeptList,
  useKeptListDetails,
} from '../lib/offline';
import { useHubReachable } from '../lib/reach';
import { confirmDialog, toast } from '../lib/ui';
import { Icon } from './Icon';
import { Button, Cover, Notice, ProgressBar, Sheet, Spinner, cx, iconButtonClass } from './ui';

/** The mark of a list's bar that keeps the list on the device (`lib/offline.ts`): a tap fetches its tracks, so they
 * play without the network; tapping an active or downloaded list opens its live progress and storage sheet. */
export function OfflineButton({ listKey, title, to, tracks }: { listKey: string; title: string; to: string; tracks: readonly TrackOut[] }) {
  const [sheetOpen, setSheetOpen] = useState(false);
  const st = useKeptList(listKey);
  const details = useKeptListDetails(listKey, sheetOpen);
  const online = useHubReachable();
  const room = useDeviceRoom();

  useEffect(() => {
    if (st.kept && tracks.length > 0) void syncList(listKey, title, tracks);
  }, [st.kept, listKey, title, tracks]);

  if (!offlineSupported() || (!tracks.length && !st.kept)) return null;

  const tap = async () => {
    if (!st.kept) {
      const est = await estimateDeviceStorage();
      const need = sizeOf(tracks);
      const free = est?.quota != null ? est.quota - (est.usage ?? 0) : null;
      if (free != null && need > free && !(await confirmDialog({
        title: `«${title}» может не поместиться`,
        body: `Нужно около ${fmtSize(need)}, а на устройстве свободно ещё около ${fmtSize(Math.max(0, free))}. Скачается, сколько поместится.`,
        okLabel: 'Скачать',
      }))) return;
      await keepList(listKey, title, to, tracks);
      toast('Скачиваю на устройство — нажмите на значок загрузки, чтобы смотреть прогресс', 'info');
      return;
    }
    setSheetOpen(true);
  };

  const handleDrop = async () => {
    const cancelling = details.busy;
    if (await confirmDialog({
      title: cancelling
        ? `Отменить загрузку «${title}» и удалить скачанное?`
        : `Удалить «${title}» с устройства?`,
      body: cancelling
        ? 'Загрузка остановится, а уже сохранённые треки этого списка удалятся с телефона. Сам список останется в медиатеке.'
        : 'Сам список останется в медиатеке, но сохранённые треки этого списка удалятся с телефона.',
      okLabel: cancelling ? 'Отменить и удалить' : 'Удалить',
      danger: true,
    })) {
      setSheetOpen(false);
      await dropList(listKey);
    }
  };

  const busy = st.kept && st.busy;
  const partial = st.kept && !st.busy && st.done < st.total;
  const ratio = st.total > 0 ? st.done / st.total : 0;
  const badgeText = st.total <= 99 ? `${st.done}/${st.total}` : `${percent(ratio)}%`;

  const label = !st.kept
    ? 'Скачать на устройство: слушать без сети'
    : busy
      ? `Скачивается: ${st.done} из ${st.total}. Нажмите, чтобы открыть прогресс`
      : partial
        ? `На устройстве ${st.done} из ${st.total}${st.failed ? ` — ${st.failed} не скачалось` : ''}. Нажмите для подробностей`
        : `На устройстве (${st.done} из ${st.total}). Нажмите для управления`;

  return (
    <>
      <span className="inline-flex shrink-0 items-center">
        <button
          type="button"
          onClick={() => void tap()}
          title={label}
          aria-label={label}
          aria-pressed={st.kept}
          aria-busy={busy || undefined}
          className={busy
            ? 'inline-flex h-9 shrink-0 items-center gap-1.5 rounded-full bg-accent/15 px-2.5 text-xs font-semibold text-accent transition-[transform,background-color] duration-150 hover:bg-accent/25 active:scale-95'
            : iconButtonClass(cx(
              '!h-10 !w-10',
              !st.kept && 'text-muted hover:text-fg',
            ))}
        >
          {busy ? (
            <>
              <span className="relative flex size-4.5 shrink-0 items-center justify-center text-accent" aria-hidden="true">
                <svg viewBox="0 0 24 24" className="hm-spin absolute inset-0 size-4.5" fill="none">
                  <circle cx="12" cy="12" r="10" stroke="currentColor" strokeOpacity="0.24" strokeWidth="2.4" />
                  <path d="M12 2a10 10 0 0 1 10 10" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" />
                </svg>
                <svg viewBox="0 0 16 16" className="size-3" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M8 3.6v8.6m-3.5-3.5L8 12.2l3.5-3.5" />
                </svg>
              </span>
              <span className="tabular-nums">{badgeText}</span>
            </>
          ) : st.kept ? (
            <span
              className={cx(
                'inline-flex size-5 shrink-0 items-center justify-center rounded-full',
                partial ? 'bg-warn text-bg' : 'bg-accent text-on-accent',
              )}
              aria-hidden="true"
            >
              <svg viewBox="0 0 16 16" className="size-full" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                <path d="M8 3.6v8.6m-3.5-3.5L8 12.2l3.5-3.5" />
              </svg>
            </span>
          ) : (
            <Icon name="download" size={20} />
          )}
        </button>
      </span>

      <Sheet
        open={sheetOpen && st.kept}
        onClose={() => setSheetOpen(false)}
        title={`Загрузка · ${title}`}
        footer={
          <div className="flex flex-wrap items-center justify-between gap-2">
            {details.failed > 0 && online && (
              <Button
                small
                variant="primary"
                icon="refresh"
                onClick={() => {
                  if (tracks.length > 0) void syncList(listKey, title, tracks);
                  retryFailedInList(listKey);
                }}
              >
                Повторить нескачанные ({details.failed})
              </Button>
            )}
            <Button
              small
              variant="danger"
              icon="trash"
              className="ml-auto"
              onClick={() => void handleDrop()}
            >
              {details.busy ? 'Отменить загрузку и удалить' : 'Удалить с устройства'}
            </Button>
          </div>
        }
      >
        <div className="space-y-4 py-1">
          <div className="space-y-2.5 rounded-2xl bg-raised/70 p-3.5">
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-sm font-semibold text-fg">
                {details.busy
                  ? 'Загружается на устройство'
                  : details.done >= details.total && details.total > 0
                    ? 'Полностью на устройстве'
                    : 'Частично на устройстве'}
              </span>
              <span className="text-sm font-bold text-accent tabular-nums">
                {percent(details.total > 0 ? details.done / details.total : 0)}%
              </span>
            </div>
            <ProgressBar
              value={details.total > 0 ? details.done / details.total : 0}
              label="Прогресс загрузки плейлиста"
              className="h-2"
            />
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted tabular-nums">
              <span>
                Скачано {details.done.toLocaleString('ru-RU')} из {details.total.toLocaleString('ru-RU')}
              </span>
              <span>
                {details.bytes > 0 ? fmtSize(details.bytes) : '0 МБ'}
                {details.queued > 0 ? ` · в очереди ${details.queued.toLocaleString('ru-RU')}` : ''}
              </span>
            </div>
          </div>

          {!online && details.done < details.total && (
            <Notice kind="info">Нет связи с сервером — загрузка продолжится автоматически, когда интернет вернётся.</Notice>
          )}
          {room.full && (
            <Notice kind="warn">На устройстве закончилось свободное место — освободите память, чтобы докачать оставшиеся треки.</Notice>
          )}
          {room.limitReached && !room.full && (
            <Notice kind="info">Достигнут ваш лимит офлайн-хранилища (раздел «Меню → Офлайн»).</Notice>
          )}

          {details.activeTracks.length > 0 && (
            <section className="space-y-2">
              <h3 className="px-1 text-xs font-semibold uppercase tracking-wider text-muted">
                Сейчас загружается ({details.activeTracks.length})
              </h3>
              <ul className="divide-y divide-fg/5 overflow-hidden rounded-xl bg-raised/50">
                {details.activeTracks.map((t) => (
                  <li key={t.ref} className="flex items-center gap-3 px-3 py-2">
                    <Cover src={t.cover_small_url || t.cover_url} size={36} />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sm font-medium text-fg">{t.title}</div>
                      <div className="truncate text-xs text-muted">{t.artist}</div>
                    </div>
                    <Spinner size={15} className="shrink-0 text-accent" />
                  </li>
                ))}
              </ul>
            </section>
          )}

          {details.failedTracks.length > 0 && (
            <section className="space-y-2">
              <h3 className="px-1 text-xs font-semibold uppercase tracking-wider text-warn">
                Не удалось скачать ({tracksWord(details.failed)})
              </h3>
              <ul className="divide-y divide-fg/5 overflow-hidden rounded-xl bg-raised/50">
                {details.failedTracks.slice(0, 8).map(({ ref, track, reason }) => (
                  <li key={ref} className="flex items-center gap-3 px-3 py-2">
                    <Cover src={track?.cover_small_url || track?.cover_url} size={34} />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sm font-medium text-fg">
                        {track ? track.title : ref}
                      </div>
                      <div className="truncate text-xs text-warn">
                        {track ? `${track.artist} · ` : ''}{reason}
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
              {details.failedTracks.length > 8 && (
                <p className="px-1 text-xs text-dim">
                  И ещё {(details.failedTracks.length - 8).toLocaleString('ru-RU')} — нажмите «Повторить нескачанные» ниже.
                </p>
              )}
            </section>
          )}

          {details.busy && (
            <p className="px-1 text-xs text-dim">
              Пока открыто приложение, экран не гаснет автоматически, чтобы весь плейлист докачался без пауз.
            </p>
          )}
        </div>
      </Sheet>
    </>
  );
}

export function DownloadedPlaylist({ path, count }: { path: string; count?: number }) {
  const downloaded = useDownloadedPlaylist(path, count);
  if (!downloaded) return null;
  return <span role="img" aria-label="Скачано на устройство" title="Скачано на устройство" className="inline-flex size-3 shrink-0 rounded-full bg-accent text-on-accent">
    <svg viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
      <path d="M8 3.6v8.6m-3.5-3.5L8 12.2l3.5-3.5" />
    </svg>
  </span>;
}

/** A small mark at a track kept on the device. */
export function KeptMark({ refId, libraryId, className }: { refId: string; libraryId?: number | null; className?: string }) {
  const kept = useKept(refId, libraryId);
  if (!kept) return null;
  return (
    <span title="На устройстве: играет без сети" aria-label="На устройстве" className={cx('flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full bg-accent text-on-accent', className)}>
      <Icon name="download" size={9} stroke={3.4} />
    </span>
  );
}

/** A track cannot play now: there is no network and it is not on the device (kept, or heard lately). */
export function useUnreachable(refId: string, libraryId?: number | null): boolean {
  const online = useHubReachable();
  const kept = useKept(refId, libraryId);
  const heard = useHeard(refId, libraryId);
  return !online && !kept && !heard;
}
