import { useEffect, useState } from 'react';
import { Icon } from '../components/Icon';
import { Badge, Button, ChoicePills, Empty, Notice, PageHeader, SectionCard, Spinner, SwitchVisual } from '../components/ui';
import { fmtSize, plural, tracksWord } from '../lib/format';
import { api } from '../api/client';
import { clearHeard, HEARD_LIMITS_GB, setHeardLimit, useHeardUsage } from '../lib/heard';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { estimateDeviceStorage } from '../lib/nativeIosFs';
import { clearOffline, dropList, keepLiked, offlineSupported, useDeviceRoom, useKeptLists, useLikedKept } from '../lib/offline';
import {
  auditReasonLabel,
  clearOfflineAudit,
  OFFLINE_LIMITS_GB,
  setOfflineLimitGb,
  useOfflineAudit,
  useOfflineLimitGb,
} from '../lib/offlineAudit';
import { attempt, confirmDialog, toast } from '../lib/ui';
import { useHubReachable } from '../lib/reach';
import {
  clampWaveReserveSize,
  estimateWaveReserveBytes,
  MAX_WAVE_RESERVE,
  refreshWaveReserve,
  setWaveReserveSize,
  useWaveReserve,
  WAVE_PRESETS,
} from '../lib/offlineWave';
import { Link, navigate } from '../lib/router';
import { hasOfflineWavePool, startOfflineWave } from '../lib/wave';
import { isDesktop } from '../lib/desktop';

function formatAuditDetail(
  detail: string | undefined,
  lists: readonly { key: string; title: string }[],
): string | null {
  if (!detail) return null;
  const trimmed = detail.trim();
  if (!trimmed) return null;
  const matched = lists.find((l) => l.key === trimmed);
  if (matched) return `«${matched.title}»`;
  if (trimmed === 'liked') return '«Любимое»';
  if (trimmed === 'wave' || trimmed === 'offline_wave' || trimmed === 'offline-wave') {
    return '«Офлайн-волна»';
  }
  if (trimmed === 'for_you' || trimmed === 'for-you' || trimmed.startsWith('for_you:') || trimmed.startsWith('for-you:')) {
    return '«Для вас»';
  }
  if (trimmed.startsWith('playlist:')) return 'Плейлист';
  if (trimmed.startsWith('album:')) return 'Альбом';
  if (trimmed.startsWith('artist:')) return 'Исполнитель';
  if (/^(lib|ym|sp|dz|nd):/i.test(trimmed)) return null;
  return trimmed;
}

function HeardCacheSection() {
  const heard = useHeardUsage();

  const clearCache = async () => {
    if (
      await confirmDialog({
        title: 'Очистить кеш прослушанного?',
        body: 'Треки, которые вы слушали, будут удалены с этого устройства. Скачанные плейлисты останутся.',
        okLabel: 'Очистить',
      })
    ) {
      await clearHeard();
    }
  };

  return (
    <SectionCard
      title="Кеш прослушанного"
      subtitle="Дослушанные треки и ♥ остаются на устройстве — включаются мгновенно и без сети."
      bodyClassName="space-y-3"
    >
      <ChoicePills
        wrap
        role="group"
        label="Размер кеша"
        value={String(Math.round(heard.limit / 2 ** 30))}
        onChange={(v) => setHeardLimit(Number(v))}
        options={HEARD_LIMITS_GB.map((gb) => ({
          value: String(gb),
          label: gb ? `${gb} ГБ` : 'Выключено',
        }))}
      />
      <p className="text-sm tabular-nums text-muted" role="status">
        {heard.count
          ? `${tracksWord(heard.committedCount)}${heard.count > heard.committedCount ? ` (+${heard.count - heard.committedCount} в предзапасе)` : ''} · ${fmtSize(heard.bytes)}${heard.limit ? ` из ${fmtSize(heard.limit)}` : ''}`
          : 'Пока пусто'}
      </p>
      {heard.count > 0 && (
        <Button small variant="secondary" icon="trash" onClick={() => void clearCache()}>
          Очистить кеш
        </Button>
      )}
    </SectionCard>
  );
}

