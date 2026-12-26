import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { clearAccountMessages, dismissToast, holdToast, toast } from '../lib/ui';

let fakeReachable = true;

vi.mock('../api/client', () => ({}));
vi.mock('../lib/reach', () => ({
  hubFetch: async () => ({}),
  hubReachable: () => fakeReachable,
  onHubReach: () => () => {},
}));

beforeEach(() => {
  fakeReachable = true;
  vi.useFakeTimers();
  vi.stubGlobal('window', { setTimeout, clearTimeout, location: { hash: '' } });
});
afterEach(async () => {
  const net = await import('../lib/netNotice');
  net.resetNetBannerForTests();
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

it('suppresses reconnect spam on brief (< 3s) network blips and flashes reconnected only after real offline', async () => {
  const { getNetBannerState, handleReachChange, OFFLINE_DEBOUNCE_MS, RECONNECTED_SHOW_MS, resetNetBannerForTests } = await import('../lib/netNotice');
  resetNetBannerForTests();
  expect(getNetBannerState()).toBe('online');

  // Brief 1.5s LTE/Wi-Fi blip -> never enters offline or reconnected state
  fakeReachable = false;
  handleReachChange(false);
  vi.advanceTimersByTime(1500);
  expect(getNetBannerState()).toBe('online');
  fakeReachable = true;
  handleReachChange(true);
  vi.advanceTimersByTime(OFFLINE_DEBOUNCE_MS);
  expect(getNetBannerState()).toBe('online');

  // Sustained >= 3s offline -> enters offline, then 1.4s reconnected, then online
  fakeReachable = false;
  handleReachChange(false);
  vi.advanceTimersByTime(OFFLINE_DEBOUNCE_MS + 10);
  expect(getNetBannerState()).toBe('offline');
  fakeReachable = true;
  handleReachChange(true);
  expect(getNetBannerState()).toBe('reconnected');
  vi.advanceTimersByTime(RECONNECTED_SHOW_MS + 10);
  expect(getNetBannerState()).toBe('online');
});
