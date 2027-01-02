import { createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AuthOptionsOut, ListenOut, MeOut, SecurityStatusOut, SessionsListOut } from '../../api/types';

const state = vi.hoisted(() => ({
  securityData: undefined as SecurityStatusOut | undefined,
  sessionsData: undefined as SessionsListOut | undefined,
  securityError: undefined as string | undefined,
  securityLoading: false,
  securityReload: vi.fn(),
  securitySetData: vi.fn(),
  sessionRefresh: vi.fn(async () => {}),
  telegramOpen: false,
  openTelegramSetup: vi.fn(),
  desktop: false,
  authOptions: {
    invites: true,
    email_signup: true,
    music_url: '',
    telegram_login: true,
    telegram_bot_username: 'hm_test_bot',
  } as AuthOptionsOut,
  telegramLoginStart: vi.fn(),
  telegramLoginPoll: vi.fn(),
  passwordForgot: vi.fn(),
  passwordReset: vi.fn(),
  login: vi.fn(),
  listenPrefetchApi: vi.fn(),
  prefetchHeardAhead: vi.fn(),
  windowOpen: vi.fn(),
  dispatchEvent: vi.fn(),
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
      const { bucket, idx } = nextSlot(() => `:t${++harness.idSeq}:`);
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

vi.mock('../../components/AppLogo', () => ({
  AppLogoTile: () => null,
}));

vi.mock('../../lib/reach', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/reach')>();
  return {
    ...actual,
    hubFetch: vi.fn(),
    hubReachable: () => true,
    noteAnswer: vi.fn(),
    suspect: vi.fn(),
  };
});

vi.mock('../../lib/desktop', () => ({
  isDesktop: () => state.desktop,
  useDesktop: () => state.desktop,
}));

vi.mock('../../lib/heard', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/heard')>();
  return {
    ...actual,
    prefetchHeardAhead: state.prefetchHeardAhead,
  };
});

vi.mock('../../lib/offline', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/offline')>();
  return {
    ...actual,
    keptPlays: () => false,
  };
});

vi.mock('../../lib/offlineWave', () => ({
  OFFLINE_WAVE: 'offline_wave',
  waveAudio: () => null,
}));

vi.mock('../../lib/query', () => ({
  useHubQuery: ({ queryKey }: { queryKey: readonly unknown[] }) => {
    if (queryKey[1] === 'security') {
      return {
        data: state.securityData,
        error: state.securityError,
        loading: state.securityLoading,
        reload: state.securityReload,
        setData: state.securitySetData,
      };
    }
    if (queryKey[1] === 'sessions') {
      return {
        data: state.sessionsData,
        error: undefined,
        loading: false,
        reload: vi.fn(),
        setData: vi.fn(),
      };
    }
    if (queryKey[1] === 'passkeys') {
      return {
        data: { rp_id: 'music.test', user_id_b64: 'AQ', credentials: [] },
        error: undefined,
        loading: false,
        reload: vi.fn(),
        setData: vi.fn(),
      };
    }
    return { data: undefined, error: undefined, loading: false, reload: vi.fn(), setData: vi.fn() };
  },
}));

const TEST_ME: MeOut = {
  id: 1,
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

vi.mock('../../lib/session', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/session')>();
  return {
    ...actual,
    useSession: () => ({
      me: TEST_ME,
      logout: vi.fn(),
      refresh: state.sessionRefresh,
    }),
  };
});

vi.mock('../../lib/telegram', () => ({
  useTelegramSetup: () => ({ open: state.telegramOpen, pending: [], options: {} }),
  openTelegramSetup: state.openTelegramSetup,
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
  registerPasskey: vi.fn(),
  syncAcceptedPasskeys: vi.fn(),
  startConditionalPasskeyLogin: vi.fn(async () => null),
  humanizePasskeyError: () => 'err',
}));

vi.mock('../../lib/router', () => ({
  useRoute: () => ({ path: '/', full: '/', query: new URLSearchParams() }),
  matchPath: () => null,
  navigate: vi.fn(),
  goBack: vi.fn(),
  Link: ({ children, to }: { children: ReactNode; to: string }) => createElement('a', { href: to }, children),
}));

import { UNAUTHORIZED_EVENT, request } from '../../api/http';
import { api } from '../../api/client';
import { prefetchNext } from '../../lib/listenPrefetch';
import { setState } from '../../lib/listenState';
import { hubFetch } from '../../lib/reach';
import { UserAccessEditor } from '../../components/UserAccessPanel';
import { LoginPage } from '../Login';
import { SecurityPage } from '../Security';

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

