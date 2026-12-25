/** Typed RPC bridge to `NativeOfflineStore.swift` (`Application Support/HomeMusicOffline/` + `hmfile://`).
 *
 * Inside the native Swift iPhone app, all offline audio (`audio`, `heard`, `wave`) and covers (`covers`) live on the
 * device's real APFS filesystem (`isExcludedFromBackup = true`) rather than inside WebKit's 15%-capped OPFS sandbox.
 * Audio downloads stream straight from Swift `URLSession` to disk (0 MB JS heap overhead), covers render via the
 * `hmfile://` `WKURLSchemeHandler`, and `AVPlayer` opens the local files directly in place.
 */

import { isNativeIos, postIosCommand } from './nativeIos';

interface FsReplyPayload {
  usage?: number;
  quota?: number;
  exists?: boolean;
  size?: number;
  contentType?: string;
  audioRef?: string;
}

interface FsWindow extends Window {
  __hmIosFsReply?: (
    reqId: number,
    ok: boolean,
    payload: FsReplyPayload,
    errName: string | null,
    errMsg: string | null,
  ) => void;
}

interface PendingReq {
  resolve: (payload: FsReplyPayload) => void;
  reject: (err: Error) => void;
}

const CHUNK_BYTES = 512 * 1024;
let nextReqId = 1;
let nextOpSeq = 1;
const pending = new Map<number, PendingReq>();

function ensureFsDispatcher(): void {
  if (typeof window === 'undefined') return;
  const w = window as FsWindow;
  if (typeof w.__hmIosFsReply === 'function') return;
  w.__hmIosFsReply = (reqId, ok, payload, errName, errMsg) => {
    const entry = pending.get(reqId);
    if (!entry) return;
    pending.delete(reqId);
    if (ok) {
      entry.resolve(payload ?? {});
      return;
    }
    const name = errName || 'Error';
    const msg = errMsg || 'Ошибка файлового хранилища iOS';
    if (name === 'QuotaExceededError' || name === 'AbortError') {
      entry.reject(new DOMException(msg, name));
      return;
    }
    const err = new Error(msg);
    err.name = name;
    entry.reject(err);
  };
}

function callFs(cmd: string, params: Record<string, unknown> = {}): Promise<FsReplyPayload> {
  ensureFsDispatcher();
  const reqId = nextReqId++;
  return new Promise<FsReplyPayload>((resolve, reject) => {
    pending.set(reqId, { resolve, reject });
    if (!postIosCommand(cmd, { reqId, ...params })) {
      pending.delete(reqId);
      reject(new Error('Нативный мост iOS недоступен'));
    }
  });
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = '';
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    const slice = bytes.subarray(i, Math.min(i + step, bytes.length));
    binary += String.fromCharCode(...slice);
  }
  return btoa(binary);
}

function resolveAbsoluteUrl(raw: string): string {
  if (raw.startsWith('http://') || raw.startsWith('https://') || raw.startsWith('hmfile://')) {
    return raw;
  }
  if (typeof window !== 'undefined') {
    try {
      return new URL(raw, window.location.origin).href;
    } catch {
      return raw;
    }
  }
  return raw;
}

export function iosOfflineFileUrl(dir: string, key: string): string {
  return `hmfile://offline/file?f=${encodeURIComponent(dir)}&k=${encodeURIComponent(key)}`;
}

export async function iosStorageEstimate(): Promise<{ usage: number; quota: number }> {
  const res = await callFs('fsEstimate');
  return {
    usage: typeof res.usage === 'number' && res.usage >= 0 ? res.usage : 0,
    quota: typeof res.quota === 'number' && res.quota >= 0 ? res.quota : 0,
  };
}

/** Query device storage estimate (real iPhone APFS free space on native iOS, `navigator.storage.estimate` on Android). */
export async function estimateDeviceStorage(): Promise<{ usage?: number; quota?: number } | undefined> {
  if (isNativeIos()) {
    return iosStorageEstimate().catch((e: unknown) => {
      console.debug('ios storage estimate failed', e);
      return undefined;
    });
  }
  return navigator.storage?.estimate?.().catch((e: unknown) => {
    console.debug('storage estimate failed', e);
    return undefined;
  });
}

export async function iosFileStat(dir: string, key: string): Promise<{ size: number } | null> {
  const res = await callFs('fsStat', { dir, key });
  if (!res.exists || typeof res.size !== 'number') return null;
  return { size: res.size };
}

export async function iosFileWrite(dir: string, key: string, blob: Blob): Promise<void> {
  const uploadId = `up_${nextOpSeq++}`;
  const buf = new Uint8Array(await blob.arrayBuffer());
  await callFs('fsWriteBegin', { uploadId, dir, key, mime: blob.type || '' });
  for (let offset = 0; offset < buf.length; offset += CHUNK_BYTES) {
    const slice = buf.subarray(offset, Math.min(offset + CHUNK_BYTES, buf.length));
    await callFs('fsWriteChunk', { uploadId, data: bytesToBase64(slice) });
  }
  await callFs('fsWriteCommit', { uploadId });
}

export async function iosFileDownload(
  dir: string,
  key: string,
  url: string,
  options: {
    headers?: Record<string, string>;
    maxBytes?: number;
    signal?: AbortSignal;
  } = {},
): Promise<{ size: number; contentType: string; audioRef: string | null }> {
  options.signal?.throwIfAborted();
  const downloadId = `dl_${nextOpSeq++}`;
  const onAbort = () => {
    postIosCommand('fsDownloadCancel', { downloadId });
  };
  options.signal?.addEventListener('abort', onAbort, { once: true });
  try {
    const res = await callFs('fsDownload', {
      downloadId,
      dir,
      key,
      url: resolveAbsoluteUrl(url),
      headers: options.headers ?? {},
      maxBytes: options.maxBytes ?? 0,
    });
    return {
      size: typeof res.size === 'number' ? res.size : 0,
      contentType: typeof res.contentType === 'string' && res.contentType ? res.contentType : 'audio/mpeg',
      audioRef: typeof res.audioRef === 'string' && res.audioRef ? res.audioRef : null,
    };
  } finally {
    options.signal?.removeEventListener('abort', onAbort);
  }
}

export async function iosFileRemove(dir: string, key: string): Promise<void> {
  await callFs('fsRemoveFile', { dir, key });
}

export async function iosFolderRemove(dir: string): Promise<void> {
  await callFs('fsRemoveFolder', { dir });
}
