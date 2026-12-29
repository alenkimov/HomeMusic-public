import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

class MemoryOpfs {
  readonly dirs = new Map<string, Map<string, Uint8Array>>();

  getDirectory = async () => this.makeDirHandle('__root__', null);

  private makeNotFound(msg: string): Error {
    const err = new Error(msg);
    err.name = 'NotFoundError';
    return err;
  }

  private makeDirHandle(name: string, files: Map<string, Uint8Array> | null) {
    return {
      kind: 'directory' as const,
      name,
      getDirectoryHandle: async (subName: string, opts?: { create?: boolean }) => {
        let sub = this.dirs.get(subName);
        if (!sub) {
          if (!opts?.create) throw this.makeNotFound(`Directory not found: ${subName}`);
          sub = new Map<string, Uint8Array>();
          this.dirs.set(subName, sub);
        }
        return this.makeDirHandle(subName, sub);
      },
      removeEntry: async (entryName: string) => {
        if (files) {
          if (!files.delete(entryName)) throw this.makeNotFound(`File not found: ${entryName}`);
          return;
        }
        if (!this.dirs.delete(entryName)) throw this.makeNotFound(`Directory not found: ${entryName}`);
      },
      getFileHandle: async (fileName: string, opts?: { create?: boolean }) => {
        if (!files) throw new Error('Root files not supported in mock');
        let content = files.get(fileName);
        if (!content) {
          if (!opts?.create) throw this.makeNotFound(`File not found: ${fileName}`);
          content = new Uint8Array(0);
          files.set(fileName, content);
        }
        return {
          kind: 'file' as const,
          name: fileName,
          getFile: async () => {
            const bytes = files.get(fileName) ?? new Uint8Array(0);
            return new File([Uint8Array.from(bytes)], fileName);
          },
          createWritable: async () => {
            const chunks: Uint8Array[] = [];
            return {
              write: async (data: Uint8Array | ArrayBuffer) => {
                chunks.push(data instanceof Uint8Array ? data : new Uint8Array(data));
              },
              close: async () => {
                const total = chunks.reduce((acc, c) => acc + c.byteLength, 0);
                const merged = new Uint8Array(total);
                let offset = 0;
                for (const c of chunks) {
                  merged.set(c, offset);
                  offset += c.byteLength;
                }
                files.set(fileName, merged);
              },
              abort: async () => {
                chunks.length = 0;
              },
            };
          },
        };
      },
    };
  }
}

function makeStreamResponse(chunks: Uint8Array[], totalSize?: number): Response {
  const total = totalSize ?? chunks.reduce((acc, c) => acc + c.byteLength, 0);
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const c of chunks) controller.enqueue(c);
      controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { 'content-length': String(total) },
  });
}

function installAudioMocks(samples = new Float32Array([0.1, -0.2, 0.3])) {
  class MockAudioContext {
    decodeAudioData = vi.fn(async () => ({ duration: 0.6 }));
    close = vi.fn(async () => {});
  }
  class MockOfflineAudioContext {
    destination = {};
    createBufferSource = vi.fn(() => ({
      buffer: null,
      connect: vi.fn(),
      start: vi.fn(),
    }));
    startRendering = vi.fn(async () => ({
      getChannelData: () => samples,
    }));
  }
  vi.stubGlobal('AudioContext', MockAudioContext);
  vi.stubGlobal('OfflineAudioContext', MockOfflineAudioContext);
}

