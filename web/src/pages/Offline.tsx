import { useEffect, useState, type CSSProperties } from 'react';
import { Icon } from '../components/Icon';
import { Badge, Button, ChoicePills, Empty, Notice, PageHeader, ProgressBar, SectionCard, Spinner, SwitchVisual, cx } from '../components/ui';
import { fmtSize, plural, tracksWord } from '../lib/format';
import { clearHeard, setHeardLimit, useHeardUsage } from '../lib/heard';
import { estimateDeviceStorage } from '../lib/nativeIosFs';
import { clearOffline, dropList, keepLiked, offlineSupported, useDeviceRoom, useKeptLists, useLikedKept } from '../lib/offline';
import {
  auditReasonLabel,
  clearOfflineAudit,
  setOfflineLimitGb,
  useOfflineAudit,
  useOfflineLimitGb,
} from '../lib/offlineAudit';
import { attempt, confirmDialog } from '../lib/ui';
import { useHubReachable } from '../lib/reach';
import {
  clampWaveReserveSize,
  estimateWaveReserveBytes,
  refreshWaveReserve,
  setWaveReserveSize,
  useWaveReserve,
} from '../lib/offlineWave';
import { Link, navigate } from '../lib/router';
import { hasOfflineWavePool, startOfflineWave } from '../lib/wave';
import { isDesktop } from '../lib/desktop';

const HEARD_STEPS_GB = [0, 2, 5, 15, 50] as const;

const WAVE_TRAVEL_OPTIONS = [
  { value: '0', label: 'Выкл' },
  { value: '30', label: '30 · ≈ 2 ч' },
  { value: '100', label: '100 · ≈ 6 ч' },
  { value: '250', label: '250 · в дорогу' },
] as const;

function nearestHeardStepIndex(gb: number): number {
  if (gb <= 0) return 0;
  let bestIdx = 1;
  let bestDist = Infinity;
  for (let i = 1; i < HEARD_STEPS_GB.length; i++) {
    const d = Math.abs(HEARD_STEPS_GB[i] - gb);
    if (d <= bestDist) {
      bestDist = d;
      bestIdx = i;
    }
  }
  return bestIdx;
}

function DeviceStorageMeterCard({
  keptBytes,
  heardBytes,
  reserveBytes,
  room,
}: {
  keptBytes: number;
  heardBytes: number;
  reserveBytes: number;
  room: { usage?: number; quota?: number } | null;
}) {
  const totalMusicBytes = keptBytes + heardBytes + reserveBytes;
  const freeBytes = room?.quota != null ? Math.max(0, room.quota - (room.usage ?? 0)) : null;
  const denom = Math.max(
    totalMusicBytes,
    room?.quota ? Math.min(room.quota, Math.max(totalMusicBytes * 1.35, 2 * 2 ** 30)) : totalMusicBytes || 1,
  );
  const segments = [
    { key: 'kept', label: 'Плейлисты', bytes: keptBytes, barClass: 'bg-accent', dotClass: 'bg-accent' },
    { key: 'heard', label: 'Авто-кеш', bytes: heardBytes, barClass: 'bg-info', dotClass: 'bg-info' },
    { key: 'wave', label: 'Волна', bytes: reserveBytes, barClass: 'bg-facet-3', dotClass: 'bg-facet-3' },
  ] as const;

  return (
    <SectionCard title="Память устройства" bodyClassName="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="text-xl font-bold tabular-nums text-fg">{fmtSize(totalMusicBytes)}</span>
        {freeBytes !== null && (
          <span className="text-xs tabular-nums text-muted">Свободно ≈ {fmtSize(freeBytes)}</span>
        )}
      </div>
      <div className="flex h-2.5 overflow-hidden rounded-full bg-fg/10" role="img" aria-label="Распределение памяти HomeMusic">
        {segments.map((seg) =>
          seg.bytes > 0 ? (
            <div
              key={seg.key}
              className={cx('h-full min-w-1.5 transition-[width] duration-300', seg.barClass)}
              style={{ width: `${(seg.bytes / denom) * 100}%` }}
            />
          ) : null,
        )}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1.5 text-xs tabular-nums text-muted">
        {segments.map((seg) => (
          <span key={seg.key} className="inline-flex items-center gap-1.5">
            <span className={cx('size-2 shrink-0 rounded-full', seg.dotClass)} aria-hidden="true" />
            <span>{seg.label} · {fmtSize(seg.bytes)}</span>
          </span>
        ))}
      </div>
    </SectionCard>
  );
}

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
  const currentGb = Math.round(heard.limit / 2 ** 30);
  const stepIdx = nearestHeardStepIndex(currentGb);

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
      right={
        <Badge tone={currentGb > 0 ? 'accent' : 'muted'} className="tabular-nums">
          {currentGb ? `${currentGb} ГБ` : 'Выключено'}
        </Badge>
      }
      bodyClassName="space-y-3"
    >
      <div>
        <input
          type="range"
          min={0}
          max={HEARD_STEPS_GB.length - 1}
          step={1}
          value={stepIdx}
          aria-label="Размер кеша прослушанного"
          aria-valuetext={currentGb ? `${currentGb} ГБ` : 'Выключено'}
          style={{ '--p': `${(stepIdx / (HEARD_STEPS_GB.length - 1)) * 100}%` } as CSSProperties}
          className="hm-range hm-settings-range w-full"
          onChange={(e) => setHeardLimit(HEARD_STEPS_GB[Number(e.target.value)] ?? 0)}
        />
        <div className="grid grid-cols-5 gap-1">
          {HEARD_STEPS_GB.map((gb) => (
            <button
              key={gb}
              type="button"
              onClick={() => setHeardLimit(gb)}
              className={cx(
                'min-h-8 rounded-lg px-1 text-center text-xs tabular-nums transition-colors pointer-coarse:min-h-11',
                currentGb === gb ? 'font-semibold text-accent' : 'text-dim hover:text-fg',
              )}
            >
              {gb ? `${gb} ГБ` : 'Выкл'}
            </button>
          ))}
        </div>
      </div>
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