function LikedOfflineSection({ online }: { online: boolean }) {
  const likedKept = useLikedKept();
  const [likedBusy, setLikedBusy] = useState(false);

  const toggleLiked = async () => {
    setLikedBusy(true);
    await attempt(() =>
      keepLiked(!likedKept, (need, free) =>
        confirmDialog({
          title: '«Любимое» может не поместиться',
          body: `Нужно около ${fmtSize(need)}, а на устройстве свободно ещё около ${fmtSize(free)}. Скачается, сколько поместится.`,
          okLabel: 'Скачать',
        }),
      ),
    );
    setLikedBusy(false);
  };

  return (
    <SectionCard
      title="Сохранено вручную"
      subtitle="Плейлисты и «Любимое» хранятся на устройстве даже без интернета."
      flush
    >
      <button
        type="button"
        role="switch"
        aria-checked={likedKept}
        aria-label="Скачивать «Любимое»"
        disabled={likedBusy || !online}
        onClick={() => void toggleLiked()}
        className="flex min-h-13.5 w-full items-center gap-3 px-4 py-3 text-left text-sm transition-colors duration-150 hover:bg-fg/[0.04] active:bg-fg/[0.08] disabled:pointer-events-none disabled:opacity-50"
      >
        <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-fg/[0.05] text-accent">
          <Icon name="heart" size={17} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block font-semibold text-fg">Скачивать «Любимое»</span>
          <span className="mt-0.5 block text-xs leading-snug text-muted">
            Все треки с ♥ на устройстве, новые докачиваются сами.
          </span>
        </span>
        <SwitchVisual checked={likedKept} disabled={likedBusy || !online} />
      </button>
    </SectionCard>
  );
}

function OfflineWaveCustomForm({
  customWaveInput,
  isCustomReserve,
  parsedCustom,
  currentSize,
  onInputChange,
  onSubmit,
}: {
  customWaveInput: string;
  isCustomReserve: boolean;
  parsedCustom: number | null;
  currentSize: number;
  onInputChange: (next: string) => void;
  onSubmit: () => void;
}) {
  return (
    <form
      className="flex flex-wrap items-center gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit();
      }}
    >
      <label className="sr-only" htmlFor="hm-custom-wave-size">
        Своё число треков офлайн-волны
      </label>
      <input
        id="hm-custom-wave-size"
        type="text"
        inputMode="numeric"
        pattern="[0-9]*"
        maxLength={3}
        placeholder={`Своё (1–${MAX_WAVE_RESERVE})`}
        value={customWaveInput}
        onChange={(e) => onInputChange(e.target.value.replace(/[^\d]/g, ''))}
        aria-label="Своё число треков офлайн-волны"
        className={`min-h-8.5 w-36 rounded-lg px-3 py-1.5 text-[13px] tabular-nums outline-none transition-colors pointer-coarse:min-h-10 ${
          isCustomReserve
            ? 'bg-accent/16 font-semibold text-accent ring-1 ring-inset ring-accent/45 placeholder:text-accent/60'
            : 'bg-raised/90 text-fg ring-1 ring-inset ring-line/60 placeholder:text-dim focus:ring-accent'
        }`}
      />
      {parsedCustom !== null && parsedCustom !== currentSize && (
        <Button small variant="primary" type="submit">
          Применить ({parsedCustom ? `${tracksWord(parsedCustom)} · ≈ ${fmtSize(estimateWaveReserveBytes(parsedCustom))}` : 'выключить'})
        </Button>
      )}
    </form>
  );
}