describe('tinyAsrOffline', () => {
  let opfs: MemoryOpfs;

  beforeEach(() => {
    vi.resetModules();
    opfs = new MemoryOpfs();
    vi.stubGlobal('navigator', {
      onLine: true,
      storage: { getDirectory: opfs.getDirectory },
    });
    vi.stubGlobal('window', {
      isSecureContext: true,
      location: { hash: '#/offline', href: 'https://music.test/' },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout,
      clearTimeout,
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('uses beam = 4 and full TinyASR C/WASM contract in the worker source (R-060)', async () => {
    const mod = await import('../lib/tinyAsrOffline');
    expect(mod.TINYASR_BEAM_SIZE).toBe(4);
    expect(mod.TINYASR_WORKER_SOURCE).toContain('const BEAM = 4');
    expect(mod.TINYASR_WORKER_SOURCE).toContain('ex.tinyasr_file_new(modelPtr, langPair[0], BEAM, errPtr, 512)');
    expect(mod.TINYASR_WORKER_SOURCE).toContain("DecompressionStream('gzip')");
    for (const sym of [
      'tinyasr_alloc',
      'tinyasr_dealloc',
      'tinyasr_load',
      'tinyasr_file_new',
      'tinyasr_file_push',
      'tinyasr_file_finish',
      'tinyasr_file_next',
      'tinyasr_file_free',
    ]) {
      expect(mod.TINYASR_WORKER_SOURCE).toContain(sym);
    }
  });

  it('transitions not_downloaded -> downloading -> ready, then clears OPFS on remove', async () => {
    vi.spyOn(WebAssembly, 'validate').mockReturnValue(true);

    const fetchedUrls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        fetchedUrls.push(url);
        if (url.endsWith('tinyasr-relaxed.wasm')) {
          return makeStreamResponse([new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0])]);
        }
        if (url.endsWith('silero_vad.onnx.gz')) {
          return makeStreamResponse([new Uint8Array([1, 2, 3, 4]), new Uint8Array([5, 6])]);
        }
        if (url.endsWith('en-ru-uk.tzf.gz')) {
          return makeStreamResponse([new Uint8Array([10, 20, 30]), new Uint8Array([40, 50, 60])]);
        }
        return new Response(null, { status: 404 });
      }),
    );

    const mod = await import('../lib/tinyAsrOffline');
    mod.resetTinyAsrForTests();

    expect(await mod.getTinyAsrStatus()).toBe('not_downloaded');

    const dlPromise = mod.downloadTinyAsrModels();
    expect(mod.getTinyAsrState().status).toBe('downloading');
    await dlPromise;

    expect(mod.getTinyAsrState().status).toBe('ready');
    expect(mod.getTinyAsrState().progress.percent).toBe(100);
    expect(await mod.getTinyAsrStatus()).toBe('ready');
    expect(fetchedUrls).toEqual([
      mod.TINYASR_ARTIFACT_URLS.wasmRelaxed,
      mod.TINYASR_ARTIFACT_URLS.vad,
      mod.TINYASR_ARTIFACT_URLS.model,
    ]);

    const files = opfs.dirs.get('tinyasr');
    expect(files?.has('tinyasr-relaxed.wasm')).toBe(true);
    expect(files?.has('silero_vad.onnx.gz')).toBe(true);
    expect(files?.has('en-ru-uk.tzf.gz')).toBe(true);

    await mod.removeTinyAsrModels();
    expect(opfs.dirs.has('tinyasr')).toBe(false);
    expect(await mod.getTinyAsrStatus()).toBe('not_downloaded');
  });

  it('falls back to tinyasr.wasm when WebAssembly.validate returns false for relaxed SIMD', async () => {
    vi.spyOn(WebAssembly, 'validate').mockReturnValue(false);

    const fetchedUrls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        fetchedUrls.push(url);
        return makeStreamResponse([new Uint8Array([1, 2, 3, 4])]);
      }),
    );

    const mod = await import('../lib/tinyAsrOffline');
    mod.resetTinyAsrForTests();

    await mod.downloadTinyAsrModels();

    expect(fetchedUrls).toContain(mod.TINYASR_ARTIFACT_URLS.wasmFallback);
    expect(fetchedUrls).not.toContain(mod.TINYASR_ARTIFACT_URLS.wasmRelaxed);

    const files = opfs.dirs.get('tinyasr');
    expect(files?.has('tinyasr.wasm')).toBe(true);
    expect(files?.has('tinyasr-relaxed.wasm')).toBe(false);
    expect(await mod.getTinyAsrStatus()).toBe('ready');
  });
});

