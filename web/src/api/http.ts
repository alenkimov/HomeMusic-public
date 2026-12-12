import {
  invalidateAlbumPages as invalidateAlbumQueries,
  invalidateHttpPrefix,
  queryClient,
  resetQueryCache,
  setQueryAccount,
} from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { hubFetch, noteAnswer, suspect } from '../lib/reach';
import type { LiveSearchResult, ProgressEvent, SearchScope, SearchSnapshot, SourceStatus } from './types';

export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = 'ApiError';
  }
}

/** Fired when the server answers 401: the app switches to the login screen. */
export const UNAUTHORIZED_EVENT = 'hm:unauthorized';

let apiAccount: number | null = null;
let apiSession = new AbortController();

/** The lifetime of work started by the current account, including multi-request actions. */
export const apiSessionSignal = (): AbortSignal => apiSession.signal;

/** The account the requests are made for (null: signed out). */
export const currentApiAccount = (): number | null => apiAccount;

export function setApiAccount(account: number | null) {
  if (account === apiAccount) return;
  const prev = apiAccount;
  apiAccount = account;
  setQueryAccount(account);
  const old = apiSession;
  apiSession = new AbortController();
  // Initial cold-start binding (null -> account) must preserve IndexedDB snapshots;
  // switching accounts or signing out wipes cached state.
  if (prev !== null || account === null) resetQueryCache();
  old.abort();
}

export function requestSignal(signal?: AbortSignal): AbortSignal {
  return signal ? AbortSignal.any([apiSession.signal, signal]) : apiSession.signal;
}

export function accountHeaders(accept: string): Record<string, string> {
  return apiAccount == null ? { Accept: accept } : { Accept: accept, 'X-HomeMusic-Account': String(apiAccount) };
}

export function onUnauthorized(path: string) {
  if (!path.startsWith('/api/auth/login') && !path.startsWith('/api/auth/register') && !path.startsWith('/api/auth/email/')) {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
}

function detailToMessage(detail: unknown, status: number): string {
  if (typeof detail === 'string' && detail) return detail;
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{loc, msg, type}]
    const msgs = detail
      .map((d) => (d && typeof d === 'object' && 'msg' in d ? String((d as { msg: unknown }).msg) : ''))
      .filter(Boolean);
    if (msgs.length) return `Неверные данные: ${msgs.join('; ')}`;
  }
  if (status === 401) return 'Требуется вход';
  if (status === 403) return 'Нет доступа';
  if (status === 404) return 'Не найдено';
  if (status === 413) return 'Файл слишком большой';
  if (status === 429) return 'Слишком много запросов, попробуйте позже';
  if (status >= 500) return 'Ошибка сервера';
  return `Ошибка ${status}`;
}

export async function errorFromResponse(res: Response, signal: AbortSignal): Promise<ApiError> {
  let detail: unknown;
  try {
    detail = ((await res.json()) as { detail?: unknown }).detail;
  } catch {
    /* not JSON */
  }
  signal.throwIfAborted();
  return new ApiError(res.status, detailToMessage(detail, res.status));
}

export type Query = Record<string, string | number | boolean | null | undefined>;

export function withQuery(path: string, query?: Query): string {
  if (!query) return path;
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null && v !== '') p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `${path}?${s}` : path;
}

export interface RequestOpts {
  json?: unknown;
  form?: FormData;
  signal?: AbortSignal;
}

export async function request<T>(method: string, path: string, opts: RequestOpts = {}): Promise<T> {
  const signal = requestSignal(opts.signal);
  const headers = accountHeaders('application/json');
  let body: BodyInit | undefined;
  if (opts.json !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(opts.json);
  } else if (opts.form) {
    body = opts.form;
  }
  let res: Response;
  try {
    res = await hubFetch(path, { method, headers, body, credentials: 'include', signal });
  } catch (e) {
    signal.throwIfAborted();
    if ((e as Error).name === 'AbortError') throw e;
    throw new ApiError(0, 'Нет связи с сервером');
  }
  signal.throwIfAborted();
  if (!res.ok) {
    const error = await errorFromResponse(res, signal);
    if (res.status === 401) onUnauthorized(path);
    throw error;
  }
  if (res.status === 204) return undefined as T;
  const ct = res.headers.get('content-type') ?? '';
  if (!ct.includes('json')) return undefined as T;
  const data = await res.json() as T;
  signal.throwIfAborted();
  return data;
}

