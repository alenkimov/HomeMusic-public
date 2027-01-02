import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type { QrLoginInspectOut, SessionIdleDays, SessionItemOut, SessionsListOut } from '../api/types';
import { parseTime } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { navigate, useRoute } from '../lib/router';
import { attempt, confirmDialog, toast } from '../lib/ui';
import { Icon } from './Icon';
import { Button, Field, Notice, SectionCard, Sheet, Spinner, cx } from './ui';

const SESSIONS_KEY = qk.system.sessions();

const IDLE_PRESETS: ReadonlyArray<{ value: SessionIdleDays; label: string }> = [
  { value: 7, label: '1 неделя' },
  { value: 30, label: '1 месяц' },
  { value: 90, label: '3 месяца' },
  { value: 180, label: '6 месяцев' },
  { value: 365, label: '1 год' },
];

interface DetectedBarcode {
  rawValue?: string;
}

interface BarcodeDetectorInstance {
  detect(source: HTMLVideoElement): Promise<DetectedBarcode[]>;
}

type BarcodeDetectorCtor = new (opts: { formats: string[] }) => BarcodeDetectorInstance;

function getBarcodeDetector(): BarcodeDetectorCtor | null {
  if (typeof window === 'undefined') return null;
  const candidate = (window as { BarcodeDetector?: BarcodeDetectorCtor }).BarcodeDetector;
  return typeof candidate === 'function' ? candidate : null;
}

export function relativeTimeRu(iso: string | null | undefined, isOnline = false): string {
  if (isOnline) return 'в сети';
  if (!iso) return '—';
  const d = parseTime(iso);
  if (Number.isNaN(d.getTime())) return '—';
  const diffS = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
  if (diffS < 300) return 'в сети';
  if (diffS < 3600) return `${Math.floor(diffS / 60)} мин назад`;
  if (diffS < 86400) return `${Math.floor(diffS / 3600)} ч назад`;
  const days = Math.floor(diffS / 86400);
  if (days < 30) return `${days} дн. назад`;
  return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' }).replace(' г.', '');
}

function platformStyle(platform: string | null): { bg: string; label: string } {
  switch (platform) {
    case 'ios':
      return { bg: 'bg-sky-500/20 text-sky-400', label: 'iOS' };
    case 'android':
      return { bg: 'bg-emerald-500/20 text-emerald-400', label: 'Android' };
    case 'windows':
      return { bg: 'bg-blue-500/20 text-blue-400', label: 'Windows' };
    case 'macos':
      return { bg: 'bg-cyan-500/20 text-cyan-400', label: 'macOS' };
    case 'linux':
      return { bg: 'bg-amber-500/20 text-amber-400', label: 'Linux' };
    default:
      return { bg: 'bg-violet-500/20 text-violet-400', label: 'Веб' };
  }
}

function PlatformBadge({ platform }: { platform: string | null }) {
  const style = platformStyle(platform);
  const isPhone = platform === 'ios' || platform === 'android';
  const isDesktop = platform === 'windows' || platform === 'macos' || platform === 'linux';
  return (
    <span
      aria-label={style.label}
      className={cx('grid size-10 shrink-0 place-items-center rounded-xl', style.bg)}
    >
      <Icon name={isPhone ? 'phone' : isDesktop ? 'devices' : 'globe'} size={20} />
    </span>
  );
}

function QrHeroIcon() {
  return (
    <span className="grid size-12 shrink-0 place-items-center rounded-2xl bg-accent/15 text-accent" aria-hidden="true">
      <svg width={26} height={26} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
        <rect x="3" y="3" width="7" height="7" rx="1" />
        <rect x="14" y="3" width="7" height="7" rx="1" />
        <rect x="3" y="14" width="7" height="7" rx="1" />
        <path d="M14 14h3v3h-3zM18 18h3v3h-3zM14 20h1M20 14v1" />
      </svg>
    </span>
  );
}

function metaLine(item: SessionItemOut): string {
  const when = relativeTimeRu(item.last_seen_at, item.is_online);
  return [item.location_label, when].filter(Boolean).join(' · ');
}