function OfflineWaveSection({ online, heardCount, keptTracks }: { online: boolean; heardCount: number; keptTracks: number }) {
  const reserve = useWaveReserve();
  const isCustomReserve = reserve.size > 0 && !WAVE_PRESETS.some((p) => p === reserve.size);
  const [customDraft, setCustomDraft] = useState<string | null>(null);
  const customWaveInput = customDraft ?? (isCustomReserve ? String(reserve.size) : '');

  const parsedCustom = (() => {
    const trimmed = customWaveInput.trim();
    if (!trimmed) return null;
    const n = Number(trimmed);
    if (!Number.isFinite(n) || n <= 0) return 0;
    return clampWaveReserveSize(n);
  })();

  const applyWaveSize = async (nextSize: number) => {
    const target = clampWaveReserveSize(nextSize);
    if (target === reserve.size) return;
    if (target > reserve.size) {
      const est = await estimateDeviceStorage();
      const free = est?.quota != null ? est.quota - (est.usage ?? 0) : null;
      const additionalNeed = Math.max(0, estimateWaveReserveBytes(target) - reserve.bytes);
      if (
        free != null
        && additionalNeed > free
        && !(await confirmDialog({
          title: 'Запас волны может не поместиться',
          body: `Для ${tracksWord(target)} нужно ещё около ${fmtSize(additionalNeed)}, а на устройстве свободно около ${fmtSize(Math.max(0, free))}. Скачается, сколько поместится.`,
          okLabel: 'Применить',
        }))
      ) {
        return;
      }
    }
    await setWaveReserveSize(target);
  };

  const submitCustomWave = async () => {
    const trimmed = customWaveInput.trim();
    if (!trimmed) return;
    const raw = Number(trimmed);
    if (!Number.isFinite(raw) || raw < 0) {
      toast(`Введите число от 1 до ${MAX_WAVE_RESERVE}`, 'info');
      return;
    }
    if (raw > MAX_WAVE_RESERVE) {
      toast(`Максимум для запаса волны — ${tracksWord(MAX_WAVE_RESERVE)}`, 'info');
    }
    const target = clampWaveReserveSize(raw);
    setCustomDraft(null);
    await applyWaveSize(target);
  };

  const canPlayOfflineWave = (reserve.ready > 0 || heardCount > 0 || keptTracks > 0) && hasOfflineWavePool();

  return (
    <SectionCard
      title="Офлайн-волна"
      subtitle={`Запас свежих треков для «Моей волны» без сети (до ${MAX_WAVE_RESERVE} треков).`}
      bodyClassName="space-y-3"
    >
      <div className="space-y-2">
        <ChoicePills
          wrap
          role="group"
          label="Размер запаса"
          value={isCustomReserve ? '' : String(reserve.size)}
          onChange={(v) => {
            setCustomDraft(null);
            void applyWaveSize(Number(v));
          }}
          options={WAVE_PRESETS.map((size) => ({
            value: String(size),
            label: size ? tracksWord(size) : 'Выключено',
          }))}
        />
        <OfflineWaveCustomForm
          customWaveInput={customWaveInput}
          isCustomReserve={isCustomReserve}
          parsedCustom={parsedCustom}
          currentSize={reserve.size}
          onInputChange={setCustomDraft}
          onSubmit={() => void submitCustomWave()}
        />
      </div>

      {reserve.size === 0 ? (
        <div className="space-y-2">
          <p className="text-sm text-muted">
            Предзагрузка новых открытий выключена — без сети «Моя волна» играет по сохранённому кешу.
          </p>
          {canPlayOfflineWave && (
            <Button
              small
              variant="secondary"
              icon="play"
              onClick={() => {
                if (startOfflineWave()) navigate('/player', { overlay: !isDesktop() });
              }}
            >
              Слушать по кешу устройства
            </Button>
          )}
        </div>
      ) : (
        <>
          <p className="text-sm tabular-nums text-muted" role="status">
            Готово {reserve.ready} из {reserve.size} · {fmtSize(reserve.bytes)} (оценка ≈ {fmtSize(estimateWaveReserveBytes(reserve.size))})
            {reserve.pendingSkips > 0 && ` · ${tracksWord(reserve.pendingSkips)} ${plural(reserve.pendingSkips, ['удалится', 'удалятся', 'удалятся'])} через 5 мин`}
            {reserve.busy && ' · докачивается'}
          </p>
          {reserve.problem && <p className="text-sm text-muted">{reserve.problem}</p>}
          <div className="flex flex-wrap gap-2">
            {canPlayOfflineWave && (
              <Button
                small
                variant="secondary"
                icon="play"
                onClick={() => {
                  if (startOfflineWave()) navigate('/player', { overlay: !isDesktop() });
                }}
              >
                Слушать офлайн
              </Button>
            )}
            {online && reserve.ready < reserve.size && (
              <Button small icon="download" busy={reserve.busy} onClick={() => void refreshWaveReserve(true)}>
                Пополнить запас
              </Button>
            )}
          </div>
        </>
      )}
    </SectionCard>
  );
}

