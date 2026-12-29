import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useId, useMemo, useRef } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../api/client';
import { useBackDismiss } from '../lib/backDismiss';
import { listenBusy, useListen } from '../lib/listenState';
import {
  getNativeWindows,
  windowsInstallMode,
  windowsNativeVersionCode,
  windowsNativeVersionName,
  type HomeMusicWindowsBridge,
} from '../lib/nativeWindows';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useVersion } from '../lib/version';
import {
  applyWindowsUpdateNow,
  dismissWindowsUpdate,
  skipWindowsUpdate,
  startWindowsUpdate,
  useWindowsUpdateState,
} from '../lib/windowsUpdate';
import { Icon } from './Icon';
import { ReleaseNotesList, fmtVersion, formatMegabytes, pickReleases } from './ReleaseNotesList';
import { Spinner } from './ui';

const WINDOWS_UPDATE_POLL_MS = 10 * 60_000;

/** Automatic + manual self-update dialog for the native Windows desktop player (`HomeMusic.exe`). */
export function WindowsUpdateSheet() {
  const nativeWin = getNativeWindows();
  if (!nativeWin) return null;
  return <WindowsUpdateSheetInner nativeWin={nativeWin} />;
}

function WindowsUpdateSheetInner({ nativeWin }: { nativeWin: HomeMusicWindowsBridge }) {
  const queryClient = useQueryClient();
  const {
    manualOpen,
    dismissedCode,
    skippedCode,
    phase,
    downloadedBytes,
    totalBytes,
    error,
  } = useWindowsUpdateState();
  const playing = useListen(() => listenBusy());

  const latestQuery = useHubQuery({
    queryKey: qk.system.windowsLatest(),
    queryFn: (s) => api.windowsLatest(s),
    keep: 'menu:windows',
  });
  const latest = latestQuery.data;
  const reloadLatest = latestQuery.reload;
  const { data: versionData } = useVersion();

  useEffect(() => {
    const onVis = () => {
      if (document.visibilityState === 'visible') reloadLatest(true);
    };
    document.addEventListener('visibilitychange', onVis);
    const id = window.setInterval(() => {
      if (document.visibilityState === 'visible') reloadLatest(true);
    }, WINDOWS_UPDATE_POLL_MS);
    return () => {
      document.removeEventListener('visibilitychange', onVis);
      window.clearInterval(id);
    };
  }, [reloadLatest]);

  const currentCode = windowsNativeVersionCode();
  const currentName = windowsNativeVersionName() || nativeWin.versionName;
  const latestCode = latest?.version_code ?? 0;
  const hasUpdate = Boolean(latest?.available && latestCode > currentCode);

  const refreshedForCode = useRef<number>(0);
  useEffect(() => {
    if (hasUpdate && latestCode > 0 && refreshedForCode.current !== latestCode) {
      refreshedForCode.current = latestCode;
      void queryClient.invalidateQueries({ queryKey: qk.system.version() });
    }
  }, [hasUpdate, latestCode, queryClient]);

  const autoOpen = hasUpdate
    && dismissedCode !== latestCode
    && skippedCode !== latestCode
    && phase !== 'waiting_track'
    && phase !== 'applying';
  const open = hasUpdate && (manualOpen || autoOpen);

  const later = useCallback(() => {
    if (latestCode > 0) dismissWindowsUpdate(latestCode);
  }, [latestCode]);

  const skip = useCallback(() => {
    if (latestCode > 0) skipWindowsUpdate(latestCode);
  }, [latestCode]);

  const install = useCallback(() => {
    if (!latest) return;
    void startWindowsUpdate(latest);
  }, [latest]);

  const headingId = useId();
  useBackDismiss(open, later);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && phase !== 'applying') later();
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
    };
  }, [open, later, phase]);

  const picked = useMemo(
    () => pickReleases(versionData?.releases ?? [], currentName, latest?.version_name ?? null),
    [versionData?.releases, currentName, latest?.version_name],
  );

  if (!open || !latest) return null;

  const isPortable = windowsInstallMode() === 'portable' && Boolean(latest.portable_url);
  const currentLabel = fmtVersion(currentName, currentCode);
  const latestLabel = fmtVersion(latest.version_name, latestCode);
  const rawBytes = isPortable ? (latest.portable_size_bytes ?? latest.size_bytes) : latest.size_bytes;
  const sizeLabel = formatMegabytes(rawBytes);

  const pct = totalBytes > 0
    ? Math.min(100, Math.max(0, Math.round((downloadedBytes / totalBytes) * 100)))
    : null;
  const busy = phase === 'downloading' || phase === 'applying';

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-end justify-center sm:items-center sm:p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby={headingId}
    >
      <button
        type="button"
        aria-label="Закрыть"
        className="absolute inset-0 bg-black/70"
        onClick={phase === 'applying' ? undefined : later}
      />
      <div className="anim-up pb-safe relative flex max-h-[86dvh] w-full max-w-md flex-col rounded-t-3xl bg-surface shadow-2xl sm:rounded-3xl">
        <div aria-hidden="true" className="mx-auto mt-3 h-1 w-10 shrink-0 rounded-full bg-fg/25" />
        <h2 id={headingId} className="px-5 pb-3.5 pt-3.5 text-center text-[22px] font-bold tracking-tight">
          Доступно обновление
        </h2>

        <div className="mx-4 flex min-h-0 flex-1 flex-col overflow-hidden rounded-2xl border border-line/60 bg-bg/55">
          <div className="flex items-center gap-2.5 border-b border-line/60 px-4 py-3">
            <Icon name="changelog" size={18} className="shrink-0 text-accent" />
            <span className="min-w-0 flex-1 truncate font-mono text-[13px] font-medium text-fg">
              {currentLabel} → {latestLabel}
            </span>
            {sizeLabel && <span className="shrink-0 text-xs text-dim tabular-nums">{sizeLabel}</span>}
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-3.5">
            <ReleaseNotesList
              releases={picked}
              fallback="Доступна новая версия приложения HomeMusic для Windows."
            />
          </div>
        </div>

        {phase === 'downloading' && (
          <div className="mx-5 mt-3.5 space-y-1.5">
            <div className="flex items-center justify-between text-xs font-medium text-fg">
              <span className="inline-flex items-center gap-2">
                <Spinner size={13} className="text-accent" />
                <span>Скачиваем обновление…</span>
              </span>
              {pct !== null && <span className="font-mono tabular-nums text-muted">{pct}%</span>}
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-fg/12">
              <div
                className="h-full rounded-full bg-accent transition-[width] duration-150"
                style={{ width: `${pct ?? 25}%` }}
              />
            </div>
            {playing && (
              <p className="text-[12px] text-muted">
                Музыка не прервётся — перезапустим плеер, когда доиграет текущий трек.
              </p>
            )}
          </div>
        )}

        {phase === 'waiting_track' && (
          <div className="mx-5 mt-3.5 rounded-xl border border-accent/30 bg-accent/10 px-3.5 py-2.5 text-xs text-fg">
            Обновление скачано и проверено — ждём, пока доиграет текущий трек.
          </div>
        )}

        {phase === 'error' && error && (
          <div role="alert" className="select-text mx-5 mt-3.5 rounded-xl border border-danger/35 bg-danger/10 px-3.5 py-2.5 text-xs text-danger">
            {error}
          </div>
        )}

        <div className="px-5 pb-4 pt-4">
          {phase === 'waiting_track' ? (
            <div className="flex items-center justify-between gap-3">
              <button
                type="button"
                onClick={later}
                className="min-h-11 rounded-full px-3 text-[15px] font-semibold text-accent hover:bg-fg/5 active:bg-fg/10"
              >
                Скрыть окно
              </button>
              <button
                type="button"
                onClick={() => void applyWindowsUpdateNow()}
                className="min-h-11 rounded-full bg-accent px-5 text-[15px] font-semibold text-on-accent hover:brightness-110 active:scale-[0.98]"
              >
                Перезапустить сейчас
              </button>
            </div>
          ) : (
            <>
              <div className="flex items-center justify-between gap-3">
                <button
                  type="button"
                  disabled={phase === 'applying'}
                  onClick={later}
                  className="min-h-11 rounded-full px-3 text-[15px] font-semibold text-accent hover:bg-fg/5 active:bg-fg/10 disabled:opacity-40"
                >
                  Позже
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={install}
                  className="inline-flex min-h-11 items-center gap-2 rounded-full bg-accent px-6 text-[15px] font-semibold text-on-accent hover:brightness-110 active:scale-[0.98] disabled:opacity-70"
                >
                  {busy && <Spinner size={15} />}
                  {phase === 'applying'
                    ? 'Перезапускаем…'
                    : phase === 'downloading'
                      ? 'Загрузка…'
                      : phase === 'error'
                        ? 'Повторить'
                        : 'Обновить'}
                </button>
              </div>
              {playing && phase === 'idle' && (
                <p className="mt-2 text-center text-[11.5px] text-muted">
                  Скачается в фоне и обновится после окончания текущего трека
                </p>
              )}
              {phase === 'idle' && (
                <div className="mt-1 flex justify-center">
                  <button
                    type="button"
                    onClick={skip}
                    className="min-h-9 rounded-full px-3 text-xs font-medium text-muted hover:text-fg"
                  >
                    Пропустить эту версию
                  </button>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}
