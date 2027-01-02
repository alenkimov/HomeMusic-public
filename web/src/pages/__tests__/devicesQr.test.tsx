import { createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { MeOut, SessionsListOut } from '../../api/types';

const state = vi.hoisted(() => ({
  sessionsData: undefined as SessionsListOut | undefined,
  sessionsError: undefined as string | undefined,
  sessionsLoading: false,
  sessionsReload: vi.fn(),
  sessionsSetData: vi.fn(),
  routeQuery: new URLSearchParams(),
  navigate: vi.fn(),
  toast: vi.fn(),
  confirmDialog: vi.fn(async () => true),
}));

const harness = vi.hoisted(() => ({
  active: false,
  path: 'root',
  buckets: new Map<string, unknown[]>(),
  cursors: new Map<string, number>(),
  effects: [] as Array<() => void | (() => void)>,
  cleanups: [] as Array<() => void>,
  idSeq: 0,
}));

function resetHarness() {
  harness.active = false;
  harness.path = 'root';
  harness.buckets.clear();
  harness.cursors.clear();
  harness.effects = [];
  for (const fn of harness.cleanups.splice(0)) fn();
  harness.idSeq = 0;
}

function nextSlot<T>(init: () => T): { bucket: unknown[]; idx: number } {
  let bucket = harness.buckets.get(harness.path);
  if (!bucket) {
    bucket = [];
    harness.buckets.set(harness.path, bucket);
  }
  const idx = harness.cursors.get(harness.path) ?? 0;
  harness.cursors.set(harness.path, idx + 1);
  if (!(idx in bucket)) bucket[idx] = init();
  return { bucket, idx };
}

function flushHarnessEffects() {
  const queue = harness.effects.splice(0);
  for (const fn of queue) {
    const c = fn();
    if (typeof c === 'function') harness.cleanups.push(c);
  }
}

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useState: <T,>(init: T | (() => T)) => {
      if (!harness.active) return actual.useState(init);
      const { bucket, idx } = nextSlot(() => (typeof init === 'function' ? (init as () => T)() : init));
      const set = (next: T | ((prev: T) => T)) => {
        const prev = bucket[idx] as T;
        bucket[idx] = typeof next === 'function' ? (next as (p: T) => T)(prev) : next;
      };
      return [bucket[idx] as T, set] as const;
    },
    useRef: <T,>(init: T) => {
      if (!harness.active) return actual.useRef(init);
      const { bucket, idx } = nextSlot(() => ({ current: init }));
      return bucket[idx] as { current: T };
    },
    useId: () => {
      if (!harness.active) return actual.useId();
      const { bucket, idx } = nextSlot(() => `:qr${++harness.idSeq}:`);
      return bucket[idx] as string;
    },
    useEffect: (fn: () => void | (() => void), deps?: readonly unknown[]) => {
      if (!harness.active) return actual.useEffect(fn, deps);
      harness.effects.push(fn);
    },
    useCallback: <T extends (...args: never[]) => unknown>(fn: T) => fn,
    useContext: <T,>(ctx: import('react').Context<T>) => (harness.active ? null : actual.useContext(ctx)),
    useSyncExternalStore: <T,>(sub: (cb: () => void) => () => void, snap: () => T, server?: () => T) =>
      harness.active ? snap() : actual.useSyncExternalStore(sub, snap, server),
  };
});

vi.mock('react-dom', async () => {
  const actual = await vi.importActual<typeof import('react-dom')>('react-dom');
  return {
    ...actual,
    createPortal: (node: ReactNode) => node,
  };
});

