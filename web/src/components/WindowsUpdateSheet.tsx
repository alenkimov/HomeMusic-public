import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { api } from '../api/client';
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
import { isNewerVersion } from '../lib/versionTuple';
import {
  applyWindowsUpdateNow,
  dismissWindowsUpdate,
  skipWindowsUpdate,
  startWindowsUpdate,
  useWindowsUpdateState,
  type WindowsUpdatePhase,
} from '../lib/windowsUpdate';
import { NativeUpdateModal } from './NativeUpdateModal';
import { fmtVersion, formatMegabytes, pickReleases } from './ReleaseNotesList';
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
  const picked = useMemo(
    () => pickReleases(versionData?.releases ?? [], currentName, latest?.version_name ?? null),
    [versionData?.releases, currentName, latest?.version_name],
  );
  const hasUpdate = Boolean(latest?.available && isNewerVersion(currentName, currentCode, latest.version_name, latestCode));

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

  if (!open || !latest) return null;

  const isPortable = windowsInstallMode() === 'portable' && Boolean(latest.portable_url);
  const rawBytes = isPortable ? (latest.portable_size_bytes ?? latest.size_bytes) : latest.size_bytes;

  return (
    <NativeUpdateModal
      open
      title="Доступно обновление"
      currentLabel={fmtVersion(currentName, currentCode)}
      latestLabel={fmtVersion(latest.version_name, latestCode)}
      sizeLabel={formatMegabytes(rawBytes)}
      releases={picked}
      fallback="Доступна новая версия приложения HomeMusic для Windows."
      dismissible={phase !== 'applying'}
      iconClassName="text-accent"
      onClose={later}
    >
      <WindowsUpdateFooter
        phase={phase}
        downloadedBytes={downloadedBytes}
        totalBytes={totalBytes}
        error={error}
        playing={playing}
        onLater={later}
        onSkip={skip}
        onInstall={install}
      />
    </NativeUpdateModal>
  );
}

function WindowsUpdateFooter({
  phase,
  downloadedBytes,
  totalBytes,
  error,
  playing,
  onLater,
  onSkip,
  onInstall,
}: {
  phase: WindowsUpdatePhase;
  downloadedBytes: number;
  totalBytes: number;
  error: string | null;
  playing: boolean;
  onLater: () => void;
  onSkip: () => void;
  onInstall: () => void;
}) {
  const pct = totalBytes > 0
    ? Math.min(100, Math.max(0, Math.round((downloadedBytes / totalBytes) * 100)))
    : null;
  const busy = phase === 'downloading' || phase === 'applying';

  return (
    <>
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
              onClick={onLater}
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
                onClick={onLater}
                className="min-h-11 rounded-full px-3 text-[15px] font-semibold text-accent hover:bg-fg/5 active:bg-fg/10 disabled:opacity-40"
              >
                Позже
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={onInstall}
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
                  onClick={onSkip}
                  className="min-h-9 rounded-full px-3 text-xs font-medium text-muted hover:text-fg"
                >
                  Пропустить эту версию
                </button>
              </div>
            )}
          </>
        )}
      </div>
    </>
  );
}
