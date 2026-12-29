import { useEffect, useSyncExternalStore } from 'react';

export type TinyAsrStatus = 'not_downloaded' | 'downloading' | 'ready' | 'unsupported';
export type TinyAsrLang = 'ru' | 'en' | 'uk';

export interface TinyAsrProgress {
  loadedBytes: number;
  totalBytes: number;
  percent: number;
}

export interface TinyAsrState {
  status: TinyAsrStatus;
  progress: TinyAsrProgress;
  error: string | null;
}

export const TINYASR_BEAM_SIZE = 4;

export const TINYASR_ARTIFACT_URLS = {
  wasmRelaxed: 'https://dkaraush.github.io/tinyasr/web/tinyasr-relaxed.wasm',
  wasmFallback: 'https://dkaraush.github.io/tinyasr/web/tinyasr.wasm',
  model: 'https://dkaraush.github.io/tinyasr/models/en-ru-uk.tzf.gz',
  vad: 'https://dkaraush.github.io/tinyasr/models/silero_vad.onnx.gz',
} as const;

const OPFS_DIR = 'tinyasr';
const FILE_WASM_RELAXED = 'tinyasr-relaxed.wasm';
const FILE_WASM_FALLBACK = 'tinyasr.wasm';
const FILE_MODEL = 'en-ru-uk.tzf.gz';
const FILE_VAD = 'silero_vad.onnx.gz';
const EST_WASM_BYTES = 881_000;
const EST_VAD_BYTES = 1_940_000;
const EST_MODEL_BYTES = 33_400_000;

// Minimal valid WASM module using i32x4.relaxed_trunc_f32x4_s (0xfd 0x81 0x02) to detect Relaxed SIMD support.
const RELAXED_SIMD_PROBE: Uint8Array<ArrayBuffer> = new Uint8Array([
  0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 96, 0, 1, 123, 3, 2, 1, 0, 10, 25, 1, 23, 0,
  253, 12, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 253, 129, 2, 11,
]);

const ZERO_PROGRESS: TinyAsrProgress = { loadedBytes: 0, totalBytes: 0, percent: 0 };

export function isTinyAsrSupported(): boolean {
  if (typeof navigator === 'undefined' || typeof navigator.storage?.getDirectory !== 'function') return false;
  if (typeof WebAssembly === 'undefined') return false;
  if (typeof window !== 'undefined' && window.isSecureContext === false) return false;
  return true;
}

let state: TinyAsrState = {
  status: isTinyAsrSupported() ? 'not_downloaded' : 'unsupported',
  progress: ZERO_PROGRESS,
  error: null,
};

let checkedOnce = false;
let activeDownload: Promise<void> | null = null;
const subs = new Set<() => void>();

function emit(patch: Partial<TinyAsrState>): void {
  state = { ...state, ...patch };
  for (const fn of subs) fn();
}

export function subscribeTinyAsrState(cb: () => void): () => void {
  subs.add(cb);
  return () => { subs.delete(cb); };
}

export function getTinyAsrState(): TinyAsrState {
  return state;
}

const isNotFoundError = (err: unknown): boolean => err instanceof Error && err.name === 'NotFoundError';

async function getFileSize(dir: FileSystemDirectoryHandle, name: string): Promise<number> {
  try {
    const handle = await dir.getFileHandle(name, { create: false });
    return (await handle.getFile()).size;
  } catch (err) {
    if (isNotFoundError(err)) return 0;
    throw err;
  }
}

async function resolveWasmFileName(dir: FileSystemDirectoryHandle): Promise<string | null> {
  if ((await getFileSize(dir, FILE_WASM_RELAXED)) > 0) return FILE_WASM_RELAXED;
  if ((await getFileSize(dir, FILE_WASM_FALLBACK)) > 0) return FILE_WASM_FALLBACK;
  return null;
}

async function checkOpfsReady(): Promise<boolean> {
  const root = await navigator.storage.getDirectory();
  let dir: FileSystemDirectoryHandle;
  try {
    dir = await root.getDirectoryHandle(OPFS_DIR, { create: false });
  } catch (err) {
    if (isNotFoundError(err)) return false;
    throw err;
  }
  const [wasmName, modelSize, vadSize] = await Promise.all([
    resolveWasmFileName(dir),
    getFileSize(dir, FILE_MODEL),
    getFileSize(dir, FILE_VAD),
  ]);
  return Boolean(wasmName && modelSize > 0 && vadSize > 0);
}