function SessionRow({
  item,
  busy,
  onRevoke,
}: {
  item: SessionItemOut;
  busy?: boolean;
  onRevoke?: () => void;
}) {
  return (
    <li className="flex items-center gap-3 py-3 first:pt-1 last:pb-1">
      <PlatformBadge platform={item.platform} />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="truncate text-[15px] font-semibold text-fg">{item.device_name || 'Браузер'}</span>
          {item.is_online && <span className="size-2 shrink-0 rounded-full bg-accent" aria-hidden="true" />}
        </div>
        {item.client_label && <div className="truncate text-xs text-muted">{item.client_label}</div>}
        <div className="truncate text-xs text-dim tabular-nums">{metaLine(item)}</div>
      </div>
      {onRevoke && (
        <Button type="button" variant="ghost" small className="min-h-11 shrink-0 text-danger hover:bg-danger/10" busy={busy} onClick={onRevoke}>
          Завершить
        </Button>
      )}
    </li>
  );
}

function useQrCamera(
  active: boolean,
  paused: boolean,
  videoRef: React.RefObject<HTMLVideoElement | null>,
  onDetected: (raw: string) => void,
): { cameraActive: boolean; cameraHint: string | undefined; stopTracks: () => void } {
  const streamRef = useRef<MediaStream | null>(null);
  const pausedRef = useRef(paused);
  useEffect(() => {
    pausedRef.current = paused;
  }, [paused]);
  const lastRawRef = useRef<{ raw: string; at: number } | null>(null);
  const hasBarcodeDetector = typeof window !== 'undefined' && getBarcodeDetector() !== null;
  const hasMediaDevices = typeof navigator !== 'undefined' && Boolean(navigator.mediaDevices && 'getUserMedia' in navigator.mediaDevices);
  const [cameraActive, setCameraActive] = useState(false);
  const [cameraHint, setCameraHint] = useState<string | undefined>(() =>
    hasMediaDevices && !hasBarcodeDetector
      ? 'Наведите обычную камеру телефона на QR-код или вставьте код вручную ниже.'
      : undefined,
  );

  const stopTracks = useCallback(() => {
    const stream = streamRef.current;
    if (stream) {
      for (const track of stream.getTracks()) track.stop();
      streamRef.current = null;
    }
    if (videoRef.current) videoRef.current.srcObject = null;
  }, [videoRef]);

  useEffect(() => {
    if (!active || !hasMediaDevices) return;
    const Detector = getBarcodeDetector();
    if (!Detector) return;
    let cancelled = false;
    let rafId = 0;
    const detector = new Detector({ formats: ['qr_code'] });

    const start = async () => {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
        if (cancelled) {
          for (const track of stream.getTracks()) track.stop();
          return;
        }
        streamRef.current = stream;
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          await videoRef.current.play().catch((err) => console.debug('qr video play skipped', err));
        }
        setCameraActive(true);
        setCameraHint(undefined);

        const scan = async () => {
          if (cancelled || !videoRef.current || !streamRef.current) return;
          if (!pausedRef.current && videoRef.current.readyState >= 2) {
            try {
              const hits = await detector.detect(videoRef.current);
              const raw = hits.find((h) => h.rawValue && h.rawValue.includes('qr_'))?.rawValue;
              const now = Date.now();
              const duplicate = lastRawRef.current?.raw === raw && now - (lastRawRef.current?.at ?? 0) < 2500;
              if (raw && !cancelled && !duplicate) {
                lastRawRef.current = { raw, at: now };
                onDetected(raw);
              }
            } catch (err) {
              console.debug('qr detect tick skipped', err);
            }
          }
          rafId = window.setTimeout(() => void scan(), 350);
        };
        rafId = window.setTimeout(() => void scan(), 350);
      } catch {
        if (!cancelled) {
          setCameraHint('Доступ к камере отключён. Отсканируйте QR-код обычной камерой телефона или вставьте код вручную.');
        }
      }
    };
    void start();
    return () => {
      cancelled = true;
      window.clearTimeout(rafId);
      stopTracks();
    };
  }, [active, hasMediaDevices, onDetected, stopTracks, videoRef]);

  return { cameraActive: active && cameraActive, cameraHint, stopTracks };
}