function KeptListsSection({
  online,
  room,
}: {
  online: boolean;
  room: { usage?: number; quota?: number } | null;
}) {
  const kept = useKeptLists();
  const device = useDeviceRoom();
  const offlineLimitGb = useOfflineLimitGb();

  if (!offlineSupported()) {
    return (
      <Notice kind="info">
        Скачивание плейлистов и офлайн-режим доступны в мобильном приложении HomeMusic для iPhone и Android.
      </Notice>
    );
  }

  if (!kept.lists.length) {
    return (
      <SectionCard title="Скачанные списки">
        <Empty
          icon="download"
          title="Нет скачанных плейлистов"
          text="Нажмите значок загрузки на плейлисте или в «Любимом», чтобы слушать без сети."
        />
      </SectionCard>
    );
  }

  return (
    <div className="space-y-3">
      {!online && (
        <Notice kind="info">Сети нет: играет то, что скачано. Недостающее докачается, когда сеть вернётся.</Notice>
      )}
      {device.full && (
        <Notice kind="warn">
          На устройстве кончилось свободное место{device.quota ? ` (${fmtSize(device.quota)})` : ''}. Остальное не скачивается — уберите с устройства список, который не нужен без сети.
        </Notice>
      )}
      {device.limitReached && !device.full && offlineLimitGb > 0 && (
        <Notice kind="info">
          Достигнут ваш лимит скачанного ({offlineLimitGb} ГБ) — новые треки не загружаются. Увеличьте лимит или уберите лишний список.
        </Notice>
      )}
      {device.lost > 0 && !device.full && (
        <Notice kind="info">Браузер сам удалил с устройства {tracksWord(device.lost)} — они скачиваются заново.</Notice>
      )}
      <SectionCard title="Скачанные списки" flush>
        <ul className="divide-y divide-line/50">
          {kept.lists.map((l) => {
            const st = kept.stateOf(l);
            return (
              <li key={l.key} className="flex min-h-16 items-center gap-3 pl-4 pr-2">
                <Link to={l.to} className="min-w-0 flex-1 py-2">
                  <span className="block truncate font-semibold text-fg">{l.title}</span>
                  <span className={`block truncate text-[13px] ${st.failed && !st.busy ? 'text-warn' : 'text-muted'}`}>
                    {st.done === st.total ? tracksWord(st.total) : `${st.done} из ${st.total}`}
                    {' · '}
                    {fmtSize(kept.sizeOf(l))}
                    {st.busy ? ' · скачивается' : st.failed ? ` · ${st.failed} не скачалось` : ''}
                  </span>
                </Link>
                {st.busy && <Spinner size={16} className="text-accent" />}
                <button
                  type="button"
                  onClick={() => void dropList(l.key)}
                  aria-label={`Убрать «${l.title}» с устройства`}
                  title="Убрать с устройства"
                  className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-muted hover:text-danger"
                >
                  <Icon name="trash" size={18} />
                </button>
              </li>
            );
          })}
        </ul>
      </SectionCard>
      {room?.quota ? (
        <p className="px-1 text-xs text-dim">
          Музыка занимает {fmtSize(room.usage ?? 0)} — свободно ещё около {fmtSize(Math.max(0, room.quota - (room.usage ?? 0)))}.
        </p>
      ) : null}
    </div>
  );
}

