import { describe, expect, it, vi } from 'vitest';

vi.mock('../lib/reach', () => ({
  hubFetch: vi.fn(),
  noteAnswer: vi.fn(),
  suspect: vi.fn(),
}));

import { ApiError, cachedGet, errorMessage, invalidateCache, isAbort, peekCache, withQuery } from '../api/http';
import { hubFetch } from '../lib/reach';

describe('http helpers', () => {
  it('builds query strings omitting empty values', () => {
    expect(withQuery('/api/tracks')).toBe('/api/tracks');
    expect(withQuery('/api/tracks', { q: 'radiohead', page: 2, empty: '', skip: null, undef: undefined, ok: true })).toBe(
      '/api/tracks?q=radiohead&page=2&ok=true',
    );
  });

  it('formats errors into human-readable messages', () => {
    expect(errorMessage(new ApiError(404, 'Не найдено'))).toBe('Не найдено');
    expect(errorMessage('Сбой')).toBe('Сбой');
    expect(errorMessage(new TypeError('boom'))).toBe('boom');
    expect(errorMessage({ detail: 'bad payload' })).toBe('bad payload');
    expect(errorMessage({})).toBe('Неизвестная ошибка');
  });

  it('detects AbortError DOMExceptions', () => {
    expect(isAbort(new DOMException('Aborted', 'AbortError'))).toBe(true);
    expect(isAbort(new Error('AbortError'))).toBe(false);
    expect(isAbort(null)).toBe(false);
  });

  it('caches GET responses and invalidates by prefix', async () => {
    const mockFetch = vi.mocked(hubFetch);
    mockFetch.mockResolvedValue(new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'content-type': 'application/json' } }));

    const first = await cachedGet<{ ok: boolean }>('/api/demo/1');
    expect(first).toEqual({ ok: true });
    expect(peekCache('/api/demo/1')).toEqual({ ok: true });
    expect(mockFetch).toHaveBeenCalledTimes(1);

    const second = await cachedGet<{ ok: boolean }>('/api/demo/1');
    expect(second).toEqual({ ok: true });
    expect(mockFetch).toHaveBeenCalledTimes(1);

    invalidateCache('/api/demo/');
    expect(peekCache('/api/demo/1')).toBeUndefined();
  });
});