function QrConfirmPanel({
  info,
  submitting,
  onDecision,
}: {
  info: QrLoginInspectOut;
  submitting: boolean;
  onDecision: (approve: boolean) => void;
}) {
  return (
    <div className="space-y-4">
      <div className="rounded-2xl border border-line/70 bg-raised/70 p-4">
        <div className="text-xs text-muted">Подтвердить вход на устройстве:</div>
        <div className="mt-1.5 text-base font-bold text-fg">{info.device_name || 'Браузер'}</div>
        <div className="mt-0.5 text-sm text-muted">
          {[info.client_label, info.location_label].filter(Boolean).join(' · ') || 'Веб-сеанс'}
        </div>
      </div>
      <p className="text-xs text-muted">
        Подтверждайте вход только если вы сами открыли страницу входа HomeMusic на этом устройстве.
      </p>
      <div className="flex flex-col gap-2 sm:flex-row">
        <Button type="button" variant="primary" className="min-h-11 flex-1" busy={submitting} onClick={() => onDecision(true)}>
          Подтвердить вход
        </Button>
        <Button type="button" variant="danger" className="min-h-11 sm:w-auto" disabled={submitting} onClick={() => onDecision(false)}>
          Отклонить
        </Button>
      </div>
    </div>
  );
}

function QrScanPanel({
  videoRef,
  cameraActive,
  cameraHint,
  manualCode,
  inspecting,
  onManualChange,
  onSubmit,
}: {
  videoRef: React.RefObject<HTMLVideoElement | null>;
  cameraActive: boolean;
  cameraHint: string | undefined;
  manualCode: string;
  inspecting: boolean;
  onManualChange: (value: string) => void;
  onSubmit: (e: FormEvent) => void;
}) {
  const inputId = useId();
  return (
    <div className="space-y-4">
      {cameraActive && (
        <div className="overflow-hidden rounded-2xl border border-line/70 bg-black">
          <video ref={videoRef} playsInline muted className="aspect-square w-full object-cover" />
        </div>
      )}
      <p className="text-sm text-muted">
        {cameraHint ?? 'Наведите камеру на QR-код или отсканируйте его обычной камерой телефона — либо вставьте код вручную.'}
      </p>
      <form onSubmit={onSubmit} className="space-y-3">
        <Field label="Код или ссылка из QR" htmlFor={inputId}>
          <input
            id={inputId}
            name="qr_code"
            type="text"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            placeholder="qr_... или ссылка входа"
            className="input min-h-11"
            value={manualCode}
            onChange={(e) => onManualChange(e.target.value)}
            required
          />
        </Field>
        <Button type="submit" variant="primary" block className="min-h-11" busy={inspecting}>
          Продолжить
        </Button>
      </form>
    </div>
  );
}

function QrConnectSheetBody({
  initialCode,
  onClose,
  onApproved,
}: {
  initialCode: string | null;
  onClose: () => void;
  onApproved: () => void;
}) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [manualCode, setManualCode] = useState('');
  const [pendingCode, setPendingCode] = useState<string | null>(initialCode);
  const [inspectInfo, setInspectInfo] = useState<QrLoginInspectOut | null>(null);
  const [inspecting, setInspecting] = useState(Boolean(initialCode));
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string>();

  const inspectCode = useCallback(async (raw: string, signal?: AbortSignal) => {
    const cleaned = raw.trim();
    if (!cleaned) return;
    setInspecting(true);
    setError(undefined);
    try {
      const info = await api.qrLoginInspect(cleaned, signal);
      if (signal?.aborted) return;
      if (!info.valid) {
        setPendingCode(null);
        setInspectInfo(null);
        setError('QR-код устарел или недействителен — обновите код на втором устройстве');
        return;
      }
      setPendingCode(cleaned);
      setInspectInfo(info);
    } catch (err) {
      if (!signal?.aborted) setError(errorMessage(err));
    } finally {
      if (!signal?.aborted) setInspecting(false);
    }
  }, []);

  const handleDetected = useCallback((raw: string) => {
    void inspectCode(raw);
  }, [inspectCode]);

  const { cameraActive, cameraHint, stopTracks } = useQrCamera(!pendingCode, inspecting, videoRef, handleDetected);

  useEffect(() => {
    if (!initialCode) return;
    const ctl = new AbortController();
    api.qrLoginInspect(initialCode, ctl.signal).then(
      (info) => {
        if (ctl.signal.aborted) return;
        if (!info.valid) {
          setPendingCode(null);
          setInspectInfo(null);
          setError('QR-код устарел или недействителен — обновите код на втором устройстве');
        } else {
          stopTracks();
          setInspectInfo(info);
        }
        setInspecting(false);
      },
      (err) => {
        if (!ctl.signal.aborted) {
          setError(errorMessage(err));
          setInspecting(false);
        }
      },
    );
    return () => ctl.abort();
  }, [initialCode, stopTracks]);

  const handleDecision = async (approve: boolean) => {
    if (!pendingCode) return;
    setSubmitting(true);
    setError(undefined);
    try {
      await api.qrLoginApprove(pendingCode, approve);
      toast(approve ? 'Вход подтверждён' : 'Вход отклонён', approve ? 'success' : undefined);
      onApproved();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="space-y-4">
      {error && <Notice kind="error">{error}</Notice>}
      {inspecting ? (
        <div className="flex items-center justify-center gap-2.5 py-8 text-sm text-muted">
          <Spinner size={18} />
          <span>Проверяем QR-код…</span>
        </div>
      ) : inspectInfo && pendingCode ? (
        <QrConfirmPanel info={inspectInfo} submitting={submitting} onDecision={(approve) => void handleDecision(approve)} />
      ) : (
        <QrScanPanel
          videoRef={videoRef}
          cameraActive={cameraActive}
          cameraHint={cameraHint}
          manualCode={manualCode}
          inspecting={inspecting}
          onManualChange={setManualCode}
          onSubmit={(e) => {
            e.preventDefault();
            void inspectCode(manualCode);
          }}
        />
      )}
    </div>
  );
}

