import { useCallback, useEffect, useId, useMemo, useRef } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../api/client';
import { useBackDismiss } from '../lib/backDismiss';
import {
  closeIosUpdate,
  dismissIosUpdate,
  isIosUpdateAvailable,
  resolveIosIpaUrl,
  skipIosUpdate,
  useIosUpdateState,
} from '../lib/iosUpdate';
import {
  getNativeIos,
  iosNativeVersionCode,
  iosNativeVersionName,
  postIosCommand,
  type HomeMusicIosBridge,
} from '../lib/nativeIos';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { copyText } from '../lib/share';
import { useSheetSwipeDismiss } from '../lib/topPull';
import { toast, toastError } from '../lib/ui';
import { useVersion } from '../lib/version';
import { Icon } from './Icon';
import { ReleaseNotesList, fmtVersion, formatMegabytes, pickReleases } from './ReleaseNotesList';

/** Hand off `.ipa` download to Safari via Swift's `openExternal` bridge, delaying dismiss so `history.back()` cannot cancel navigation. */
export function handoffIosIpaDownload(ipaUrl: string, onDone: () => void): void {
  const handedOff = postIosCommand('openExternal', { url: ipaUrl });
  if (!handedOff && typeof window !== 'undefined') {
    window.open(ipaUrl, '_blank', 'noopener,noreferrer');
  }
  globalThis.setTimeout(() => {
    onDone();
  }, 250);
}

/** Bottom sheet shown on launch in the native iOS app when a newer IPA is published on the Hub. */
export function IosUpdateSheet() {
  const nativeIos = getNativeIos();
  if (!nativeIos) return null;
  return <IosUpdateSheetInner nativeIos={nativeIos} />;
}

function IosUpdateSheetInner({ nativeIos }: { nativeIos: HomeMusicIosBridge }) {
  const { manualOpen, dismissedCode, skippedCode } = useIosUpdateState();
  const latest = useHubQuery({
    queryKey: qk.system.iosLatest(),
    queryFn: (s) => api.iosLatest(s),
    keep: 'menu:ios',
  }).data;
  const { data: versionData } = useVersion();

  const currentCode = iosNativeVersionCode(nativeIos);
  const currentName = iosNativeVersionName(nativeIos);
  const latestCode = latest?.version_code ?? 0;
  const hasUpdate = isIosUpdateAvailable(nativeIos, latest);
  const autoOpen = hasUpdate && dismissedCode !== latestCode && skippedCode !== latestCode;
  const open = Boolean(latest?.available) && (manualOpen || autoOpen);

  const later = useCallback(() => {
    if (hasUpdate && latestCode > 0) dismissIosUpdate(latestCode);
    else closeIosUpdate();
  }, [hasUpdate, latestCode]);

  const skip = useCallback(() => {
    if (latestCode > 0) skipIosUpdate(latestCode);
    else closeIosUpdate();
  }, [latestCode]);

  const ipaUrl = useMemo(
    () => resolveIosIpaUrl(latest?.download_url, nativeIos.serverUrl),
    [latest?.download_url, nativeIos.serverUrl],
  );

  const copyLink = useCallback(async () => {
    let copied = false;
    let copyErr: unknown;
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(ipaUrl);
        copied = true;
      } catch (err) {
        copyErr = err;
      }
    }
    if (!copied) copied = await copyText(ipaUrl);
    if (copied) {
      toast('Ссылка скопирована — вставьте её в iosBoom (From URL) или GBox', 'success', undefined, false, {
        icon: 'copy',
        durationMs: 3200,
      });
    } else if (copyErr !== undefined) {
      toastError(copyErr);
    } else {
      toast('Не удалось скопировать ссылку', 'error');
    }
  }, [ipaUrl]);

  const downloadInSafari = useCallback(() => {
    handoffIosIpaDownload(ipaUrl, later);
  }, [ipaUrl, later]);

  const headingId = useId();
  const sheetRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const backdropRef = useRef<HTMLButtonElement>(null);
  useBackDismiss(open, later);
  useSheetSwipeDismiss({ enabled: open, sheetRef, scrollRef, backdropRef, onClose: later });

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') later();
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
    };
  }, [open, later]);

  const picked = useMemo(
    () => pickReleases(versionData?.releases ?? [], currentName, latest?.version_name ?? null),
    [versionData?.releases, currentName, latest?.version_name],
  );

  if (!open || !latest) return null;

  const currentLabel = fmtVersion(currentName, currentCode);
  const latestLabel = fmtVersion(latest.version_name, latestCode);
  const sizeLabel = formatMegabytes(latest.size_bytes);

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-end justify-center overflow-hidden overscroll-contain sm:items-center sm:p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby={headingId}
    >
      <button
        ref={backdropRef}
        type="button"
        aria-label="Закрыть"
        className="absolute inset-0 touch-none overflow-hidden overscroll-contain bg-black/70"
        onClick={later}
      />
      <div
        ref={sheetRef}
        className="anim-up pb-safe relative flex max-h-[86dvh] w-full max-w-md flex-col overflow-hidden overscroll-contain rounded-t-3xl bg-surface shadow-2xl sm:rounded-3xl"
      >
        <div className="shrink-0 touch-none select-none">
          <div aria-hidden="true" className="mx-auto mt-3 h-1 w-10 shrink-0 rounded-full bg-fg/25" />
          <h2 id={headingId} className="px-5 pb-4 pt-3.5 text-center text-[22px] font-bold tracking-tight">
            {hasUpdate ? 'Найдено обновление' : 'Приложение iPhone'}
          </h2>
        </div>

        <div className="mx-4 flex min-h-0 flex-1 flex-col overflow-hidden rounded-2xl border border-line/60 bg-bg/55">
          <div className="flex items-center gap-2.5 border-b border-line/60 px-4 py-3">
            <Icon name="changelog" size={18} className="shrink-0 text-fg/80" />
            <span className="min-w-0 flex-1 truncate font-mono text-[13px] font-medium text-fg">
              {currentLabel} → {latestLabel}
            </span>
            {sizeLabel && <span className="shrink-0 text-xs text-dim tabular-nums">{sizeLabel}</span>}
          </div>

          <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-3.5">
            <ReleaseNotesList
              releases={picked}
              fallback="Доступна новая сборка приложения HomeMusic для iPhone."
            />
          </div>
        </div>

        <IosUpdateFooterActions
          hasUpdate={hasUpdate}
          onDownloadInSafari={downloadInSafari}
          onCopyLink={() => void copyLink()}
          onLater={later}
          onSkip={skip}
        />
      </div>
    </div>,
    document.body,
  );
}