export async function getTinyAsrStatus(): Promise<TinyAsrStatus> {
  if (!isTinyAsrSupported()) {
    checkedOnce = true;
    if (state.status !== 'unsupported') emit({ status: 'unsupported' });
    return 'unsupported';
  }
  if (activeDownload) return 'downloading';
  try {
    const ready = await checkOpfsReady();
    checkedOnce = true;
    const next: TinyAsrStatus = ready ? 'ready' : 'not_downloaded';
    if (state.status !== next) emit({ status: next });
    return next;
  } catch (err) {
    console.debug('tinyasr status check failed', err);
    return state.status;
  }
}

export function useTinyAsrState(): TinyAsrState {
  const snap = useSyncExternalStore(subscribeTinyAsrState, getTinyAsrState, getTinyAsrState);
  useEffect(() => {
    if (!checkedOnce) void getTinyAsrStatus();
  }, []);
  return snap;
}

async function removeEntryQuietly(dir: FileSystemDirectoryHandle, name: string, recursive = false): Promise<void> {
  try {
    await dir.removeEntry(name, { recursive });
  } catch (err) {
    if (!isNotFoundError(err)) console.debug(`tinyasr removeEntry(${name}) failed`, err);
  }
}

async function writeOpfsBytes(dir: FileSystemDirectoryHandle, name: string, bytes: Uint8Array<ArrayBuffer>): Promise<void> {
  const handle = await dir.getFileHandle(name, { create: true });
  const writable = await handle.createWritable();
  await writable.write(bytes);
  await writable.close();
}

function validateWasmBytes(bytes: Uint8Array<ArrayBuffer>): boolean {
  try {
    return WebAssembly.validate(bytes);
  } catch (err) {
    console.debug('WebAssembly.validate threw', err);
    return false;
  }
}