function OfflineAuditSection({ lists }: { lists: readonly { key: string; title: string }[] }) {
  const audit = useOfflineAudit();

  return (
    <SectionCard flush>
      <details className="group">
        <summary className="flex min-h-13 cursor-pointer list-none items-center justify-between gap-3 px-4 py-3 text-sm font-semibold text-fg transition-colors hover:bg-fg/[0.04] [&::-webkit-details-marker]:hidden">
          <span className="flex min-w-0 items-center gap-2">
            <span>История обновления кеша</span>
            <Badge tone="muted">{audit.length}</Badge>
          </span>
          <Icon name="chevron" size={16} className="shrink-0 text-dim transition-transform duration-150 group-open:rotate-90" />
        </summary>
        <div className="space-y-2 border-t border-line/50 px-4 py-3">
          {audit.length > 0 && (
            <div className="flex justify-end">
              <button type="button" onClick={clearOfflineAudit} className="text-xs text-muted hover:text-fg">
                Очистить
              </button>
            </div>
          )}
          {audit.length === 0 ? (
            <p className="text-sm text-muted">Потерь и очисток не зафиксировано — все скачанные файлы на месте.</p>
          ) : (
            <ul className="space-y-1.5 text-xs text-muted">
              {audit.slice(0, 10).map((e, idx) => {
                const detailLabel = formatAuditDetail(e.detail, lists);
                return (
                  <li key={`${e.at}-${idx}`} className="flex flex-wrap items-baseline justify-between gap-x-2 border-b border-fg/5 pb-1.5 last:border-0 last:pb-0">
                    <span className={e.reason === 'ios_evicted' || e.reason === 'quota_full' ? 'text-warn' : 'text-fg/85'}>
                      {auditReasonLabel(e.reason)} · {tracksWord(e.count)}{detailLabel ? ` (${detailLabel})` : ''}
                    </span>
                    <span className="tabular-nums text-dim">
                      {new Date(e.at).toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </details>
    </SectionCard>
  );
}

/** «Офлайн» (from «Меню»): what is on this device and what the Hub keeps. */
export function OfflineContent({ className = 'space-y-5' }: { className?: string }) {
  const kept = useKeptLists();
  const offlineLimitGb = useOfflineLimitGb();
  const heard = useHeardUsage();
  const server = useHubQuery({
    queryKey: qk.system.offline('listen-storage'),
    queryFn: (s) => api.listenStorage(s),
  });
  const reserve = useWaveReserve();
  const online = useHubReachable();
  const [room, setRoom] = useState<{ usage?: number; quota?: number } | null>(null);

  useEffect(() => {
    void estimateDeviceStorage().then((est) => {
      if (est) setRoom(est);
    });
  }, [kept.bytes, reserve.bytes, heard.bytes]);

  const clear = async () => {
    if (
      await confirmDialog({
        title: 'Убрать всё с устройства?',
        body: 'Скачанные плейлисты и запас волны будут удалены с этого устройства.',
        okLabel: 'Убрать всё',
        danger: true,
      })
    ) {
      await Promise.all([clearOffline(), setWaveReserveSize(0)]);
    }
  };

  return (
    <div className={className}>
      {offlineSupported() && (
        <>
          <HeardCacheSection />
          <LikedOfflineSection online={online} />
          <OfflineWaveSection online={online} heardCount={heard.count} keptTracks={kept.tracks} />
        </>
      )}

      <KeptListsSection online={online} room={room} />

      {offlineSupported() && (
        <>
          <SectionCard
            title="Лимит скачанных списков"
            subtitle="Ограничивает объём скачанных плейлистов и «Любимого» на устройстве."
          >
            <ChoicePills
              wrap
              role="group"
              label="Лимит скачанных списков"
              value={String(offlineLimitGb)}
              onChange={(v) => setOfflineLimitGb(Number(v))}
              options={OFFLINE_LIMITS_GB.map((gb) => ({
                value: String(gb),
                label: gb ? `${gb} ГБ` : 'Без лимита',
              }))}
            />
          </SectionCard>
          <OfflineAuditSection lists={kept.lists} />
        </>
      )}

      {server.data && (
        <SectionCard
          title="На сервере"
          subtitle={`Копии недавних треков хранятся ${server.data.keep_days} дн. для быстрой перемотки и повтора.`}
        >
          <p className="text-sm tabular-nums text-muted" role="status">
            {tracksWord(server.data.count)} · {fmtSize(server.data.bytes)} из {fmtSize(server.data.limit_bytes)}
          </p>
        </SectionCard>
      )}

      {(kept.lists.length > 0 || reserve.size > 0) && (
        <Button variant="danger" icon="trash" onClick={() => void clear()}>
          Убрать всё с устройства
        </Button>
      )}

      <p className="px-1 text-xs text-dim">
        Загрузка идёт, пока приложение открыто. Свёрнутое приложение телефон может остановить — тогда она продолжится, когда вы вернётесь и откроете список.
      </p>
    </div>
  );
}

export function OfflinePage() {
  const kept = useKeptLists();
  return (
    <div>
      <PageHeader title="Офлайн" back="/settings" sub={kept.tracks ? `${tracksWord(kept.tracks)} · ${fmtSize(kept.bytes)}` : undefined} />
      <OfflineContent className="space-y-5 px-4 pb-6" />
    </div>
  );
}