function installGlobals() {
  vi.stubGlobal('window', {
    location: { hash: '#/', origin: 'https://music.test', pathname: '/', search: '' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: state.dispatchEvent,
    open: state.windowOpen,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  });
  vi.stubGlobal('document', {
    visibilityState: 'visible',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    createElement: () => ({ canPlayType: () => 'probably' }),
  });
}

describe('Security & Auth UI', () => {
  beforeEach(() => {
    resetHarness();
    installGlobals();
    state.dispatchEvent.mockReset();
    state.windowOpen.mockReset();
    state.listenPrefetchApi.mockReset();
    state.prefetchHeardAhead.mockReset();
    state.desktop = false;
    state.securityError = undefined;
    state.securityLoading = false;
    state.securityData = {
      email: null,
      email_configured: true,
      telegram_configured: true,
      telegram_linked: false,
      telegram_name: null,
      telegram_bot_username: 'hm_test_bot',
      passkeys_count: 0,
      sessions_count: 1,
    };
    state.sessionsData = {
      idle_days: 90,
      current: {
        session_key: 'cur_key',
        is_current: true,
        is_online: true,
        platform: 'ios',
        device_name: 'iPhone',
        client_label: 'HomeMusic iOS',
        location_label: 'Россия',
        created_at: '2027-01-01T10:00:00Z',
        last_seen_at: '2027-01-02T10:00:00Z',
      },
      others: [],
    };
  });

  afterEach(() => {
    resetHarness();
    vi.restoreAllMocks();
  });

  it('exempts password, email, telegram, and login endpoints from UNAUTHORIZED_EVENT on 401', async () => {
    const mockFetch = vi.mocked(hubFetch);
    mockFetch.mockImplementation(async () => new Response(JSON.stringify({ detail: 'Неверный пароль' }), {
      status: 401,
      headers: { 'content-type': 'application/json' },
    }));

    const exemptPaths = [
      '/api/auth/login',
      '/api/auth/register',
      '/api/auth/password/change',
      '/api/auth/password/forgot',
      '/api/auth/password/reset',
      '/api/auth/email/bind/code',
      '/api/auth/email/unbind',
      '/api/auth/telegram/start',
      '/api/auth/telegram/poll',
      '/api/auth/qr/start',
      '/api/auth/qr/poll',
    ];
    for (const p of exemptPaths) {
      await expect(request('POST', p, { json: {} })).rejects.toMatchObject({ status: 401 });
    }
    expect(state.dispatchEvent).not.toHaveBeenCalled();

    await expect(request('GET', '/api/auth/me')).rejects.toMatchObject({ status: 401 });
    expect(state.dispatchEvent).toHaveBeenCalledTimes(1);
    const ev = state.dispatchEvent.mock.calls[0]?.[0] as Event;
    expect(ev.type).toBe(UNAUTHORIZED_EVENT);
  });

  it('renders SecurityPage with recovery warning, Telegram, Email, Password form, Passkeys, and Sessions', () => {
    const html = renderToStaticMarkup(createElement(SecurityPage));
    expect(html).toContain('Безопасность');
    expect(html).toContain('Привяжите Telegram или почту, чтобы вы всегда могли восстановить доступ');
    expect(html).toContain('Привязать Telegram');
    expect(html).toContain('Привязать почту');
    expect(html).toContain('autoComplete="current-password"');
    expect(html).toContain('autoComplete="new-password"');
    expect(html).toContain('Выйти на остальных устройствах');
    expect(html).toContain('Устройства');
    expect(html).toContain('Подключить устройство');
    expect(html).toContain('ЭТО УСТРОЙСТВО');
    expect(html).toContain('HomeMusic iOS');
    expect(html).not.toContain('АКТИВНЫЕ СЕАНСЫ');
    expect(html).not.toContain('Завершить все другие сеансы');
    expect(html).toContain('АВТОМАТИЧЕСКИ ЗАВЕРШАТЬ СТАРЫЕ СЕАНСЫ');
    expect(html).toContain('Если неактивен');
    expect(html).not.toContain('Не помню текущий пароль');

    state.securityData = {
      email: 'alice@example.com',
      email_configured: false,
      telegram_configured: true,
      telegram_linked: true,
      telegram_name: 'Алиса',
      telegram_bot_username: 'hm_test_bot',
      passkeys_count: 1,
      sessions_count: 3,
    };
    state.sessionsData = {
      ...state.sessionsData!,
      others: [
        {
          session_key: 'win_key',
          is_current: false,
          is_online: false,
          platform: 'windows',
          device_name: 'Компьютер Windows',
          client_label: 'HomeMusic Windows',
          location_label: 'Локальная сеть',
          created_at: '2027-01-01T09:00:00Z',
          last_seen_at: '2027-01-02T08:00:00Z',
        },
      ],
    };
    const linkedHtml = renderToStaticMarkup(createElement(SecurityPage));
    expect(linkedHtml).not.toContain('Привяжите Telegram или почту');
    expect(linkedHtml).toContain('Привязан');
    expect(linkedHtml).toContain('Алиса');
    expect(linkedHtml).not.toContain('Настроить отправку треков');
    expect(linkedHtml).toContain('alice@example.com');
    expect(linkedHtml).toContain('Отвязать почту');
    expect(linkedHtml).toContain('Не помню текущий пароль');
    expect(linkedHtml).toContain('АКТИВНЫЕ СЕАНСЫ');
    expect(linkedHtml).toContain('Компьютер Windows');
    expect(linkedHtml).toContain('Завершить все другие сеансы');
    expect(linkedHtml).toContain('Отправка писем на этом сервере пока не настроена администратором');
  });

  it('supports 1-tap Telegram login and Forgot Password recovery on LoginPage', async () => {
    const user: MeOut = { ...TEST_ME, id: 7, username: 'bob', email: 'bob@example.com' };
    const onLogin = vi.fn();

    vi.spyOn(api, 'authOptions').mockResolvedValue(state.authOptions);
    vi.spyOn(api, 'telegramLoginStart').mockResolvedValue({
      poll_token: 'tok-123',
      start_url: 'https://t.me/hm_test_bot?start=login_tok-123',
      bot_username: 'hm_test_bot',
      expires_in: 300,
    });
    vi.spyOn(api, 'telegramLoginPoll').mockResolvedValue({ status: 'approved', user });
    vi.spyOn(api, 'passwordForgot').mockResolvedValue({
      sent_to: 'telegram',
      masked_target: '@hm_test_bot',
      available_channels: ['telegram', 'email'],
      resend_in: 60,
    });
    vi.spyOn(api, 'passwordReset').mockResolvedValue(user);

    harness.active = true;
    const renderLogin = () => {
      harness.cursors.clear();
      return collectElements(createElement(LoginPage, { onLogin }));
    };

    renderLogin();
    flushHarnessEffects();
    await Promise.resolve();
    await Promise.resolve();

    const elsAfterOpts = renderLogin();
    const tgBtn = elsAfterOpts.find(
      (e) => e.type === 'button' && JSON.stringify(e.props.children).includes('Войти через Telegram'),
    );
    expect(tgBtn).toBeDefined();

    await (tgBtn!.props.onClick as () => Promise<void>)();
    expect(api.telegramLoginStart).toHaveBeenCalledTimes(1);
    expect(state.windowOpen).toHaveBeenCalledWith(
      'https://t.me/hm_test_bot?start=login_tok-123',
      '_blank',
      'noopener,noreferrer',
    );

    const elsWaiting = renderLogin();
    expect(JSON.stringify(elsWaiting)).toContain('Подтвердите вход в чате с');
    flushHarnessEffects();

    // Switch to Forgot Password mode and submit identifier + reset code
    const forgotBtn = elsAfterOpts.find(
      (e) => e.type === 'button' && JSON.stringify(e.props.children).includes('Забыли пароль?'),
    );
    expect(forgotBtn).toBeDefined();
    (forgotBtn!.props.onClick as () => void)();

    const resetEls1 = renderLogin();
    const idInput = resetEls1.find((e) => e.type === 'input' && e.props.id === 'reset-identifier');
    expect(idInput).toBeDefined();
    (idInput!.props.onChange as (ev: { target: { value: string } }) => void)({ target: { value: 'bob' } });

    const resetForm1 = renderLogin().find((e) => e.type === 'form');
    await (resetForm1!.props.onSubmit as (ev: { preventDefault: () => void }) => Promise<void>)({
      preventDefault: () => {},
    });
    expect(api.passwordForgot).toHaveBeenCalledWith({ identifier: 'bob', channel: 'auto' });

    const resetEls2 = renderLogin();
    const otpInput = resetEls2.find((e) => e.type === 'input' && e.props.id === 'reset-otp');
    const passInput = resetEls2.find((e) => e.type === 'input' && e.props.id === 'reset-new-password');
    expect(otpInput).toBeDefined();
    expect(passInput).toBeDefined();
    (otpInput!.props.onChange as (ev: { target: { value: string } }) => void)({ target: { value: '123456' } });
    (passInput!.props.onChange as (ev: { target: { value: string } }) => void)({ target: { value: 'secret123' } });

    const resetForm2 = renderLogin().find((e) => e.type === 'form');
    await (resetForm2!.props.onSubmit as (ev: { preventDefault: () => void }) => Promise<void>)({
      preventDefault: () => {},
    });
    expect(api.passwordReset).toHaveBeenCalledWith({
      identifier: 'bob',
      channel: 'telegram',
      code: '123456',
      new_password: 'secret123',
    });
    expect(onLogin).toHaveBeenCalledWith(user);
  });

  it('defers network lookahead prefetch on mobile while a network track is resolving or loading', () => {
    const listenOut: ListenOut = {
      kind: 'full',
      ref: 'ym:2',
      stream_url: '/api/listen/stream?ref=ym%3A2',
      title: 'Next',
      artist: 'Artist',
      duration_s: 180,
      provider: 'yandex',
      bitrate_kbps: 320,
      source: null,
      codec: 'mp3',
      sounds_like_kbps: null,
      file_uid: null,
      audio_ref: null,
      page_url: null,
      nd_song_id: null,
      track_id: null,
      loudness_lufs: null,
      sample_peak: null,
      music_start_ms: null,
      music_end_ms: null,
      bpm: null,
      musical_key: null,
    };
    const listenSpy = vi.spyOn(api, 'listen').mockResolvedValue(listenOut);

    const t1 = { ref: 'ym:1', title: 'One', artist: 'A' };
    const t2 = { ref: 'ym:2', title: 'Two', artist: 'A' };
    state.desktop = false;

    setState({ track: t1, queue: [t1, t2], index: 0, phase: 'resolving', local: false, context: 'album' });
    prefetchNext();
    expect(listenSpy).not.toHaveBeenCalled();
    expect(state.prefetchHeardAhead).not.toHaveBeenCalled();

    setState({ phase: 'loading' });
    prefetchNext();
    expect(listenSpy).not.toHaveBeenCalled();
    expect(state.prefetchHeardAhead).not.toHaveBeenCalled();

    setState({ phase: 'playing' });
    prefetchNext();
    expect(state.prefetchHeardAhead).toHaveBeenCalledTimes(1);
    expect(listenSpy).toHaveBeenCalledWith('ym:2', expect.any(AbortSignal), 'whole');
  });

  it('renders admin password reset button in UserAccessEditor and displays generated temporary password', async () => {
    vi.spyOn(api, 'adminResetUserPassword').mockResolvedValue({ temporary_password: 'Tmp-Pass-9876' });
    harness.active = true;
    const renderEditor = () => {
      harness.cursors.clear();
      return collectElements(
        createElement(UserAccessEditor, {
          u: {
            id: 2,
            username: 'friend',
            name: 'Friend',
            is_admin: false,
            role: 'user',
            permissions: [],
            avatar_url: null,
            in_hub: true,
            created_at: null,
            last_seen_at: null,
            player_seen_at: null,
            email: null,
            invite_note: null,
            ai_cost_usd: 0,
            ai_cost_30d_usd: 0,
            ai_requests: 0,
            ai_last_at: null,
            downloads_done: 0,
            downloads_failed: 0,
            downloads_active: 0,
            tracks_added: 0,
            uploads: 0,
            starred_songs: 0,
            playlists: 0,
            ai_months: [],
            ai_recent: [],
            recent_downloads: [],
            quotas: null,
            available_permissions: [],
          },
        }),
      );
    };
    const els1 = renderEditor();
    const resetBtn = els1.find(
      (e) => e.type === 'button' && JSON.stringify(e.props.children).includes('Сбросить пароль'),
    );
    expect(resetBtn).toBeDefined();
    await (resetBtn!.props.onClick as () => Promise<void>)();
    await vi.waitFor(() => {
      expect(api.adminResetUserPassword).toHaveBeenCalledWith(2);
      const html = JSON.stringify(renderEditor());
      expect(html).toContain('Tmp-Pass-9876');
      expect(html).toContain('Скопировать');
    });
  });

  it('retains edited quota overrides when collapsed before saving in UserAccessEditor', async () => {
    const setAccessSpy = vi.spyOn(api, 'adminSetUserAccess').mockImplementation(async (_id, payload) => ({
      id: 2,
      username: 'friend',
      name: 'Friend',
      is_admin: false,
      role: payload.role,
      permissions: payload.permissions ?? [],
      avatar_url: null,
      in_hub: true,
      created_at: null,
      last_seen_at: null,
      player_seen_at: null,
      email: null,
      invite_note: null,
      ai_cost_usd: 0,
      ai_cost_30d_usd: 0,
      ai_requests: 0,
      ai_last_at: null,
      downloads_done: 0,
      downloads_failed: 0,
      downloads_active: 0,
      tracks_added: 0,
      uploads: 0,
      starred_songs: 0,
      playlists: 0,
      ai_months: [],
      ai_recent: [],
      recent_downloads: [],
      quotas: {
        tracks_used: 10,
        tracks_limit: payload.quotas?.quota_tracks ?? 0,
        download_gb_used: 0,
        download_gb_limit: payload.quotas?.quota_download_gb ?? 0,
        upload_gb_used: 0,
        upload_gb_limit: payload.quotas?.quota_upload_gb ?? 0,
        upload_files_used: 0,
        upload_files_limit: payload.quotas?.quota_upload_files ?? 0,
        tg_share_tracks_limit: payload.quotas?.quota_tg_share_tracks ?? 10,
        overrides: {
          quota_tracks: payload.quotas?.quota_tracks ?? null,
          quota_download_gb: payload.quotas?.quota_download_gb ?? null,
          quota_upload_gb: payload.quotas?.quota_upload_gb ?? null,
          quota_upload_files: payload.quotas?.quota_upload_files ?? null,
          quota_tg_share_tracks: payload.quotas?.quota_tg_share_tracks ?? null,
        },
      },
      available_permissions: [],
    }));

    harness.active = true;
    const renderEditor = () => {
      harness.cursors.clear();
      return collectElements(
        createElement(UserAccessEditor, {
          u: {
            id: 2,
            username: 'friend',
            name: 'Friend',
            is_admin: false,
            role: 'user',
            permissions: [],
            avatar_url: null,
            in_hub: true,
            created_at: null,
            last_seen_at: null,
            player_seen_at: null,
            email: null,
            invite_note: null,
            ai_cost_usd: 0,
            ai_cost_30d_usd: 0,
            ai_requests: 0,
            ai_last_at: null,
            downloads_done: 0,
            downloads_failed: 0,
            downloads_active: 0,
            tracks_added: 0,
            uploads: 0,
            starred_songs: 0,
            playlists: 0,
            ai_months: [],
            ai_recent: [],
            recent_downloads: [],
            quotas: {
              tracks_used: 10,
              tracks_limit: 0,
              download_gb_used: 0,
              download_gb_limit: 0,
              upload_gb_used: 0,
              upload_gb_limit: 0,
              upload_files_used: 0,
              upload_files_limit: 0,
              tg_share_tracks_limit: 10,
              overrides: {
                quota_tracks: null,
                quota_download_gb: null,
                quota_upload_gb: null,
                quota_upload_files: null,
                quota_tg_share_tracks: null,
              },
            },
            available_permissions: [],
          },
        }),
      );
    };

    // Expand quotas, click "Гость" preset, collapse quotas, and click "Сохранить изменения"
    const toggleBtn = renderEditor().find(
      (e) => e.type === 'button' && JSON.stringify(e.props.children).includes('Изменить лимиты'),
    );
    expect(toggleBtn).toBeDefined();
    (toggleBtn!.props.onClick as () => void)();

    const guestPresetBtn = renderEditor().find(
      (e) => e.type === 'button' && JSON.stringify(e.props.children).includes('Гость'),
    );
    expect(guestPresetBtn).toBeDefined();
    (guestPresetBtn!.props.onClick as () => void)();

    const hideBtn = renderEditor().find(
      (e) => e.type === 'button' && JSON.stringify(e.props.children).includes('Скрыть лимиты'),
    );
    expect(hideBtn).toBeDefined();
    (hideBtn!.props.onClick as () => void)();

    const saveBtn = renderEditor().find(
      (e) => e.type === 'button' && JSON.stringify(e.props.children).includes('Сохранить изменения'),
    );
    expect(saveBtn).toBeDefined();
    await (saveBtn!.props.onClick as () => Promise<void>)();

    expect(setAccessSpy).toHaveBeenCalledWith(2, {
      role: 'user',
      permissions: null,
      quotas: {
        quota_tracks: 500,
        quota_download_gb: 5,
        quota_upload_gb: 1,
        quota_upload_files: 100,
        quota_tg_share_tracks: 10,
      },
    });
  });
});
