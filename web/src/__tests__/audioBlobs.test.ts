import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  _audioBlobStats,
  audioBlobId,
  cachedAudioBlob,
  clearAudioBlobs,
  openAudioBlob,
  pinAudioBlob,
  releaseAudioBlob,
} from '../lib/audioBlobs';
import { resetHandles } from '../lib/deviceFiles';

describe('audioBlobs pinning and LRU lifecycle', () => {
  const originalStorage = navigator.storage;
  const revoked: string[] = [];
  let seq = 0;

  function mockOpfs(files: Map<string, File | Error>) {
    const getDirectory = vi.fn(async () => ({
      getDirectoryHandle: async (folder: string) => ({
        getFileHandle: async (encoded: string) => {
          const entry = files.get(`${folder}:${decodeURIComponent(encoded)}`);
          if (!entry) throw new DOMException('Not found', 'NotFoundError');
          if (entry instanceof Error) throw entry;
          return { getFile: async () => entry };
        },
      }),
    }));
    Object.defineProperty(navigator, 'storage', { value: { getDirectory }, configurable: true });
  }

  beforeEach(() => {
    revoked.length = 0;
    seq = 0;
    pinAudioBlob(null);
    clearAudioBlobs();
    resetHandles();
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:test/${++seq}`);
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation((url) => { revoked.push(url); });
  });

  afterEach(() => {
    pinAudioBlob(null);
    clearAudioBlobs();
    resetHandles();
    Object.defineProperty(navigator, 'storage', { value: originalStorage, configurable: true });
    vi.restoreAllMocks();
  });

  it('never revokes the pinned playing track even when 40 other tracks open and trigger LRU eviction', async () => {
    const files = new Map<string, File>();
    for (let i = 0; i < 45; i++) {
      files.set(`audio:lib:${i}`, new File(['audio-data'], `t${i}.mp3`, { type: 'audio/mpeg' }));
    }
    mockOpfs(files);

    const playing = await openAudioBlob('audio', 'lib:0', 'audio/mpeg', 10);
    expect(playing.status).toBe('ok');
    if (playing.status !== 'ok') return;
    pinAudioBlob(playing.id);

    for (let i = 1; i <= 40; i++) {
      const res = await openAudioBlob('audio', `lib:${i}`, 'audio/mpeg', 10);
      expect(res.status).toBe('ok');
    }

    expect(cachedAudioBlob('audio', 'lib:0')).toBe(playing.url);
    expect(revoked).not.toContain(playing.url);
    expect(_audioBlobStats().open).toBeLessThanOrEqual(24);
  });

  it('defers revoking a pinned track on release/clear until unpinned', async () => {
    const files = new Map<string, File>([
      ['heard:lib:7', new File(['12345'], '7.mp3', { type: 'audio/mpeg' })],
    ]);
    mockOpfs(files);

    const opened = await openAudioBlob('heard', 'lib:7', 'audio/mpeg', 5);
    expect(opened.status).toBe('ok');
    if (opened.status !== 'ok') return;
    pinAudioBlob(opened.id);

    releaseAudioBlob('heard', 'lib:7');
    expect(revoked).toEqual([]);
    expect(_audioBlobStats().pendingRevokes).toBe(1);

    pinAudioBlob(audioBlobId('audio', 'lib:99'));
    expect(revoked).toEqual([opened.url]);
    expect(_audioBlobStats().pendingRevokes).toBe(0);
  });

  it('distinguishes missing/truncated files from transient OPFS errors', async () => {
    const files = new Map<string, File | Error>([
      ['audio:lib:short', new File(['12'], 'short.mp3', { type: 'audio/mpeg' })],
      ['audio:lib:err', new DOMException('Connection is lost', 'UnknownError')],
    ]);
    mockOpfs(files);

    expect(await openAudioBlob('audio', 'lib:absent', 'audio/mpeg', 10)).toEqual({ status: 'missing' });
    expect(await openAudioBlob('audio', 'lib:short', 'audio/mpeg', 10)).toEqual({ status: 'missing' });
    const failed = await openAudioBlob('audio', 'lib:err', 'audio/mpeg', 10);
    expect(failed.status).toBe('error');
  });
});