// Short-lived cache for GET pages backed by TanStack Query (`docs/adr/0004-web-query-cache.md`).
const CACHE_TTL = 3 * 60 * 1000;

export async function cachedGet<T>(path: string, signal?: AbortSignal, fresh = false): Promise<T> {
  const session = requestSignal(signal);
  session.throwIfAborted();
  const hit = fresh ? undefined : peekCache<T>(path);
  if (hit !== undefined) return hit;
  const data = await request<T>('GET', path, { signal });
  session.throwIfAborted();
  queryClient.setQueryData(qk.http(path), data);
  return data;
}

export function peekCache<T>(path: string): T | undefined {
  const state = queryClient.getQueryState<T>(qk.http(path));
  return state?.data !== undefined && Date.now() - state.dataUpdatedAt < CACHE_TTL ? state.data : undefined;
}

export function invalidateCache(prefix = '') {
  invalidateHttpPrefix(prefix);
}

export function invalidateAlbumPages() {
  invalidateAlbumQueries();
}

export async function progressRequest<T>(path: string, signal: AbortSignal, opts: {
  onSources: (sources: SourceStatus[]) => void;
  onPartial?: (data: T) => void;
  unavailable: string;
  interrupted: string;
}): Promise<T> {
  let response: Response;
  try {
    response = await hubFetch(path, { credentials: 'include', signal, headers: accountHeaders('application/x-ndjson') });
  } catch (e) {
    signal.throwIfAborted();
    if (isAbort(e)) throw e;
    throw new ApiError(0, 'Нет связи с сервером');
  }
  signal.throwIfAborted();
  if (!response.ok) {
    const error = await errorFromResponse(response, signal);
    if (response.status === 401) onUnauthorized(path);
    throw error;
  }
  if (!response.body || !response.headers.get('content-type')?.includes('application/x-ndjson')) {
    throw new ApiError(502, opts.unavailable);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  const statuses = new Map<string, SourceStatus>();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      signal.throwIfAborted();
      if (done) throw new ApiError(502, opts.interrupted);
      buffer += decoder.decode(value, { stream: true });
      let next: number;
      while ((next = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, next);
        buffer = buffer.slice(next + 1);
        if (!line.trim()) continue;
        const event = JSON.parse(line) as ProgressEvent<T>;
        if (event.type === 'error') throw new ApiError(502, event.data);
        if (event.type === 'done') return event.data;
        if (event.type === 'partial') {
          opts.onPartial?.(event.data);
        } else {
          if (event.type === 'sources') {
            statuses.clear();
            for (const source of event.data) statuses.set(source.service, source);
          } else {
            statuses.set(event.data.service, event.data);
          }
          opts.onSources([...statuses.values()]);
        }
      }
    }
  } finally {
    await reader.cancel().catch((e) => console.debug('progress stream cancel failed', e));
  }
}

export async function catalogPage<T>(path: string, title: string, signal?: AbortSignal, fresh = false,
  onSources?: (sources: SourceStatus[]) => void): Promise<T> {
  if (!signal || !onSources) return cachedGet<T>(path, signal, fresh);
  const session = requestSignal(signal);
  session.throwIfAborted();
  const hit = fresh ? undefined : peekCache<T>(path);
  if (hit !== undefined) return hit;
  const data = await progressRequest<T>(path, session, {
    onSources,
    unavailable: title,
    interrupted: 'Загрузка прервалась',
  });
  session.throwIfAborted();
  queryClient.setQueryData(qk.http(path), data);
  return data;
}