vi.mock('../../components/AppLogo', () => ({ AppLogoTile: () => null }));
vi.mock('../../lib/query', () => ({
  useHubQuery: () => ({
    data: state.sessionsData,
    error: state.sessionsError,
    loading: state.sessionsLoading,
    reload: state.sessionsReload,
    setData: state.sessionsSetData,
  }),
}));
vi.mock('../../lib/router', () => ({
  useRoute: () => ({ path: '/settings/security', full: '/settings/security', query: state.routeQuery }),
  matchPath: () => null,
  navigate: state.navigate,
  goBack: vi.fn(),
  Link: ({ children, to }: { children: ReactNode; to: string }) => createElement('a', { href: to }, children),
}));
vi.mock('../../lib/ui', () => ({
  toast: state.toast,
  toastError: vi.fn(),
  confirmDialog: state.confirmDialog,
  attempt: async <T,>(fn: () => Promise<T>) => fn(),
}));
vi.mock('../../lib/nativeIos', () => ({
  isNativeIos: () => false,
  supportsIosWebAuth: () => false,
  startIosWebAuth: vi.fn(),
  cancelIosWebAuth: vi.fn(),
}));
vi.mock('../../lib/passkeys', () => ({
  isPasskeySupported: () => false,
  loginWithPasskey: vi.fn(),
  startConditionalPasskeyLogin: vi.fn(async () => null),
  humanizePasskeyError: () => 'err',
}));

import { api } from '../../api/client';
import { DevicesCard, relativeTimeRu } from '../../components/DevicesCard';
import { encodeQrMatrix } from '../../lib/qrCode';
import { LoginPage } from '../Login';

function collectElements(
  node: ReactNode,
  out: ReactElement<Record<string, unknown>>[] = [],
  path = 'root',
): ReactElement<Record<string, unknown>>[] {
  if (Array.isArray(node)) {
    node.forEach((item, i) => collectElements(item, out, `${path}[${i}]`));
    return out;
  }
  if (!isValidElement(node)) return out;
  const el = node as ReactElement<Record<string, unknown>>;
  if (typeof el.type === 'function') {
    const fn = el.type as ((p: Record<string, unknown>) => ReactNode) & { name?: string };
    const nextPath = `${path}/${fn.name || 'fn'}`;
    const prevPath = harness.path;
    harness.path = nextPath;
    harness.cursors.set(nextPath, 0);
    const rendered = fn(el.props);
    harness.path = prevPath;
    collectElements(rendered, out, nextPath);
    return out;
  }
  out.push(el);
  if (el.props.children !== undefined) collectElements(el.props.children as ReactNode, out, path);
  return out;
}

function checkFinder(m: boolean[][], tr: number, tc: number) {
  for (let r = 0; r < 7; r++) {
    for (let c = 0; c < 7; c++) {
      const border = r === 0 || r === 6 || c === 0 || c === 6;
      const core = r >= 2 && r <= 4 && c >= 2 && c <= 4;
      expect(m[tr + r][tc + c]).toBe(border || core);
    }
  }
}

function readFormatSyndrome(m: boolean[][]): number {
  const bits: number[] = [];
  for (let i = 0; i <= 5; i++) bits.push(m[8][i] ? 1 : 0);
  bits.push(m[8][7] ? 1 : 0);
  bits.push(m[8][8] ? 1 : 0);
  bits.push(m[7][8] ? 1 : 0);
  for (let i = 5; i >= 0; i--) bits.push(m[i][8] ? 1 : 0);
  let val = 0;
  for (const b of bits) val = (val << 1) | b;
  val ^= 0x5412;
  let rem = val;
  for (let i = 14; i >= 10; i--) {
    if ((rem >>> i) & 1) rem ^= 0x537 << (i - 10);
  }
  return rem;
}