function IosUpdateFooterActions({
  hasUpdate,
  onDownloadInSafari,
  onCopyLink,
  onLater,
  onSkip,
}: {
  hasUpdate: boolean;
  onDownloadInSafari: () => void;
  onCopyLink: () => void;
  onLater: () => void;
  onSkip: () => void;
}) {
  return (
    <>
      <p className="mx-4 mt-3 rounded-xl border border-line/60 bg-bg/45 px-3.5 py-2.5 text-xs leading-relaxed text-fg/80">
        Установите поверх в iosBoom или GBox — скачанные треки, вход и Face ID сохранятся.
      </p>

      <div className="space-y-2 px-5 pb-4 pt-3.5">
        <button
          type="button"
          onClick={onDownloadInSafari}
          className="flex min-h-11 w-full items-center justify-center gap-2 rounded-full bg-accent px-5 text-[15px] font-semibold text-on-accent transition-[filter,transform] hover:brightness-110 active:scale-[0.98]"
        >
          <Icon name="download" size={17} />
          <span>Скачать IPA в Safari</span>
        </button>
        <button
          type="button"
          onClick={onCopyLink}
          className="flex min-h-11 w-full items-center justify-center gap-2 rounded-full border border-line/70 bg-bg/55 px-5 text-[14px] font-semibold text-fg transition-colors hover:bg-fg/[0.06] active:bg-fg/[0.11]"
        >
          <Icon name="copy" size={16} className="text-muted" />
          <span>Скопировать ссылку для iosBoom / GBox</span>
        </button>
        <div className="flex items-center justify-center gap-3 pt-1">
          <button
            type="button"
            onClick={onLater}
            className="min-h-11 rounded-full px-4 text-[14px] font-semibold text-accent hover:bg-fg/5 active:bg-fg/10"
          >
            Позже
          </button>
          {hasUpdate && (
            <button
              type="button"
              onClick={onSkip}
              className="min-h-11 rounded-full px-3 text-xs font-medium text-muted hover:text-fg"
            >
              Пропустить эту версию
            </button>
          )}
        </div>
      </div>
    </>
  );
}
