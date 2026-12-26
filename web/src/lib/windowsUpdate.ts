import { useSyncExternalStore } from 'react';
import type { WindowsLatestOut } from '../api/types';
import { markRestartAutoplay, persistListening, persistNextTrackForRestart } from './listenPersistence';
import { automaticIndex } from './listenQueue';
import { listenBusy, setTrackEndBarrier } from './listenState';
import { getNativeWindows, windowsInstallMode } from './nativeWindows';

const SKIPPED_KEY = 'hm-windows-update-skipped';

export type WindowsUpdatePhase = 'idle' | 'downloading' | 'waiting_track' | 'applying' | 'error';

export interface WindowsUpdateState {
  manualOpen: boolean;
  dismissedCode: number | null;
  skippedCode: number | null;
  phase: WindowsUpdatePhase;
  targetVersion: string | null;
  targetCode: number;
  downloadedBytes: number;
  totalBytes: number;
  error: string | null;
}

function readSkipped(): number | null {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(SKIPPED_KEY) : null;
    const n = raw ? Number(raw) : NaN;
    return Number.isInteger(n) && n > 0 ? n : null;
  } catch {
    return null;
  }
}

let state: WindowsUpdateState = {
  manualOpen: false,
  dismissedCode: null,
  skippedCode: readSkipped(),
  phase: 'idle',
  targetVersion: null,
  targetCode: 0,
  downloadedBytes: 0,
  totalBytes: 0,
  error: null,
};

const listeners = new Set<() => void>();
let pollTimer: ReturnType<typeof setInterval> | null = null;

function emit(next: WindowsUpdateState): void {
  state = next;
  for (const fn of listeners) fn();
}

function stopPolling(): void {
  if (pollTimer !== null) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

export function getWindowsUpdateState(): WindowsUpdateState {
  return state;
}

export function useWindowsUpdateState(): WindowsUpdateState {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => {
        listeners.delete(cb);
      };
    },
    () => state,
    () => state,
  );
}

export function openWindowsUpdate(): void {
  emit({ ...state, manualOpen: true });
}

export function dismissWindowsUpdate(versionCode: number): void {
  emit({ ...state, manualOpen: false, dismissedCode: versionCode });
}

export function skipWindowsUpdate(versionCode: number): void {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(SKIPPED_KEY, String(versionCode));
    }
  } catch (e) {
    console.debug('skipWindowsUpdate storage write failed', e);
  }
  emit({
    ...state,
    manualOpen: false,
    dismissedCode: versionCode,
    skippedCode: versionCode,
  });
}

export function cancelWindowsTrackWait(): void {
  setTrackEndBarrier(null);
  if (state.phase === 'waiting_track') {
    emit({ ...state, phase: 'idle' });
  }
}

export async function applyWindowsUpdateNow(opts?: { alreadyPersisted?: boolean }): Promise<void> {
  const bridge = getNativeWindows();
  if (!bridge || state.phase === 'applying') return;
  stopPolling();
  setTrackEndBarrier(null);

  if (!opts?.alreadyPersisted) {
    markRestartAutoplay();
    persistListening(true);
  }

  emit({ ...state, manualOpen: false, phase: 'applying', error: null });
  const reply = await bridge.send('applyDownloadedUpdate');
  if (!reply.ok) {
    emit({
      ...state,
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
  emit({
    ...state,
    manualOpen: false,
    dismissedCode: versionCode > 0 ? versionCode : state.dismissedCode,
    phase: 'waiting_track',
    error: null,
  });
}

export async function startWindowsUpdate(latest: WindowsLatestOut): Promise<void> {
  const bridge = getNativeWindows();
  if (!bridge) return;
  if (state.phase === 'downloading' || state.phase === 'applying') return;
  if (state.phase === 'waiting_track' && state.targetCode === latest.version_code) {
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
  emit({
    ...state,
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
    emit({
      ...state,
      phase: 'error',
      error: reply.error ?? 'Не удалось начать скачивание обновления',
    });
    return;
  }

  if (reply.status?.state === 'ready') {
    emit({
      ...state,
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
        emit({
          ...state,
          downloadedBytes: st.downloaded_bytes,
          totalBytes: st.total_bytes || state.totalBytes,
        });
      } else if (st.state === 'ready') {
        stopPolling();
        emit({
          ...state,
          downloadedBytes: st.downloaded_bytes,
          totalBytes: st.total_bytes || st.downloaded_bytes,
        });
        armTrackEndOrApplyNow(versionCode);
      } else if (st.state === 'error') {
        stopPolling();
        emit({
          ...state,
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
  state = {
    manualOpen: false,
    dismissedCode: null,
    skippedCode: null,
    phase: 'idle',
    targetVersion: null,
    targetCode: 0,
    downloadedBytes: 0,
    totalBytes: 0,
    error: null,
  };
}