export const searchStreamPath = (q: string, scope: SearchScope) => withQuery('/api/search/stream', { q, scope });

export async function searchLive(q: string, scope: SearchScope, update: (snapshot: SearchSnapshot) => void, signal: AbortSignal) {
  const session = requestSignal(signal);
  session.throwIfAborted();
  const path = searchStreamPath(q, scope);
  const hit = peekCache<SearchSnapshot>(path);
  if (hit) {
    update(hit);
    return;
  }
  let snapshot: SearchSnapshot = { sources: [] };
  const data = await progressRequest<LiveSearchResult>(path, session, {
    onSources: (sources) => update(snapshot = { ...snapshot, sources }),
    onPartial: (data) => update(snapshot = { ...snapshot, data }),
    unavailable: 'Поиск недоступен',
    interrupted: 'Поиск прервался',
  });
  session.throwIfAborted();
  snapshot = { ...snapshot, data };
  queryClient.setQueryData(qk.http(path), snapshot);
  update(snapshot);
}

/** multipart POST via XMLHttpRequest to get upload progress (0..1). */
export function uploadWithProgress<T>(
  url: string,
  form: FormData,
  onProgress?: (fraction: number) => void,
  signal?: AbortSignal,
  method = 'POST',
): Promise<T> {
  const lifetime = requestSignal(signal);
  return new Promise<T>((resolve, reject) => {
    lifetime.throwIfAborted();
    const xhr = new XMLHttpRequest();
    xhr.open(method, url);
    xhr.withCredentials = true;
    for (const [name, value] of Object.entries(accountHeaders('application/json'))) xhr.setRequestHeader(name, value);
    xhr.upload.onprogress = (e) => {
      if (!lifetime.aborted && e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
    };
    const abort = () => xhr.abort();
    lifetime.addEventListener('abort', abort, { once: true });
    xhr.onloadend = () => lifetime.removeEventListener('abort', abort);
    xhr.onload = () => {
      if (lifetime.aborted) return reject(lifetime.reason);
      noteAnswer(xhr.status, (name) => xhr.getResponseHeader(name));
      let data: unknown;
      try {
        data = xhr.responseText ? JSON.parse(xhr.responseText) : undefined;
      } catch {
        data = undefined;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data as T);
      } else {
        if (xhr.status === 401) onUnauthorized(url);
        const detail = data && typeof data === 'object' ? (data as { detail?: unknown }).detail : undefined;
        reject(new ApiError(xhr.status, detailToMessage(detail, xhr.status)));
      }
    };
    xhr.onerror = () => {
      if (!lifetime.aborted) suspect();
      reject(lifetime.aborted ? lifetime.reason : new ApiError(0, 'Нет связи с сервером'));
    };
    xhr.onabort = () => reject(lifetime.reason ?? new DOMException('Aborted', 'AbortError'));
    xhr.send(form);
  });
}

/** What went wrong, in words to show. An error's own words where it has them — the Hub's answer (`ApiError`), a
 * text handed over as it is, a browser's error by its message or, lacking one, its name. «Неизвестная ошибка» is
 * said only of what says nothing at all of itself, and then with whatever it is, so that it can be looked for. */
export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  if (typeof e === 'string' && e.trim()) return e;
  if (e instanceof Error) return e.message || (e.name && e.name !== 'Error' ? `Ошибка браузера: ${e.name}` : 'Неизвестная ошибка');
  if (e && typeof e === 'object') {
    const o = e as { message?: unknown; detail?: unknown; error?: unknown };
    for (const v of [o.message, o.detail, o.error]) if (typeof v === 'string' && v.trim()) return v;
  }
  let what = '';
  try {
    what = e === undefined || e === null ? '' : (JSON.stringify(e) ?? '');
  } catch {
    what = '';
  }
  return what && what !== '{}' ? `Неизвестная ошибка: ${what.slice(0, 200)}` : 'Неизвестная ошибка';
}

export const isAbort = (e: unknown) => e instanceof DOMException && e.name === 'AbortError';