function QrConnectSheet({
  open,
  initialCode,
  onClose,
  onApproved,
}: {
  open: boolean;
  initialCode: string | null;
  onClose: () => void;
  onApproved: () => void;
}) {
  return (
    <Sheet open={open} onClose={onClose} title={initialCode ? 'Подтвердить вход' : 'Подключить устройство'}>
      {open && (
        <QrConnectSheetBody
          key={initialCode ?? 'scan'}
          initialCode={initialCode}
          onClose={onClose}
          onApproved={onApproved}
        />
      )}
    </Sheet>
  );
}

function SessionsSections({
  data,
  busyKey,
  revokingAll,
  ttlBusy,
  onRevokeOne,
  onRevokeOthers,
  onTtlChange,
}: {
  data: SessionsListOut;
  busyKey: string | null;
  revokingAll: boolean;
  ttlBusy: boolean;
  onRevokeOne: (item: SessionItemOut) => void;
  onRevokeOthers: () => void;
  onTtlChange: (rawValue: string) => void;
}) {
  const ttlId = useId();
  const { current, others, idle_days: idleDays } = data;
  return (
    <>
      <SectionCard title="ЭТО УСТРОЙСТВО" bodyClassName="space-y-3">
        {current ? (
          <ul className="-my-1">
            <SessionRow item={current} />
          </ul>
        ) : (
          <p className="text-sm text-muted">Текущий сеанс активен.</p>
        )}
        {others.length > 0 && (
          <div className="border-t border-line/50 pt-3">
            <Button type="button" variant="danger" block className="min-h-11" busy={revokingAll} onClick={onRevokeOthers}>
              Завершить все другие сеансы
            </Button>
          </div>
        )}
      </SectionCard>

      {others.length > 0 && (
        <SectionCard title="АКТИВНЫЕ СЕАНСЫ">
          <ul className="-my-1 divide-y divide-line/50">
            {others.map((item) => (
              <SessionRow
                key={item.session_key}
                item={item}
                busy={busyKey === item.session_key}
                onRevoke={() => onRevokeOne(item)}
              />
            ))}
          </ul>
        </SectionCard>
      )}

      <SectionCard title="АВТОМАТИЧЕСКИ ЗАВЕРШАТЬ СТАРЫЕ СЕАНСЫ">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <label htmlFor={ttlId} className="text-sm font-medium text-fg">
            Если неактивен
          </label>
          <select
            id={ttlId}
            aria-label="Если неактивен"
            disabled={ttlBusy}
            value={idleDays}
            onChange={(e) => onTtlChange(e.target.value)}
            className="input min-h-11 w-auto min-w-36 py-1.5 text-sm tabular-nums"
          >
            {IDLE_PRESETS.map((preset) => (
              <option key={preset.value} value={preset.value}>
                {preset.label}
              </option>
            ))}
          </select>
        </div>
      </SectionCard>
    </>
  );
}

