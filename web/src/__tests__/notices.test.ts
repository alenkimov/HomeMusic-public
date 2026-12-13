import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { clearAccountMessages, dismissToast, holdToast, toast } from '../lib/ui';

vi.mock('../api/client', () => ({}));
vi.mock('../lib/reach', () => ({ hubFetch: async () => ({}) }));

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('window', { setTimeout, clearTimeout, location: { hash: '' } });
});
afterEach(() => {
  clearAccountMessages();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it('keeps the active action while reading it, including repeated events', () => {
  const action = { label: 'Вернуть', run: () => {} };
  const id = toast('Убрано', 'success', action);
  holdToast(id, true);
  expect(toast('Убрано', 'success', action)).toBe(id);
  vi.advanceTimersByTime(9000);
  expect(toast('Убрано', 'success', action)).toBe(id);
  holdToast(id, false);
  vi.advanceTimersByTime(4001);
  expect(toast('Убрано', 'success', action)).not.toBe(id);
});

it('protects an error from a status and stale close events', () => {
  const old = toast('Загрузка');
  const error = toast('Ошибка', 'error');
  dismissToast(old);
  toast('Готово', 'success');
  expect(toast('Ошибка', 'error')).toBe(error);
});

it('drops held messages and their timers on logout', () => {
  const old = toast('Загрузка');
  holdToast(old, true);
  clearAccountMessages();
  const fresh = toast('Загрузка');
  expect(fresh).not.toBe(old);
  holdToast(old, true);
  vi.advanceTimersByTime(3501);
  expect(toast('Загрузка')).not.toBe(fresh);
});
