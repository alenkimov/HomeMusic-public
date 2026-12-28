import { useCallback, useEffect, useId, useMemo, useRef } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../api/client';
import { dismissAndroidUpdate, skipAndroidUpdate, useAndroidUpdateState } from '../lib/androidUpdate';
import { useBackDismiss } from '../lib/backDismiss';
import { getNativeAndroid, type HomeMusicAndroidBridge } from '../lib/nativeAndroid';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useSheetSwipeDismiss } from '../lib/topPull';
import { useVersion } from '../lib/version';
import { Icon } from './Icon';
import { ReleaseNotesList, fmtVersion, formatMegabytes, pickReleases } from './ReleaseNotesList';

/** Bottom sheet shown on launch in the native Android APK when a newer APK is published on the Hub. */
export function AndroidUpdateSheet() {
  const nativeApp = getNativeAndroid();
  if (!nativeApp) return null;
  return <AndroidUpdateSheetInner nativeApp={nativeApp} />;
}

function AndroidUpdateSheetInner({ nativeApp }: { nativeApp: HomeMusicAndroidBridge }) {
  const { manualOpen, dismissedCode, skippedCode } = useAndroidUpdateState();
  const latest = useHubQuery({
    queryKey: qk.system.androidLatest(),
    queryFn: (s) => api.androidLatest(s),
    keep: 'menu:android',
  }).data;
  const { data: versionData } = useVersion();

  const currentCode = nativeApp.getVersionCode();
  const currentName = nativeApp.getVersionName();
  const latestCode = latest?.version_code ?? 0;
  const hasUpdate = Boolean(latest?.available && latestCode > currentCode);
  const autoOpen = hasUpdate && dismissedCode !== latestCode && skippedCode !== latestCode;
  const open = hasUpdate && (manualOpen || autoOpen);

  const later = useCallback(() => {
    if (latestCode > 0) dismissAndroidUpdate(latestCode);
  }, [latestCode]);

  const skip = useCallback(() => {
    if (latestCode > 0) skipAndroidUpdate(latestCode);
  }, [latestCode]);

  const install = useCallback(() => {
    if (!latest) return;
    nativeApp.installUpdate(latest.download_url ?? '/api/android/apk');
    if (latestCode > 0) dismissAndroidUpdate(latestCode);
  }, [nativeApp, latest, latestCode]);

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
            Найдено обновление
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
              fallback="Доступна новая сборка приложения HomeMusic для Android."
            />
          </div>
        </div>

        <div className="px-5 pb-4 pt-4">
          <div className="flex items-center justify-between gap-3">
            <button
              type="button"
              onClick={later}
              className="min-h-11 rounded-full px-3 text-[15px] font-semibold text-accent hover:bg-fg/5 active:bg-fg/10"
            >
              Позже
            </button>
            <button
              type="button"
              onClick={install}
              className="min-h-11 rounded-full bg-accent px-6 text-[15px] font-semibold text-on-accent hover:brightness-110 active:scale-[0.98]"
            >
              Обновить
            </button>
          </div>
          <div className="mt-1.5 flex justify-center">
            <button
              type="button"
              onClick={skip}
              className="min-h-9 rounded-full px-3 text-xs font-medium text-muted hover:text-fg"
            >
              Пропустить эту версию
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