describe('voiceSearch on-device pipeline', () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubGlobal('document', {
      hidden: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    vi.stubGlobal('window', {
      isSecureContext: true,
      location: { hash: '#/search', href: 'https://music.test/' },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout,
      clearTimeout,
    });
    installAudioMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('rejects recordings shorter than 400ms as too_short without touching TinyASR', async () => {
    const downloadMock = vi.fn();
    const transcribeMock = vi.fn();

    vi.doMock('../lib/tinyAsrOffline', () => ({
      getTinyAsrStatus: vi.fn(async () => 'ready'),
      getTinyAsrState: vi.fn(() => ({ status: 'ready', progress: { loadedBytes: 1, totalBytes: 1, percent: 100 }, error: null })),
      subscribeTinyAsrState: vi.fn(() => () => {}),
      downloadTinyAsrModels: downloadMock,
      transcribeOfflinePcm16k: transcribeMock,
    }));

    const { recognizeRecordedVoice } = await import('../lib/voiceSearch');
    const result = await recognizeRecordedVoice(new Blob(['a'], { type: 'audio/webm' }), 350);

    expect(result).toEqual({ kind: 'too_short' });
    expect(downloadMock).not.toHaveBeenCalled();
    expect(transcribeMock).not.toHaveBeenCalled();
  });

  it('auto-downloads TinyASR with progress on first tap before recording, and skips on subsequent taps', async () => {
    let status: 'not_downloaded' | 'downloading' | 'ready' = 'not_downloaded';
    let percent = 0;
    const listeners = new Set<() => void>();

    const downloadMock = vi.fn(async () => {
      status = 'downloading';
      percent = 45;
      for (const fn of listeners) fn();
      percent = 100;
      status = 'ready';
      for (const fn of listeners) fn();
    });

    vi.doMock('../lib/tinyAsrOffline', () => ({
      getTinyAsrStatus: vi.fn(async () => status),
      getTinyAsrState: vi.fn(() => ({ status, progress: { loadedBytes: percent, totalBytes: 100, percent }, error: null })),
      subscribeTinyAsrState: vi.fn((cb: () => void) => {
        listeners.add(cb);
        return () => listeners.delete(cb);
      }),
      downloadTinyAsrModels: downloadMock,
      transcribeOfflinePcm16k: vi.fn(async () => 'би-2'),
    }));

    const { prepareTinyAsrForVoice } = await import('../lib/voiceSearch');
    const seenPercents: number[] = [];
    const firstDownloaded = await prepareTinyAsrForVoice((pct) => seenPercents.push(pct));

    expect(firstDownloaded).toBe(true);
    expect(downloadMock).toHaveBeenCalledTimes(1);
    expect(seenPercents).toEqual([0, 45, 100]);

    const secondDownloaded = await prepareTinyAsrForVoice();
    expect(secondDownloaded).toBe(false);
    expect(downloadMock).toHaveBeenCalledTimes(1);
  });

  it('transcribes recorded audio via TinyASR on-device regardless of network state', async () => {
    vi.stubGlobal('navigator', { onLine: false });

    const transcribeMock = vi.fn(async () => '  кино группа крови 2020  ');
    vi.doMock('../lib/tinyAsrOffline', () => ({
      getTinyAsrStatus: vi.fn(async () => 'ready'),
      getTinyAsrState: vi.fn(() => ({ status: 'ready', progress: { loadedBytes: 1, totalBytes: 1, percent: 100 }, error: null })),
      subscribeTinyAsrState: vi.fn(() => () => {}),
      downloadTinyAsrModels: vi.fn(),
      transcribeOfflinePcm16k: transcribeMock,
    }));

    const { recognizeRecordedVoice } = await import('../lib/voiceSearch');
    const result = await recognizeRecordedVoice(new Blob(['audio'], { type: 'audio/webm' }), 900);

    expect(result).toEqual({ kind: 'ok', text: 'кино группа крови 2020' });
    expect(transcribeMock).toHaveBeenCalledTimes(1);
  });
});
