import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { MeOut } from '../api/types';
import { Icon, type IconName } from '../components/Icon';
import { searchSettingsItems } from '../lib/settingsCatalog';

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useSyncExternalStore: <T,>(sub: (cb: () => void) => () => void, snap: () => T, server?: () => T) =>
      actual.useSyncExternalStore(sub, snap, server ?? snap),
  };
});

const state = vi.hoisted(() => ({
  me: {
    id: 1,
    username: 'listener',
    email: null,
    avatar_url: null,
    banner_url: null,
    is_admin: false,
    role: 'user' as const,
    permissions: [] as string[],
    artist_map: false,
    public_music_url: '',
    public_hub_url: '',
  } satisfies MeOut as MeOut,
  namesakesData: [
    {
      artist_ref: 'dz:1',
      artist: 'Demo Artist',
      album_ref: 'dz:alb:1',
      title: 'Namesake Album',
      cover_url: null,
      record_type: 'album',
      year: 2025,
    },
  ],
  hiddenArtistsData: [
    { ref: 'dz:2', name: 'Hidden From Search', picture_url: null },
  ],
}));

vi.mock('../lib/session', async () => {
  const actual = await vi.importActual<typeof import('../lib/session')>('../lib/session');
  return {
    ...actual,
    useSession: () => ({
      me: state.me,
      logout: vi.fn(),
      refresh: vi.fn(),
    }),
  };
});

vi.mock('../lib/dislikes', () => ({
  refreshDislikes: vi.fn(() => Promise.resolve()),
  setDisliked: vi.fn(() => Promise.resolve()),
  useDislikes: () => [
    {
      id: 10,
      track_id: null,
      ref: null,
      nd_song_id: null,
      artist_ref: 'dz:99',
      artist: 'Personal Disliked Artist',
      title: null,
    },
  ],
}));

vi.mock('../lib/query', () => ({
  useHubQuery: (opts: { queryKey: readonly unknown[]; enabled?: boolean }) => {
    if (opts.enabled === false) {
      return { data: undefined, loading: false, error: null, reload: vi.fn() };
    }
    const key = opts.queryKey.join(':');
    if (key.includes('namesakes')) {
      return { data: state.namesakesData, loading: false, error: null, reload: vi.fn() };
    }
    if (key.includes('artists')) {
      return { data: state.hiddenArtistsData, loading: false, error: null, reload: vi.fn() };
    }
    return { data: undefined, loading: false, error: null, reload: vi.fn() };
  },
}));

vi.mock('../lib/appearance', async () => {
  const actual = await vi.importActual<typeof import('../lib/appearance')>('../lib/appearance');
  return {
    ...actual,
    useAppearance: () => ({
      accent: 'green',
      icon: 'note',
      custom_icons: [],
      custom_accents: [],
      translate_lyrics: true,
      translate_lang: 'ru',
      translate_mode: 'below',
      translate_skip: [],
    }),
  };
});

vi.mock('../components/Accent', () => ({
  accentHex: () => '#1ed760',
  CustomAccentDialog: () => null,
  useAccentActions: () => ({
    appearance: { accent: 'green', icon: 'note', custom_icons: [], custom_accents: [] },
    busy: false,
    saveCustomAccent: vi.fn(),
    removeCustomAccent: vi.fn(),
  }),
}));

vi.mock('../components/FloatingPanel', () => ({
  FloatingPanel: ({ children }: { children: unknown }) => <div data-floating-panel>{children as never}</div>,
  placeFloatingPanel: () => ({ left: 0, top: 0 }),
}));

vi.mock('../lib/reach', async () => {
  const actual = await vi.importActual<typeof import('../lib/reach')>('../lib/reach');
  return {
    ...actual,
    useHubReachable: () => true,
    hubReachable: () => true,
    useHubReachEpoch: () => 0,
  };
});

vi.mock('../lib/version', () => ({
  WEB_VERSION: '1.0.0',
  useVersion: () => ({ fresh: false, data: { version: '1.0.0', releases: [] } }),
}));

vi.mock('../lib/nativeWindows', () => ({
  isFramelessWindows: () => false,
  isNativeWindows: () => false,
  getNativeWindows: () => null,
  postWindowsCommand: vi.fn(),
  windowsNativeVersionCode: () => 0,
}));