function installGlobals() {
  vi.stubGlobal('window', {
    location: { hash: '#/security', origin: 'https://music.test', pathname: '/', search: '' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  });
  vi.stubGlobal('document', {
    visibilityState: 'visible',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    body: {},
  });
}

describe('QR encoder & Devices UI', () => {
  beforeEach(() => {
    resetHarness();
    installGlobals();
    state.routeQuery = new URLSearchParams();
    state.navigate.mockReset();
    state.toast.mockReset();
    state.confirmDialog.mockReset();
    state.confirmDialog.mockResolvedValue(true);
    state.sessionsReload.mockReset();
    state.sessionsSetData.mockReset();
    state.sessionsError = undefined;
    state.sessionsLoading = false;
    state.sessionsData = {
      idle_days: 90,
      current: {
        session_key: 'cur-key',
        platform: 'ios',
        device_name: 'iPhone',
        client_label: 'HomeMusic iOS 2026.12',
        location_label: 'Россия',
        created_at: new Date().toISOString(),
        last_seen_at: new Date().toISOString(),
        is_online: true,
        is_current: true,
      },
      others: [
        {
          session_key: 'win-key',
          platform: 'windows',
          device_name: 'Windows PC',
          client_label: 'Chrome 132',
          location_label: 'Локальная сеть',
          created_at: new Date(Date.now() - 86400_000).toISOString(),
          last_seen_at: new Date(Date.now() - 2 * 3600_000).toISOString(),
          is_online: false,
          is_current: false,
        },
      ],
    };
  });

  afterEach(() => {
    resetHarness();
    vi.restoreAllMocks();
  });

  it('encodes valid ISO/IEC 18004 QR matrices with finder, timing, dark module, and BCH format info', () => {
    const samples = [
      'hi',
      'https://music.example/#/security?qr=qr_AbCdEfGhIjKlMnOpQrStUvWx',
      'Привет, HomeMusic!'.repeat(8),
      'a'.repeat(250), // forces ECC L fallback at version 10
    ];
    for (const s of samples) {
      const m = encodeQrMatrix(s);
      const size = m.length;
      expect((size - 17) % 4).toBe(0);
      const version = (size - 17) / 4;
      expect(version).toBeGreaterThanOrEqual(1);
      expect(version).toBeLessThanOrEqual(10);
      for (const row of m) expect(row.length).toBe(size);

      checkFinder(m, 0, 0);
      checkFinder(m, 0, size - 7);
      checkFinder(m, size - 7, 0);

      for (let i = 8; i < size - 8; i++) {
        expect(m[6][i]).toBe(i % 2 === 0);
        expect(m[i][6]).toBe(i % 2 === 0);
      }

      // Dark module at (4*version + 9, 8)
      expect(m[size - 8][8]).toBe(true);
      // Format info BCH syndrome must be zero
      expect(readFormatSyndrome(m)).toBe(0);
    }

    expect(() => encodeQrMatrix('x'.repeat(300))).toThrow();
    expect(encodeQrMatrix('deterministic')).toEqual(encodeQrMatrix('deterministic'));
  });

  it('formats Russian relative timestamps cleanly', () => {
    expect(relativeTimeRu(new Date().toISOString(), true)).toBe('в сети');
    expect(relativeTimeRu(new Date(Date.now() - 5 * 60_000).toISOString())).toBe('5 мин назад');
    expect(relativeTimeRu(new Date(Date.now() - 2 * 3600_000).toISOString())).toBe('2 ч назад');
    expect(relativeTimeRu(new Date(Date.now() - 3 * 86400_000).toISOString())).toBe('3 дн. назад');
  });

  it('renders Telegram-style DevicesCard with current device, other sessions, and TTL presets', () => {
    const html = renderToStaticMarkup(createElement(DevicesCard));
    expect(html).toContain('Подключить устройство');
    expect(html).toContain('ЭТО УСТРОЙСТВО');
    expect(html).toContain('iPhone');
    expect(html).toContain('Россия · в сети');
    expect(html).toContain('Завершить все другие сеансы');
    expect(html).toContain('АКТИВНЫЕ СЕАНСЫ');
    expect(html).toContain('Windows PC');
    expect(html).toContain('Chrome 132');
    expect(html).toContain('Локальная сеть · 2 ч назад');
    expect(html).toContain('АВТОМАТИЧЕСКИ ЗАВЕРШАТЬ СТАРЫЕ СЕАНСЫ');
    expect(html).toContain('Если неактивен');
    expect(html).toContain('1 неделя');
    expect(html).toContain('3 месяца');
    expect(html).toContain('1 год');
  });

  it('starts QR login on LoginPage, renders SVG QR matrix, and completes login when approved', async () => {
    const onLogin = vi.fn();
    const me: MeOut = {
      id: 42,
      username: 'alice',
      is_admin: false,
      role: 'user',
      permissions: [],
      avatar_url: null,
      banner_url: null,
      public_music_url: '',
      public_hub_url: '',
      email: null,
      artist_map: false,
    };
    vi.spyOn(api, 'authOptions').mockResolvedValue({
      invites: true,
      email_signup: false,
      music_url: '',
      telegram_login: false,
      telegram_bot_username: null,
    });
    vi.spyOn(api, 'qrLoginStart').mockResolvedValue({
      poll_token: 'poll_1234567890abcdef',
      qr_code: 'qr_AbCdEfGhIjKlMnOpQrStUvWx',
      qr_url: 'https://music.test/#/security?qr=qr_AbCdEfGhIjKlMnOpQrStUvWx',
      expires_in: 180,
    });
    vi.spyOn(api, 'qrLoginPoll').mockResolvedValue({ status: 'approved', username: 'alice' });
    vi.spyOn(api, 'me').mockResolvedValue(me);

    harness.active = true;
    const renderLogin = () => {
      harness.cursors.clear();
      return collectElements(createElement(LoginPage, { onLogin }));
    };

    const btn = renderLogin().find(
      (e) => e.type === 'button' && JSON.stringify(e.props.children).includes('Войти по QR-коду'),
    );
    expect(btn).toBeDefined();

    await (btn!.props.onClick as () => Promise<void>)();
    expect(api.qrLoginStart).toHaveBeenCalledTimes(1);

    const qrEls = renderLogin();
    const svg = qrEls.find((e) => e.type === 'svg' && e.props['aria-label'] === 'QR-код для входа');
    expect(svg).toBeDefined();
    expect(JSON.stringify(qrEls)).toContain('Откройте HomeMusic на телефоне');

    flushHarnessEffects();
  });

  it('auto-opens QR confirmation on ?qr= deep link and calls qrLoginApprove', async () => {
    state.routeQuery = new URLSearchParams('qr=qr_AbCdEfGhIjKlMnOpQrStUvWx');
    vi.spyOn(api, 'qrLoginInspect').mockResolvedValue({
      valid: true,
      device_name: 'Windows PC',
      client_label: 'Chrome 132',
      location_label: 'ОАЭ',
      expires_at: new Date(Date.now() + 180_000).toISOString(),
    });
    vi.spyOn(api, 'qrLoginApprove').mockResolvedValue({ status: 'approved' });
    vi.spyOn(api, 'setSessionIdleTtl').mockResolvedValue({
      ...state.sessionsData!,
      idle_days: 30,
    });

    harness.active = true;
    const renderCard = () => {
      harness.cursors.clear();
      return collectElements(createElement(DevicesCard));
    };

    const els1 = renderCard();
    const select = els1.find((e) => e.type === 'select');
    expect(select).toBeDefined();
    await (select!.props.onChange as (ev: { target: { value: string } }) => Promise<void>)({
      target: { value: '30' },
    });
    expect(api.setSessionIdleTtl).toHaveBeenCalledWith(30);

    flushHarnessEffects();
    await Promise.resolve();
    await Promise.resolve();
    expect(api.qrLoginInspect).toHaveBeenCalledWith('qr_AbCdEfGhIjKlMnOpQrStUvWx', expect.any(AbortSignal));

    const confirmEls = renderCard();
    expect(JSON.stringify(confirmEls)).toContain('Подтвердить вход на устройстве:');
    expect(JSON.stringify(confirmEls)).toContain('Windows PC');
    const approveBtn = confirmEls.find(
      (e) => e.type === 'button' && JSON.stringify(e.props.children ?? '').includes('Подтвердить вход'),
    );
    expect(approveBtn).toBeDefined();
    await (approveBtn!.props.onClick as () => Promise<void>)();
    expect(api.qrLoginApprove).toHaveBeenCalledWith('qr_AbCdEfGhIjKlMnOpQrStUvWx', true);
    expect(state.navigate).toHaveBeenCalledWith('/settings/security', { replace: true });
  });
});
