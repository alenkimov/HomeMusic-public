import { useRef, type ReactNode, type TouchEvent } from 'react';
import { listenBusy, useListen } from '../lib/listenState';
import { useNetBannerState } from '../lib/netNotice';
import { navigate } from '../lib/router';
import { dismissToast, holdToast, useToasts, type Toast, type ToastBrand } from '../lib/ui';
import { applyUpdateNow, dismissUpdate, useUpdateState } from '../lib/update';
import {
  applyWindowsUpdateNow,
  cancelWindowsTrackWait,
  openWindowsUpdate,
  useWindowsUpdateState,
} from '../lib/windowsUpdate';
import { Icon, type IconName } from './Icon';
import { ServiceIcon, ServiceText } from './ServiceBadge';
import { Spinner, cx } from './ui';

type Place = 'idle' | 'dock' | 'mini' | 'full';

/** Preserved as a zero-overhead passthrough so player subtitles never get hijacked or flickered by toasts. */
export function NoticeLine({ place, className, children }: { place: Place; className: string; children: ReactNode }) {
  const Box = place === 'mini' || place === 'full' ? 'div' : 'span';
  return <Box className={className}>{children}</Box>;
}

interface ToastVisual {
  icon: IconName;
  brand?: ToastBrand;
  tone: 'accent' | 'warn' | 'danger' | 'brand';
}

function resolveVisual(toast: Toast): ToastVisual {
  if (toast.brand) return { icon: 'send', brand: toast.brand, tone: 'brand' };
  if (toast.services) {
    if (/telegram|телеграм/i.test(toast.text)) return { icon: 'send', brand: 'telegram', tone: 'brand' };
    if (/google диск|google drive/i.test(toast.text)) return { icon: 'folder', brand: 'googledrive', tone: 'brand' };
    if (/spotify/i.test(toast.text)) return { icon: 'disc', brand: 'spotify', tone: 'brand' };
  }
  if (toast.kind === 'error') return { icon: toast.icon ?? 'alert', tone: 'danger' };
  if (toast.icon) {
    const warnIcon = toast.icon === 'ban' || toast.icon === 'wifiOff';
    return { icon: toast.icon, tone: warnIcon ? 'warn' : 'accent' };
  }
  const t = toast.text;
  if (/скрыт|не нравится|не будет попадать|больше не рекомендуется/i.test(t)) return { icon: 'ban', tone: 'warn' };
  if (/без сети|нет связи|трека нет на устройстве|трека нет на телефоне/i.test(t)) return { icon: 'wifiOff', tone: 'warn' };
  if (/корзин|удален|удалён|убран/i.test(t)) return { icon: 'trash', tone: 'accent' };
  if (/следующим/i.test(t)) return { icon: 'queueNext', tone: 'accent' };
  if (/очеред/i.test(t)) return { icon: 'queue', tone: 'accent' };
  if (/тег /i.test(t)) return { icon: 'tag', tone: 'accent' };
  if (/караоке|текст|перевод|эталон/i.test(t)) return { icon: 'mic', tone: 'accent' };
  if (/подписан|отписались|релиз/i.test(t)) return { icon: 'bell', tone: 'accent' };
  if (/джем|chromecast|устройств|передан/i.test(t)) return { icon: 'devices', tone: 'accent' };
  if (/темп|тональност|волн/i.test(t)) return { icon: 'wave', tone: 'accent' };
  if (/скачив|загруз/i.test(t)) return { icon: 'download', tone: 'accent' };
  if (/ссылк/i.test(t) && !/скопирован/i.test(t)) return { icon: 'link', tone: 'accent' };
  if (toast.kind === 'success' || /скопирован/i.test(t)) return { icon: 'check', tone: 'accent' };
  return { icon: 'sparkle', tone: 'accent' };
}

function NetStatusChip() {
  const net = useNetBannerState();
  const playingLocal = useListen((s) => s.local && listenBusy());
  if (net === 'online') return null;

  if (net === 'reconnected') {
    return (
      <div
        role="status"
        aria-live="polite"
        className="hm-pill-enter pointer-events-auto inline-flex items-center gap-2 rounded-full border border-accent/30 bg-raised px-3 py-1.5 text-xs font-semibold text-fg shadow-xl"
      >
        <span className="size-2 rounded-full bg-accent" aria-hidden="true" />
        <span>Снова в сети</span>
      </div>
    );
  }

  return (
    <button
      type="button"
      role="status"
      aria-live="polite"
      onClick={() => navigate('/offline')}
      className="hm-pill-enter pointer-events-auto inline-flex max-w-[min(22rem,calc(100vw-1.5rem))] items-center gap-2 rounded-full border border-warn/30 bg-raised px-3 py-1.5 text-xs font-medium text-fg shadow-xl transition-transform duration-150 active:scale-95"
    >
      <Icon name="wifiOff" size={14} className="shrink-0 text-warn" />
      <span className="truncate">
        {playingLocal ? 'Без сети · играет с устройства' : 'Без сети · доступно скачанное'}
      </span>
    </button>
  );
}