export function DevicesCard({ onChanged }: { onChanged?: () => void }) {
  const route = useRoute();
  const routeQrRaw = route.query.get('qr') ?? '';
  const routeQr = routeQrRaw.startsWith('qr_') ? routeQrRaw : null;
  const query = useHubQuery({
    queryKey: SESSIONS_KEY,
    queryFn: (s) => api.authSessions(s),
  });
  const [sheetOpen, setSheetOpen] = useState(false);
  const [sheetCode, setSheetCode] = useState<string | null>(null);
  const [dismissedQr, setDismissedQr] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [revokingAll, setRevokingAll] = useState(false);
  const [ttlBusy, setTtlBusy] = useState(false);
  const [error, setError] = useState<string>();

  const autoOpenQr = routeQr && routeQr !== dismissedQr ? routeQr : null;
  const modalOpen = sheetOpen || Boolean(autoOpenQr);
  const modalCode = autoOpenQr ?? sheetCode;

  const closeModal = useCallback(() => {
    setSheetOpen(false);
    setSheetCode(null);
    if (routeQr) {
      setDismissedQr(routeQr);
      navigate('/settings/security', { replace: true });
    }
  }, [routeQr]);

  const applySessions = useCallback((next: SessionsListOut) => {
    queryClient.setQueryData(SESSIONS_KEY, next);
    query.setData(next);
    onChanged?.();
  }, [query, onChanged]);

  const handleRevokeOne = async (item: SessionItemOut) => {
    const ok = await confirmDialog({
      title: `Завершить сеанс «${item.device_name || 'Браузер'}»?`,
      body: item.client_label
        ? `Клиент «${item.client_label}» выйдет из аккаунта и потребует повторного входа.`
        : 'Это устройство выйдет из аккаунта и потребует повторного входа.',
      okLabel: 'Завершить',
      danger: true,
    });
    if (!ok) return;
    setBusyKey(item.session_key);
    setError(undefined);
    try {
      applySessions(await api.revokeSession(item.session_key));
      toast('Сеанс завершён', 'success');
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleRevokeOthers = async () => {
    const ok = await confirmDialog({
      title: 'Завершить все другие сеансы?',
      body: 'Все остальные устройства и браузеры потребуют повторного входа, текущее устройство останется в сети.',
      okLabel: 'Завершить все',
      danger: true,
    });
    if (!ok) return;
    setRevokingAll(true);
    setError(undefined);
    const out = await attempt(() => api.revokeOtherSessions(), 'Остальные сеансы завершены');
    setRevokingAll(false);
    if (out) {
      query.reload();
      onChanged?.();
    }
  };

  const handleTtlChange = async (rawValue: string) => {
    const parsed = Number(rawValue) as SessionIdleDays;
    setTtlBusy(true);
    setError(undefined);
    try {
      applySessions(await api.setSessionIdleTtl(parsed));
      toast('Срок неактивности сохранён', 'success');
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setTtlBusy(false);
    }
  };

  const data = query.data;

  return (
    <div className="space-y-4">
      <SectionCard title="Устройства" bodyClassName="space-y-4">
        <div className="flex items-center gap-3.5">
          <QrHeroIcon />
          <div className="min-w-0 flex-1">
            <div className="text-sm font-semibold text-fg">Вход по QR-коду</div>
            <p className="mt-0.5 text-xs text-muted">
              Войдите в HomeMusic на компьютере или в браузере по QR-коду
            </p>
          </div>
        </div>
        <Button
          type="button"
          variant="primary"
          block
          className="min-h-11"
          onClick={() => {
            setSheetCode(null);
            setSheetOpen(true);
          }}
        >
          Подключить устройство
        </Button>
      </SectionCard>

      {error && <Notice kind="error">{error}</Notice>}

      {query.loading && !data ? (
        <SectionCard bodyClassName="flex items-center gap-2.5 text-sm text-muted">
          <Spinner size={16} />
          <span>Загружаем устройства…</span>
        </SectionCard>
      ) : query.error && !data ? (
        <Notice kind="error">{query.error}</Notice>
      ) : data ? (
        <SessionsSections
          data={data}
          busyKey={busyKey}
          revokingAll={revokingAll}
          ttlBusy={ttlBusy}
          onRevokeOne={(item) => void handleRevokeOne(item)}
          onRevokeOthers={() => void handleRevokeOthers()}
          onTtlChange={(raw) => void handleTtlChange(raw)}
        />
      ) : null}

      <QrConnectSheet
        open={modalOpen}
        initialCode={modalCode}
        onClose={closeModal}
        onApproved={() => {
          query.reload();
          onChanged?.();
        }}
      />
    </div>
  );
}