async function fetchToMemoryOrOpfs(
  url: string,
  opfsTarget: { dir: FileSystemDirectoryHandle; name: string } | null,
  onProgress: (delta: number, contentLength: number | null) => void,
): Promise<Uint8Array<ArrayBuffer> | null> {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Ошибка загрузки (${res.status}): ${url}`);

  const rawLen = res.headers?.get('content-length');
  const parsedLen = rawLen ? Number.parseInt(rawLen, 10) : NaN;
  const contentLength = Number.isFinite(parsedLen) && parsedLen > 0 ? parsedLen : null;
  onProgress(0, contentLength);

  if (!res.body || typeof res.body.getReader !== 'function') {
    const buf = new Uint8Array(await res.arrayBuffer());
    if (buf.byteLength <= 0) throw new Error('Получен пустой файл');
    onProgress(buf.byteLength, contentLength ?? buf.byteLength);
    if (!opfsTarget) return buf;
    await writeOpfsBytes(opfsTarget.dir, opfsTarget.name, buf);
    return null;
  }

  const reader = res.body.getReader();
  const writable = opfsTarget
    ? await (await opfsTarget.dir.getFileHandle(opfsTarget.name, { create: true })).createWritable()
    : null;
  const chunks: Uint8Array<ArrayBuffer>[] = [];
  let total = 0;

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value && value.byteLength > 0) {
        const chunk = new Uint8Array(value);
        total += chunk.byteLength;
        if (writable) await writable.write(chunk);
        else chunks.push(chunk);
        onProgress(chunk.byteLength, contentLength);
      }
    }
    if (total <= 0) throw new Error('Получен пустой файл');
    if (writable) {
      await writable.close();
      return null;
    }
    const joined = new Uint8Array(total);
    let offset = 0;
    for (const c of chunks) {
      joined.set(c, offset);
      offset += c.byteLength;
    }
    return joined;
  } catch (err) {
    if (writable) {
      if (typeof writable.abort === 'function') {
        await writable.abort().catch((abortErr) => console.debug('tinyasr writable abort failed', abortErr));
      }
      if (opfsTarget) await removeEntryQuietly(opfsTarget.dir, opfsTarget.name);
    }
    throw err;
  }
}

export async function downloadTinyAsrModels(): Promise<void> {
  if (!isTinyAsrSupported()) throw new Error('Офлайн-распознавание не поддерживается в этом браузере');
  if (activeDownload) return activeDownload;

  const task = (async () => {
    let wasmTotal = EST_WASM_BYTES;
    let vadTotal = EST_VAD_BYTES;
    let modelTotal = EST_MODEL_BYTES;
    let wasmLoaded = 0;
    let vadLoaded = 0;
    let modelLoaded = 0;

    const pushProgress = () => {
      const loadedBytes = wasmLoaded + vadLoaded + modelLoaded;
      const totalBytes = Math.max(loadedBytes, wasmTotal + vadTotal + modelTotal);
      const percent = totalBytes > 0 ? Math.min(100, Math.round((loadedBytes / totalBytes) * 100)) : 0;
      emit({ status: 'downloading', progress: { loadedBytes, totalBytes, percent }, error: null });
    };

    pushProgress();
    const root = await navigator.storage.getDirectory();
    const dir = await root.getDirectoryHandle(OPFS_DIR, { create: true });

    let wasmSaved = false;
    if (validateWasmBytes(RELAXED_SIMD_PROBE)) {
      try {
        const bytes = await fetchToMemoryOrOpfs(TINYASR_ARTIFACT_URLS.wasmRelaxed, null, (d, len) => {
          wasmLoaded += d;
          if (len) wasmTotal = len;
          pushProgress();
        });
        if (bytes && bytes.byteLength > 0 && validateWasmBytes(bytes)) {
          await writeOpfsBytes(dir, FILE_WASM_RELAXED, bytes);
          await removeEntryQuietly(dir, FILE_WASM_FALLBACK);
          wasmSaved = true;
        }
      } catch (err) {
        console.debug('tinyasr relaxed wasm unavailable, using fallback', err);
      }
    }

    if (!wasmSaved) {
      wasmLoaded = 0;
      wasmTotal = EST_WASM_BYTES;
      pushProgress();
      const bytes = await fetchToMemoryOrOpfs(TINYASR_ARTIFACT_URLS.wasmFallback, null, (d, len) => {
        wasmLoaded += d;
        if (len) wasmTotal = len;
        pushProgress();
      });
      if (!bytes || bytes.byteLength <= 0) throw new Error('Не удалось загрузить tinyasr.wasm');
      await writeOpfsBytes(dir, FILE_WASM_FALLBACK, bytes);
      await removeEntryQuietly(dir, FILE_WASM_RELAXED);
    }

    await fetchToMemoryOrOpfs(TINYASR_ARTIFACT_URLS.vad, { dir, name: FILE_VAD }, (d, len) => {
      vadLoaded += d;
      if (len) vadTotal = len;
      pushProgress();
    });
    await fetchToMemoryOrOpfs(TINYASR_ARTIFACT_URLS.model, { dir, name: FILE_MODEL }, (d, len) => {
      modelLoaded += d;
      if (len) modelTotal = len;
      pushProgress();
    });

    if (!(await checkOpfsReady())) throw new Error('Не удалось проверить целостность скачанных файлов');
    checkedOnce = true;
    const total = wasmLoaded + vadLoaded + modelLoaded;
    emit({ status: 'ready', progress: { loadedBytes: total, totalBytes: total, percent: 100 }, error: null });
  })();

  activeDownload = task;
  try {
    await task;
  } catch (err) {
    const message = err instanceof Error && err.message ? err.message : 'Не удалось скачать модель TinyASR';
    checkedOnce = false;
    const ready = await checkOpfsReady().catch((checkErr) => {
      console.debug('tinyasr post-error check failed', checkErr);
      return false;
    });
    emit({ status: ready ? 'ready' : 'not_downloaded', progress: ZERO_PROGRESS, error: message });
    throw err;
  } finally {
    if (activeDownload === task) activeDownload = null;
  }
}

// Single-threaded WASM Worker (no SharedArrayBuffer / COOP / COEP). BEAM = 4 is mandatory (R-060: beam = 1 drops zeros in numbers).
export const TINYASR_WORKER_SOURCE = `
let ex = null, modelPtr = 0;
const BEAM = ${TINYASR_BEAM_SIZE};
const mem = () => new Uint8Array(ex.memory.buffer);
const readCStr = (p) => {
  if (!p) return null;
  const m = mem(); let e = p;
  while (m[e]) e++;
  return new TextDecoder().decode(m.subarray(p, e));
};
const putBytes = (b) => { const p = ex.tinyasr_alloc(b.length); mem().set(b, p); return [p, b.length]; };
const freePair = (pair) => ex.tinyasr_dealloc(pair[0], pair[1]);
async function gunzipIfNeeded(buf) {
  const bytes = new Uint8Array(buf);
  if (bytes.length >= 2 && bytes[0] === 0x1f && bytes[1] === 0x8b) {
    if (typeof DecompressionStream === 'undefined') throw new Error('DecompressionStream is not supported');
    return new Uint8Array(await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer());
  }
  return bytes;
}
function joinWords(chunks) {
  let out = '';
  for (const w of chunks) {
    if (!w || typeof w.text !== 'string') continue;
    if (w.text === '\\n' || w.text === '\\n\\n') { out += ' '; continue; }
    if (out && !w.join) out += ' ';
    out += w.text;
  }
  return out.replace(/\\s+/g, ' ').trim();
}
function transcribePcm(pcm, lang) {
  const langPair = putBytes(new TextEncoder().encode((lang || 'ru') + '\\0'));
  const errPtr = ex.tinyasr_alloc(512); mem()[errPtr] = 0;
  const f = ex.tinyasr_file_new(modelPtr, langPair[0], BEAM, errPtr, 512);
  const errMsg = readCStr(errPtr); freePair(langPair); ex.tinyasr_dealloc(errPtr, 512);
  if (!f) throw new Error(errMsg || 'tinyasr_file_new failed');
  const words = [];
  const drain = () => {
    for (let ptr; (ptr = ex.tinyasr_file_next(f));) {
      const raw = readCStr(ptr);
      if (raw) { const parsed = JSON.parse(raw); if (Array.isArray(parsed)) words.push(...parsed); }
    }
  };
  try {
    for (let off = 0; off < pcm.length; off += 80000) {
      const s = pcm.subarray(off, Math.min(off + 80000, pcm.length));
      const p = ex.tinyasr_alloc(s.length * 4);
      try { new Float32Array(ex.memory.buffer, p, s.length).set(s); ex.tinyasr_file_push(f, p, s.length); }
      finally { ex.tinyasr_dealloc(p, s.length * 4); }
      drain();
    }
    ex.tinyasr_file_finish(f); drain();
    return joinWords(words);
  } finally { ex.tinyasr_file_free(f); }
}
onmessage = async (ev) => {
  const m = ev.data;
  try {
    if (m.type === 'init') {
      const [asr, vad] = await Promise.all([gunzipIfNeeded(m.modelGz), gunzipIfNeeded(m.vadGz)]);
      ex = new WebAssembly.Instance(new WebAssembly.Module(m.wasm), { env: { now: () => performance.now() / 1000 } }).exports;
      const a = putBytes(asr), v = putBytes(vad), ep = ex.tinyasr_alloc(256); mem()[ep] = 0;
      modelPtr = ex.tinyasr_load(a[0], a[1], v[0], v[1], ep, 256);
      const errMsg = readCStr(ep); freePair(a); freePair(v); ex.tinyasr_dealloc(ep, 256);
      if (!modelPtr) throw new Error(errMsg || 'tinyasr_load failed');
      postMessage({ type: 'ready', id: m.id });
    } else if (m.type === 'transcribe') {
      if (!modelPtr) throw new Error('TinyASR model is not loaded');
      postMessage({ type: 'result', id: m.id, text: transcribePcm(new Float32Array(m.pcm), m.lang) });
    }
  } catch (err) {
    postMessage({ type: 'error', id: m.id, message: err instanceof Error ? err.message : String(err) });
  }
};
`;

interface PendingWorkerJob {
  resolve: (text: string) => void;
  reject: (err: Error) => void;
}

let worker: Worker | null = null;
let workerReady: Promise<Worker> | null = null;
let workerJobSeq = 0;
const pendingJobs = new Map<number, PendingWorkerJob>();

function resetWorker(): void {
  if (worker) { worker.terminate(); worker = null; }
  workerReady = null;
  for (const job of pendingJobs.values()) job.reject(new Error('Офлайн-движок TinyASR остановлен'));
  pendingJobs.clear();
}

async function readOpfsBuffer(dir: FileSystemDirectoryHandle, name: string): Promise<ArrayBuffer> {
  const file = await (await dir.getFileHandle(name, { create: false })).getFile();
  if (file.size <= 0) throw new Error(`Файл ${name} повреждён`);
  return file.arrayBuffer();
}

async function ensureWorkerReady(): Promise<Worker> {
  if (workerReady) return workerReady;
  if (typeof Worker === 'undefined') throw new Error('Web Worker не поддерживается в этом окружении');

  workerReady = (async () => {
    const root = await navigator.storage.getDirectory();
    const dir = await root.getDirectoryHandle(OPFS_DIR, { create: false });
    const wasmName = await resolveWasmFileName(dir);
    if (!wasmName) throw new Error('Офлайн-модель TinyASR не скачана');

    const [wasm, modelGz, vadGz] = await Promise.all([
      readOpfsBuffer(dir, wasmName),
      readOpfsBuffer(dir, FILE_MODEL),
      readOpfsBuffer(dir, FILE_VAD),
    ]);

    const blobUrl = URL.createObjectURL(new Blob([TINYASR_WORKER_SOURCE], { type: 'text/javascript' }));
    const w = new Worker(blobUrl);
    URL.revokeObjectURL(blobUrl);
    worker = w;

    w.onmessage = (ev: MessageEvent<{ type: string; id: number; text?: string; message?: string }>) => {
      const job = pendingJobs.get(ev.data.id);
      if (!job) return;
      pendingJobs.delete(ev.data.id);
      if (ev.data.type === 'error') job.reject(new Error(ev.data.message || 'Ошибка офлайн-распознавания'));
      else job.resolve(ev.data.text ?? '');
    };
    w.onerror = (ev: ErrorEvent) => {
      const err = new Error(ev.message || 'Ошибка потока TinyASR');
      for (const job of pendingJobs.values()) job.reject(err);
      pendingJobs.clear();
      resetWorker();
    };

    const initId = ++workerJobSeq;
    await new Promise<string>((resolve, reject) => {
      pendingJobs.set(initId, { resolve, reject });
      w.postMessage({ type: 'init', id: initId, wasm, modelGz, vadGz }, [wasm, modelGz, vadGz]);
    });
    return w;
  })().catch((err) => { resetWorker(); throw err; });

  return workerReady;
}

export async function transcribeOfflinePcm16k(pcm: Float32Array, lang: TinyAsrLang = 'ru'): Promise<string> {
  if (pcm.length === 0) return '';
  const w = await ensureWorkerReady();
  const copy = new Float32Array(pcm.length);
  copy.set(pcm);
  const id = ++workerJobSeq;
  return new Promise<string>((resolve, reject) => {
    pendingJobs.set(id, { resolve, reject });
    w.postMessage({ type: 'transcribe', id, pcm: copy.buffer, lang }, [copy.buffer]);
  });
}

export async function removeTinyAsrModels(): Promise<void> {
  resetWorker();
  if (isTinyAsrSupported()) {
    const root = await navigator.storage.getDirectory();
    await removeEntryQuietly(root, OPFS_DIR, true);
  }
  checkedOnce = true;
  emit({ status: isTinyAsrSupported() ? 'not_downloaded' : 'unsupported', progress: ZERO_PROGRESS, error: null });
}

export function resetTinyAsrForTests(): void {
  resetWorker();
  checkedOnce = false;
  activeDownload = null;
  state = {
    status: isTinyAsrSupported() ? 'not_downloaded' : 'unsupported',
    progress: ZERO_PROGRESS,
    error: null,
  };
  subs.clear();
}