function WindowsUpdateCapsule() {
  const { phase, downloadedBytes, totalBytes, manualOpen } = useWindowsUpdateState();
  const playing = useListen(() => listenBusy());

  if (phase === 'downloading' && !manualOpen) {
    const pct = totalBytes > 0
      ? Math.min(100, Math.max(0, Math.round((downloadedBytes / totalBytes) * 100)))
      : null;
    return (
      <button
        type="button"
        role="status"
        aria-live="polite"
        onClick={openWindowsUpdate}
        className="hm-pill-enter pointer-events-auto inline-flex max-w-[23rem] items-center gap-2.5 rounded-full border border-line/70 bg-raised py-1.5 pl-2.5 pr-3.5 text-xs text-fg shadow-2xl"
      >
        <Spinner size={14} className="shrink-0 text-accent" />
        <span className="truncate font-semibold tabular-nums">
          {pct !== null ? `Скачиваем обновление… ${pct}%` : 'Скачиваем обновление…'}
        </span>
      </button>
    );
  }

  if (phase === 'applying') {
    return (
      <div
        role="status"
        aria-live="polite"
        className="hm-pill-enter pointer-events-auto inline-flex max-w-[23rem] items-center gap-2.5 rounded-full border border-accent/35 bg-raised py-1.5 pl-2.5 pr-3.5 text-xs text-fg shadow-2xl"
      >
        <Spinner size={14} className="shrink-0 text-accent" />
        <span className="truncate font-semibold">Обновляем и перезапускаем…</span>
      </div>
    );
  }

  if (phase !== 'waiting_track') return null;

  return (
    <div
      role="status"
      aria-live="polite"
      className="hm-pill-enter pointer-events-auto flex w-full max-w-[28rem] items-center gap-2.5 rounded-full border border-accent/35 bg-raised py-1.5 pl-2 pr-1.5 text-xs text-fg shadow-2xl"
    >
      <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-accent/15 text-accent">
        <Icon name="refresh" size={15} />
      </span>
      <span className="min-w-0 flex-1 truncate font-semibold">
        {playing ? 'Обновление скачано — жду, пока доиграет трек' : 'Обновление готово к установке'}
      </span>
      <button
        type="button"
        onClick={() => void applyWindowsUpdateNow()}
        className="inline-flex min-h-8 shrink-0 items-center rounded-full bg-accent px-3 text-xs font-semibold text-on-accent transition-transform duration-150 active:scale-95"
      >
        Перезапустить
      </button>
      <button
        type="button"
        aria-label="Отменить ожидание обновления"
        onClick={cancelWindowsTrackWait}
        className="grid size-8 shrink-0 place-items-center rounded-full text-muted hover:bg-fg/10 hover:text-fg"
      >
        <Icon name="x" size={14} />
      </button>
    </div>
  );
}

function UpdateCapsule() {
  const { available, dismissedFor, applying } = useUpdateState();
  if (!available || dismissedFor === available) return null;
  return (
    <div
      role="status"
      aria-live="polite"
      className="hm-pill-enter pointer-events-auto flex w-full max-w-[23rem] items-center gap-2.5 rounded-full border border-line/70 bg-raised py-1.5 pl-2 pr-1.5 text-xs text-fg shadow-2xl"
    >
      <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-accent/15 text-accent">
        <Icon name="refresh" size={15} />
      </span>
      <span className="min-w-0 flex-1 truncate font-semibold">Доступна новая версия</span>
      <button
        type="button"
        disabled={applying}
        onClick={() => void applyUpdateNow()}
        className="inline-flex min-h-8 shrink-0 items-center gap-1.5 rounded-full bg-accent px-3 text-xs font-semibold text-on-accent transition-transform duration-150 active:scale-95 disabled:opacity-70"
      >
        {applying && <Spinner size={12} />}
        {applying ? 'Обновляем…' : 'Обновить'}
      </button>
      <button
        type="button"
        aria-label="Скрыть уведомление об обновлении"
        disabled={applying}
        onClick={dismissUpdate}
        className="grid size-8 shrink-0 place-items-center rounded-full text-muted hover:bg-fg/10 hover:text-fg disabled:opacity-40"
      >
        <Icon name="x" size={14} />
      </button>
    </div>
  );
}