vi.mock('../lib/windowsUpdate', () => ({
  applyWindowsUpdateNow: vi.fn(),
  openWindowsUpdate: vi.fn(),
  useWindowsUpdateState: () => ({ phase: 'idle', downloadedBytes: 0, totalBytes: 0, skippedCode: null }),
}));

vi.mock('../lib/update', () => ({
  applyUpdateNow: vi.fn(),
  useUpdateState: () => ({ available: null, applying: false }),
}));

vi.mock('../lib/netNotice', () => ({
  useOfflineBannerState: () => ({ showOffline: false }),
}));

vi.mock('../lib/activeDownloads', () => ({
  useActiveDownloads: () => 0,
}));

vi.mock('../lib/releases', () => ({
  useUnseenReleases: () => 0,
}));

function makeStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() { return map.size; },
    clear() { map.clear(); },
    getItem(k: string) { return map.get(k) ?? null; },
    key(i: number) { return [...map.keys()][i] ?? null; },
    removeItem(k: string) { map.delete(k); },
    setItem(k: string, v: string) { map.set(k, String(v)); },
  };
}

let mockSearchEl: { focus: () => void; select: () => void } | null = null;
let pushStateMock = vi.fn();

describe('HomeMusic Settings & Navigation IA', () => {
  beforeEach(() => {
    mockSearchEl = null;
    pushStateMock = vi.fn();
    vi.stubGlobal('__HM_BUILD__', 'dev');
    vi.stubGlobal('localStorage', makeStorage());
    vi.stubGlobal('sessionStorage', makeStorage());
    vi.stubGlobal('navigator', { userAgent: 'vitest', onLine: true });
    const docStub = {
      documentElement: { dataset: {} },
      visibilityState: 'visible',
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      querySelector: vi.fn(() => null),
      querySelectorAll: vi.fn(() => []),
      getElementById: vi.fn((id: string) => (id === 'settings-search-input' ? mockSearchEl : null)),
    };
    vi.stubGlobal('document', docStub);
    vi.stubGlobal('window', {
      location: { hash: '#/home', origin: 'http://localhost', pathname: '/' },
      history: { state: null, pushState: pushStateMock, replaceState: vi.fn() },
      matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
      setInterval: vi.fn(),
      clearInterval: vi.fn(),
      scrollTo: vi.fn(),
      setTimeout,
      clearTimeout,
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders all 11 new unique semantic Icon paths with distinct non-empty SVG geometry', () => {
    const newIcons: IconName[] = [
      'settings',
      'equalizer',
      'palette',
      'shield',
      'hardDrive',
      'server',
      'database',
      'globe',
      'activity',
      'wand',
      'crossfade',
    ];
    const paths = new Set<string>();
    for (const name of newIcons) {
      const html = renderToStaticMarkup(<Icon name={name} size={20} />);
      const m = /d="([^"]+)"/.exec(html);
      expect(m?.[1], `Icon ${name} should render a path`).toBeTruthy();
      paths.add(m![1]);
    }
    expect(paths.size).toBe(newIcons.length);
  });

  it('links LogoAppearanceMenu left-click to /home and footer link to /settings?tab=appearance', async () => {
    const { LogoAppearanceMenu } = await import('../components/LogoAppearanceMenu');
    const html = renderToStaticMarkup(<LogoAppearanceMenu nativeWin={false} />);
    expect(html).toContain('href="#/home"');
    expect(html).toContain('aria-label="На главную HomeMusic"');
    expect(html).toContain('href="#/settings?tab=appearance"');
    expect(html).toContain('Все настройки оформления');
  });

  it('renders clean role-gated TopBarAccountMenu items for listener, moderator, and admin', async () => {
    const { DesktopTopBar } = await import('../components/DesktopTopBar');

    state.me = { ...state.me, is_admin: false, role: 'user', permissions: [] };
    const userHtml = renderToStaticMarkup(<DesktopTopBar />);
    expect(userHtml).toContain('aria-label="Назад"');
    expect(userHtml).toContain('aria-label="Вперёд"');
    expect(userHtml).toContain('href="#/settings"');
    expect(userHtml).toContain('href="#/settings?tab=appearance"');
    expect(userHtml).toContain('href="#/settings?tab=services"');
    expect(userHtml).toContain('Выйти');
    expect(userHtml).not.toContain('Куратор медиатеки');
    expect(userHtml).not.toContain('Управление сервером');

    state.me = { ...state.me, is_admin: false, role: 'moderator', permissions: ['manage_tidy'] };
    const modHtml = renderToStaticMarkup(<DesktopTopBar />);
    expect(modHtml).toContain('Куратор медиатеки');
    expect(modHtml).toContain('href="#/admin?tab=curator"');
    expect(modHtml).not.toContain('Управление сервером');

    state.me = { ...state.me, is_admin: false, role: 'moderator', permissions: ['invite_users'] };
    const inviteModHtml = renderToStaticMarkup(<DesktopTopBar />);
    expect(inviteModHtml).toContain('Приглашения и участники');
    expect(inviteModHtml).toContain('href="#/admin?tab=users"');
    expect(inviteModHtml).not.toContain('Куратор медиатеки');
    expect(inviteModHtml).not.toContain('Управление сервером');

    state.me = { ...state.me, is_admin: true, role: 'admin', permissions: [] };
    const adminHtml = renderToStaticMarkup(<DesktopTopBar />);
    expect(adminHtml).toContain('Куратор медиатеки');
    expect(adminHtml).toContain('Управление сервером');
    expect(adminHtml).toContain('href="#/admin"');
  });

  it('matches Russian fuzzy synonyms in Settings search and gates curator/admin items by role', () => {
    const user = { is_admin: false, role: 'user' as const, permissions: [] };
    const inviteMod = { is_admin: false, role: 'moderator' as const, permissions: ['invite_users'] };
    const admin = { is_admin: true, role: 'admin' as const, permissions: [] };

    expect(searchSettingsItems('кэш', user).some((i) => i.to === '/settings?tab=storage')).toBe(true);
    expect(searchSettingsItems('кеш', user).some((i) => i.to === '/settings?tab=storage')).toBe(true);
    expect(searchSettingsItems('кроссфейд', user).some((i) => i.to === '/settings?tab=audio')).toBe(true);
    expect(searchSettingsItems('караоке', user).some((i) => i.to === '/settings?tab=lyrics')).toBe(true);
    expect(searchSettingsItems('пароль', user).some((i) => i.to === '/settings?tab=account')).toBe(true);
    expect(searchSettingsItems('токен', user).some((i) => i.to === '/settings?tab=account')).toBe(true);
    expect(searchSettingsItems('hm_pat', user).some((i) => i.to === '/settings?tab=account')).toBe(true);

    // Non-admin invite_users moderator sees приглашения without admin-only аналитика/веса.
    const modHits = searchSettingsItems('приглашения', inviteMod);
    expect(modHits.some((i) => i.to === '/admin?tab=users')).toBe(true);
    expect(modHits.some((i) => i.subtitle.includes('аналитик'))).toBe(false);

    // Regular listeners must never see admin or curator hits.
    expect(searchSettingsItems('прокси', user)).toHaveLength(0);
    expect(searchSettingsItems('бэкап', user)).toHaveLength(0);
    expect(searchSettingsItems('tidy', user)).toHaveLength(0);
    expect(searchSettingsItems('gpu', user)).toHaveLength(0);

    // Admins see server & curator hits.
    expect(searchSettingsItems('прокси', admin).some((i) => i.to === '/admin/outbound')).toBe(true);
    expect(searchSettingsItems('бэкап', admin).some((i) => i.to === '/admin/backup')).toBe(true);
    expect(searchSettingsItems('gpu', admin).some((i) => i.to === '/admin')).toBe(true);
    expect(searchSettingsItems('tidy', admin).some((i) => i.to === '/tidy')).toBe(true);
  });

  it('renders non-interactive SettingsItem as a static div without chevron', async () => {
    const { SettingsItem } = await import('../components/SettingsSections');
    const staticHtml = renderToStaticMarkup(<ul><SettingsItem icon="install" title="Приложение iPhone" value="v1.2.3" /></ul>);
    expect(staticHtml).toContain('<div ');
    expect(staticHtml).not.toContain('<button');
    expect(staticHtml).not.toContain('<a ');
    expect(staticHtml).not.toContain('M9 5l7 7-7 7');
  });

  it('handles Ctrl+Comma across Russian keyboard layout and preserves active /settings tab', async () => {
    const { handleSettingsShortcut } = await import('../components/DesktopTopBar');
    const preventDefault = vi.fn();
    pushStateMock.mockClear();

    // Russian layout produces key='б' with code='Comma'.
    const handledFromHome = handleSettingsShortcut(
      { defaultPrevented: false, ctrlKey: true, metaKey: false, shiftKey: false, altKey: false, key: 'б', code: 'Comma', preventDefault },
      '#/home',
    );
    expect(handledFromHome).toBe(true);
    expect(preventDefault).toHaveBeenCalledTimes(1);
    expect(pushStateMock).toHaveBeenCalledWith(expect.any(Object), '', '#/settings');

    // When already on /settings?tab=audio, focuses search input instead of resetting tab.
    pushStateMock.mockClear();
    preventDefault.mockClear();
    const focus = vi.fn();
    const select = vi.fn();
    mockSearchEl = { focus, select };
    const handledInSettings = handleSettingsShortcut(
      { defaultPrevented: false, ctrlKey: true, metaKey: false, shiftKey: false, altKey: false, key: 'б', code: 'Comma', preventDefault },
      '#/settings?tab=audio',
    );
    expect(handledInSettings).toBe(true);
    expect(preventDefault).toHaveBeenCalledTimes(1);
    expect(pushStateMock).not.toHaveBeenCalled();
    expect(focus).toHaveBeenCalledTimes(1);
    expect(select).toHaveBeenCalledTimes(1);
  });

  it('matches Ctrl+K / Cmd+K global search shortcut across English and Russian keyboard layouts', async () => {
    const { isSearchShortcut } = await import('../components/DesktopTopBar');
    expect(isSearchShortcut({ defaultPrevented: false, ctrlKey: true, metaKey: false, shiftKey: false, altKey: false, key: 'k', code: 'KeyK' })).toBe(true);
    expect(isSearchShortcut({ defaultPrevented: false, ctrlKey: false, metaKey: true, shiftKey: false, altKey: false, key: 'л', code: 'KeyK' })).toBe(true);
    expect(isSearchShortcut({ defaultPrevented: false, ctrlKey: true, metaKey: false, shiftKey: false, altKey: false, key: 'Л', code: 'KeyK' })).toBe(true);
    expect(isSearchShortcut({ defaultPrevented: false, ctrlKey: true, metaKey: false, shiftKey: true, altKey: false, key: 'K', code: 'KeyK' })).toBe(false);
    expect(isSearchShortcut({ defaultPrevented: true, ctrlKey: true, metaKey: false, shiftKey: false, altKey: false, key: 'k', code: 'KeyK' })).toBe(false);
  });

  it('hides server-wide hidden artists and namesake blocks in HiddenPage unless user has edit_metadata', async () => {
    const { HiddenPage } = await import('../pages/Hidden');

    state.me = { ...state.me, is_admin: false, role: 'user', permissions: [] };
    const listenerHtml = renderToStaticMarkup(<HiddenPage />);
    expect(listenerHtml).toContain('Personal Disliked Artist');
    expect(listenerHtml).not.toContain('Скрыто из поиска');
    expect(listenerHtml).not.toContain('Чужие релизы');
    expect(listenerHtml).not.toContain('Hidden From Search');

    state.me = { ...state.me, is_admin: false, role: 'moderator', permissions: ['manage_tidy'] };
    const tidyModHtml = renderToStaticMarkup(<HiddenPage />);
    expect(tidyModHtml).toContain('Personal Disliked Artist');
    expect(tidyModHtml).not.toContain('Скрыто из поиска');
    expect(tidyModHtml).not.toContain('Чужие релизы');

    state.me = { ...state.me, is_admin: false, role: 'moderator', permissions: ['edit_metadata'] };
    const metaModHtml = renderToStaticMarkup(<HiddenPage />);
    expect(metaModHtml).toContain('Personal Disliked Artist');
    expect(metaModHtml).toContain('Скрыто из поиска');
    expect(metaModHtml).toContain('Hidden From Search');
    expect(metaModHtml).toContain('Чужие релизы');
    expect(metaModHtml).toContain('Namesake Album');
  });
});