function OfflineWaveSection({ online, heardCount, keptTracks }: { online: boolean; heardCount: number; keptTracks: number }) {
  const reserve = useWaveReserve();
  const selectedPreset = WAVE_TRAVEL_OPTIONS.some((o) => Number(o.value) === reserve.size) ? String(reserve.size) : '';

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

  const canPlayOfflineWave = (reserve.ready > 0 || heardCount > 0 || keptTracks > 0) && hasOfflineWavePool();

  return (
    <SectionCard
      title="Офлайн-волна"
      subtitle="Запас свежих открытий для «Моей волны» в дорогу без интернета."
      right={
        reserve.size > 0 && selectedPreset === '' ? (
          <Badge tone="accent" className="tabular-nums">
            {tracksWord(reserve.size)}
          </Badge>
        ) : undefined
      }
      bodyClassName="space-y-3"
    >
      <ChoicePills
        wrap
        role="group"
        label="Размер запаса"
        value={selectedPreset}
        onChange={(v) => void applyWaveSize(Number(v))}
        options={[...WAVE_TRAVEL_OPTIONS]}
      />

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

function KeptListsSection({ online }: { online: boolean }) {
  const kept = useKeptLists();
  const device = useDeviceRoom();

  const removeList = async (l: { key: string; title: string }) => {
    if (
      await confirmDialog({
        title: `Убрать «${l.title}» с устройства?`,
        body: 'Скачанные файлы удалятся только с этого устройства. В вашей медиатеке список останется.',
        okLabel: 'Убрать',
        danger: true,
      })
    ) {
      await dropList(l.key);
    }
  };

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
                  {st.busy && st.total > 0 && (
                    <ProgressBar value={st.done / st.total} className="mt-1.5" label={`Загрузка «${l.title}»`} />
                  )}
                </Link>
                {st.busy && <Spinner size={16} className="text-accent" />}
                <button
                  type="button"
                  onClick={() => void removeList(l)}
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

/** Local device storage breakdown, heard audio cache, offline Wave reserve, and downloaded playlists. */
export function OfflineContent({ className = 'space-y-5' }: { className?: string }) {
  const kept = useKeptLists();
  const offlineLimitGb = useOfflineLimitGb();
  const heard = useHeardUsage();
  const reserve = useWaveReserve();
  const online = useHubReachable();
  const [room, setRoom] = useState<{ usage?: number; quota?: number } | null>(null);

  useEffect(() => {
    if (offlineLimitGb > 0) setOfflineLimitGb(0);
  }, [offlineLimitGb]);

  useEffect(() => {
    void estimateDeviceStorage().then((est) => {
      if (est) setRoom(est);
    });
  }, [kept.bytes, reserve.bytes, heard.bytes]);

  const clear = async () => {
    if (
      await confirmDialog({
        title: 'Удалить скачанные списки и запас волны?',
        body: 'Скачанные плейлисты и запас волны будут удалены с этого устройства.',
        okLabel: 'Удалить',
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
          <DeviceStorageMeterCard keptBytes={kept.bytes} heardBytes={heard.bytes} reserveBytes={reserve.bytes} room={room} />
          <HeardCacheSection />
          <LikedOfflineSection online={online} />
          <OfflineWaveSection online={online} heardCount={heard.count} keptTracks={kept.tracks} />
        </>
      )}

      <KeptListsSection online={online} />

      {offlineSupported() && <OfflineAuditSection lists={kept.lists} />}

      {(kept.lists.length > 0 || reserve.size > 0) && (
        <Button variant="danger" icon="trash" onClick={() => void clear()}>
          Удалить скачанные списки и запас волны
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