function ToastCapsule({ toast }: { toast: Toast }) {
  const touchStartY = useRef<number | null>(null);
  const touchStartX = useRef<number | null>(null);
  const visual = resolveVisual(toast);
  const showClose = toast.kind === 'error' || toast.text.length > 110;
  const renderRichText = toast.kind === 'error' || (toast.services && !visual.brand);

  const badgeClass = visual.tone === 'danger'
    ? 'bg-danger/15 text-danger'
    : visual.tone === 'warn'
      ? 'bg-warn/15 text-warn'
      : visual.tone === 'brand'
        ? 'bg-fg/[0.07]'
        : 'bg-accent/15 text-accent';

  const onTouchStart = (e: TouchEvent<HTMLDivElement>) => {
    const t = e.touches[0];
    if (!t) return;
    touchStartY.current = t.clientY;
    touchStartX.current = t.clientX;
    holdToast(toast.id, true);
  };

  const onTouchMove = (e: TouchEvent<HTMLDivElement>) => {
    const sy = touchStartY.current;
    const sx = touchStartX.current;
    const t = e.touches[0];
    if (sy === null || sx === null || !t) return;
    const dy = t.clientY - sy;
    const dx = t.clientX - sx;
    if (dy < -16 && Math.abs(dy) > Math.abs(dx)) {
      touchStartY.current = null;
      touchStartX.current = null;
      dismissToast(toast.id);
    }
  };

  const onTouchEnd = () => {
    touchStartY.current = null;
    touchStartX.current = null;
    holdToast(toast.id, false);
  };

  return (
    <div
      role={toast.kind === 'error' ? 'alert' : 'status'}
      onTouchStart={onTouchStart}
      onTouchMove={onTouchMove}
      onTouchEnd={onTouchEnd}
      onTouchCancel={onTouchEnd}
      onPointerEnter={(e) => { if (e.pointerType === 'mouse') holdToast(toast.id, true); }}
      onPointerLeave={(e) => {
        if (e.pointerType === 'mouse' && !e.currentTarget.contains(document.activeElement)) {
          holdToast(toast.id, false);
        }
      }}
      onFocus={() => holdToast(toast.id, true)}
      onBlur={(e) => { if (!e.currentTarget.matches(':hover')) holdToast(toast.id, false); }}
      className={cx(
        'hm-pill-enter pointer-events-auto flex min-w-0 max-w-[min(24rem,calc(100vw-1.5rem))] items-center gap-2.5 border bg-raised py-1.5 pl-2 text-fg shadow-2xl',
        toast.sub || toast.text.length > 56 ? 'rounded-2xl' : 'rounded-full',
        toast.kind === 'error' ? 'border-danger/35' : 'border-line/70',
        toast.link || showClose ? 'pr-1.5' : 'pr-3.5',
      )}
    >
      <span className={cx('flex size-7 shrink-0 items-center justify-center rounded-full', badgeClass)}>
        {visual.brand ? (
          <ServiceIcon service={visual.brand} size={16} />
        ) : (
          <Icon name={visual.icon} size={15} stroke={2.3} />
        )}
      </span>

      <div className="min-w-0 flex-1 py-0.5">
        <div className="max-h-[16dvh] overflow-y-auto text-[13px] font-semibold leading-snug wrap-anywhere">
          {renderRichText ? <ServiceText text={toast.text} /> : toast.text}
        </div>
        {toast.sub && (
          <div className="mt-0.5 truncate text-[11.5px] leading-tight text-muted">
            {toast.services ? <ServiceText text={toast.sub} /> : toast.sub}
          </div>
        )}
      </div>

      {toast.link && (
        <button
          type="button"
          onClick={() => {
            dismissToast(toast.id);
            if (toast.link?.run) toast.link.run();
            else if (toast.link?.to) navigate(toast.link.to);
          }}
          className="inline-flex min-h-8 shrink-0 items-center rounded-full bg-fg/[0.08] px-3 text-xs font-semibold text-accent transition-transform duration-150 hover:bg-fg/[0.14] active:scale-95"
        >
          {toast.link.label}
        </button>
      )}

      {showClose && (
        <button
          type="button"
          aria-label="Скрыть уведомление"
          onClick={() => dismissToast(toast.id)}
          className="grid size-8 shrink-0 place-items-center rounded-full text-muted hover:bg-fg/10 hover:text-fg"
        >
          <Icon name="x" size={14} />
        </button>
      )}
    </div>
  );
}

export function Notices() {
  const toast = useToasts()[0];
  return (
    <div role="region" aria-label="Уведомления" className="hm-top-stack">
      <NetStatusChip />
      <WindowsUpdateCapsule />
      <UpdateCapsule />
      {toast && <ToastCapsule key={toast.id} toast={toast} />}
    </div>
  );
}
