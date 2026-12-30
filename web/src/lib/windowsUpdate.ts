import type { WindowsLatestOut } from '../api/types';
import { markRestartAutoplay, persistListening, persistNextTrackForRestart } from './listenPersistence';
import { automaticIndex } from './listenQueue';
import { listenBusy, setTrackEndBarrier } from './listenState';
import { getNativeWindows, windowsInstallMode } from './nativeWindows';
import { createUpdateStore, type UpdateDismissState } from './updateDismissStore';

export type WindowsUpdatePhase = 'idle' | 'downloading' | 'waiting_track' | 'applying' | 'error';

export interface WindowsUpdateState extends UpdateDismissState {
  phase: WindowsUpdatePhase;
  targetVersion: string | null;
  targetCode: number;
  downloadedBytes: number;
  totalBytes: number;
  error: string | null;
}

const store = createUpdateStore<WindowsUpdateState>('hm-windows-update-skipped', (base) => ({
  ...base,
  phase: 'idle',
  targetVersion: null,
  targetCode: 0,
  downloadedBytes: 0,
  totalBytes: 0,
  error: null,
}));

let pollTimer: ReturnType<typeof setInterval> | null = null;

function stopPolling(): void {
  if (pollTimer !== null) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

export const getWindowsUpdateState = store.getState;
export const openWindowsUpdate = store.open;
export const dismissWindowsUpdate = store.dismiss;
export const skipWindowsUpdate = store.skip;

export function useWindowsUpdateState(): WindowsUpdateState {
  return store.useState();
}

export async function applyWindowsUpdateNow(opts?: { alreadyPersisted?: boolean }): Promise<void> {
  const bridge = getNativeWindows();
  if (!bridge || store.getState().phase === 'applying') return;
  stopPolling();
  setTrackEndBarrier(null);

  if (!opts?.alreadyPersisted) {
    markRestartAutoplay();
    persistListening(true);
  }

  store.patch({ manualOpen: false, phase: 'applying', error: null });
  const reply = await bridge.send('applyDownloadedUpdate');
  if (!reply.ok) {
    store.patch({
      manualOpen: true,
      phase: 'error',
      error: reply.error ?? 'Не удалось запустить установку обновления',
    });
  }
}

function armTrackEndOrApplyNow(versionCode: number): void {
  if (!listenBusy()) {
    void applyWindowsUpdateNow();
    return;
  }
  setTrackEndBarrier(() => {
    const nextIdx = automaticIndex(true);
    if (nextIdx >= 0) {
      persistNextTrackForRestart(nextIdx);
    } else {
      persistListening(true);
    }
    void applyWindowsUpdateNow({ alreadyPersisted: true });
    return true;
  });
  store.patch((prev) => ({
    ...prev,
    manualOpen: false,
    dismissedCode: versionCode > 0 ? versionCode : prev.dismissedCode,
    phase: 'waiting_track',
    error: null,
  }));
}

export async function startWindowsUpdate(latest: WindowsLatestOut): Promise<void> {
  const bridge = getNativeWindows();
  if (!bridge) return;
  const cur = store.getState();
  if (cur.phase === 'downloading' || cur.phase === 'applying') return;
  if (cur.phase === 'waiting_track' && cur.targetCode === latest.version_code) {
    await applyWindowsUpdateNow();
    return;
  }

  const mode = windowsInstallMode();
  const usePortable = mode === 'portable' && Boolean(latest.portable_url);
  const url = usePortable
    ? (latest.portable_url ?? '/api/windows/HomeMusic-Portable.exe')
    : (latest.download_url ?? '/api/windows/HomeMusic-Setup.exe');
  const sha256 = usePortable ? latest.portable_sha256 : latest.sha256;
  const expectedSize = (usePortable ? latest.portable_size_bytes : latest.size_bytes) ?? latest.size_bytes ?? 0;
  const versionName = latest.version_name ?? String(latest.version_code);
  const versionCode = latest.version_code;

  stopPolling();
  setTrackEndBarrier(null);
  store.patch({
    phase: 'downloading',
    targetVersion: versionName,
    targetCode: versionCode,
    downloadedBytes: 0,
    totalBytes: expectedSize,
    error: null,
  });

  const reply = await bridge.send('startUpdateDownload', {
    url,
    version: versionName,
    sha256: sha256 ?? undefined,
  });

  if (!reply.ok) {
    store.patch({
      phase: 'error',
      error: reply.error ?? 'Не удалось начать скачивание обновления',
    });
    return;
  }

  if (reply.status?.state === 'ready') {
    store.patch({
      downloadedBytes: reply.status.downloaded_bytes,
      totalBytes: reply.status.total_bytes || expectedSize,
    });
    armTrackEndOrApplyNow(versionCode);
    return;
  }

  pollTimer = setInterval(() => {
    void (async () => {
      const poll = await bridge.send('getUpdateStatus');
      const st = poll.status;
      if (!poll.ok || !st) return;

      if (st.state === 'downloading') {
        store.patch((prev) => ({
          ...prev,
          downloadedBytes: st.downloaded_bytes,
          totalBytes: st.total_bytes || prev.totalBytes,
        }));
      } else if (st.state === 'ready') {
        stopPolling();
        store.patch({
          downloadedBytes: st.downloaded_bytes,
          totalBytes: st.total_bytes || st.downloaded_bytes,
        });
        armTrackEndOrApplyNow(versionCode);
      } else if (st.state === 'error') {
        stopPolling();
        store.patch({
          phase: 'error',
          error: st.error ?? 'Ошибка при загрузке обновления',
        });
      }
    })();
  }, 200);
}

export function resetWindowsUpdateForTests(): void {
  stopPolling();
  setTrackEndBarrier(null);
  store.resetForTests();
}
