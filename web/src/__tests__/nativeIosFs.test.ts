import { afterEach, describe, expect, it } from 'vitest';
import { openAudioBlob } from '../lib/audioBlobs';
import { roomRanOut } from '../lib/deviceFiles';
import {
  estimateDeviceStorage,
  iosFileDownload,
  iosFileStat,
  iosOfflineFileUrl,
} from '../lib/nativeIosFs';
import { offlineSupported } from '../lib/offline';

interface MockIosWindow {
  isSecureContext: boolean;
  location: { origin: string };
  HomeMusicIOS?: { versionName: string; versionCode: number; serverUrl: string };
  webkit?: {
    messageHandlers?: {
      homemusic?: { postMessage: (msg: Record<string, unknown>) => void };
    };
  };
  __hmIosFsReply?: (
    reqId: number,
    ok: boolean,
    payload: Record<string, unknown>,
    errName: string | null,
    errMsg: string | null,
  ) => void;
}

describe('Native iOS unlimited offline storage & browser offline gating', () => {
  const origWindow = globalThis.window;
  const origIdb = globalThis.indexedDB;

  afterEach(() => {
    if (origWindow === undefined) {
      Reflect.deleteProperty(globalThis, 'window');
    } else {
      globalThis.window = origWindow;
    }
    if (origIdb === undefined) {
      Reflect.deleteProperty(globalThis, 'indexedDB');
    } else {
      globalThis.indexedDB = origIdb;
    }
  });

  it('disables offlineSupported() in ordinary browser tabs and enables it inside native mobile apps', () => {
    const fakeWin: MockIosWindow = {
      isSecureContext: true,
      location: { origin: 'https://music.pleasedonthackme.ru' },
    };
    Object.assign(globalThis, { window: fakeWin, indexedDB: {} });
    expect(offlineSupported()).toBe(false);

    fakeWin.HomeMusicIOS = { versionName: '2026.12.63', versionCode: 20261263, serverUrl: 'https://music.pleasedonthackme.ru' };
    fakeWin.webkit = { messageHandlers: { homemusic: { postMessage: () => {} } } };
    expect(offlineSupported()).toBe(true);
  });

  it('routes storage estimates, direct downloads, hmfile:// URLs, and QuotaExceededError through Swift bridge', async () => {
    const files = new Map<string, number>();
    const fakeWin: MockIosWindow = {
      isSecureContext: true,
      location: { origin: 'https://music.pleasedonthackme.ru' },
      HomeMusicIOS: { versionName: '2026.12.63', versionCode: 20261263, serverUrl: 'https://music.pleasedonthackme.ru' },
    };
    fakeWin.webkit = {
      messageHandlers: {
        homemusic: {
          postMessage: (msg) => {
            const reqId = Number(msg.reqId);
            switch (msg.cmd) {
              case 'fsEstimate':
                fakeWin.__hmIosFsReply?.(reqId, true, { usage: 2_000_000_000, quota: 82_000_000_000 }, null, null);
                break;
              case 'fsDownload':
                if (msg.key === 'lib:full') {
                  fakeWin.__hmIosFsReply?.(reqId, false, {}, 'QuotaExceededError', 'Нет места');
                } else {
                  files.set(`${String(msg.dir)}:${String(msg.key)}`, 4_123_456);
                  fakeWin.__hmIosFsReply?.(reqId, true, { size: 4_123_456, contentType: 'audio/mp4', audioRef: 'ym:777' }, null, null);
                }
                break;
              case 'fsStat': {
                const sz = files.get(`${String(msg.dir)}:${String(msg.key)}`);
                fakeWin.__hmIosFsReply?.(reqId, true, sz != null ? { exists: true, size: sz } : { exists: false }, null, null);
                break;
              }
            }
          },
        },
      },
    };
    Object.assign(globalThis, { window: fakeWin, indexedDB: {} });

    const est = await estimateDeviceStorage();
    expect(est).toEqual({ usage: 2_000_000_000, quota: 82_000_000_000 });

    const dl = await iosFileDownload('audio', 'lib:42', '/api/listen/stream?ref=lib%3A42&q=mobile');
    expect(dl).toEqual({ size: 4_123_456, contentType: 'audio/mp4', audioRef: 'ym:777' });

    const st = await iosFileStat('audio', 'lib:42');
    expect(st).toEqual({ size: 4_123_456 });

    const opened = await openAudioBlob('audio', 'lib:42', 'audio/mp4', 4_123_456);
    expect(opened).toEqual({
      status: 'ok',
      id: 'audio:lib:42',
      url: iosOfflineFileUrl('audio', 'lib:42'),
    });

    await expect(iosFileDownload('audio', 'lib:full', '/api/listen/stream?ref=lib%3Afull')).rejects.toSatisfy(
      (err: unknown) => roomRanOut(err),
    );
  });
});
