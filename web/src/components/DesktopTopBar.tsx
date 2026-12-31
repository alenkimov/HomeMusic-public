import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
} from 'react';
import { api, withQuery } from '../api/client';
import { useActiveDownloads } from '../lib/activeDownloads';
import { commitGlobalSearch, setGlobalSearchQuery, setGlobalSearchTab, useGlobalSearch } from '../lib/globalSearchStore';
import { imageUrl } from '../lib/img';
import { getNativeWindows, isFramelessWindows, isNativeWindows, postWindowsCommand, windowsNativeVersionCode } from '../lib/nativeWindows';
import { useOfflineBannerState } from '../lib/netNotice';
import { effectiveRole, hasAnyPerm, hasPerm, isStaff, ROLE_FULL_LABELS } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { useUnseenReleases } from '../lib/releases';
import { enc, Link, navigate, parseHash, useHistoryNav, useRoute } from '../lib/router';
import { useSession } from '../lib/session';
import { spotifyURL } from '../lib/spotify';
import { confirmDialog } from '../lib/ui';
import { applyUpdateNow, useUpdateState } from '../lib/update';
import { useVersion } from '../lib/version';
import { applyWindowsUpdateNow, openWindowsUpdate, useWindowsUpdateState, type WindowsUpdatePhase } from '../lib/windowsUpdate';
import { FloatingPanel, placeFloatingPanel, type FloatingPos } from './FloatingPanel';
import { Icon, type IconName } from './Icon';
import { LogoAppearanceMenu } from './LogoAppearanceMenu';
import { SearchPill } from './SearchPill';
import { FOCUS_SEARCH } from './TabBar';
import { Spinner, cx } from './ui';

interface WinHostWindow extends Window {
  __hmWinMaximized?: (max: boolean) => void;
}

const isInteractiveTarget = (target: EventTarget | null): boolean =>
  target instanceof Element &&
  Boolean(
    target.closest(
      'a, button, input, textarea, select, label, summary, search, [role="button"], [role="switch"], [role="tab"], [role="menuitem"], [data-no-drag]',
    ),
  );

function useFramelessWindow() {
  const frameless = isFramelessWindows();
  const [maximized, setMaximized] = useState(false);

  useEffect(() => {
    if (!frameless) return;
    let alive = true;
    const win = window as WinHostWindow;
    const prev = win.__hmWinMaximized;
    win.__hmWinMaximized = (max: boolean) => { if (alive) setMaximized(Boolean(max)); };
    void getNativeWindows()?.send('winIsMaximized')
      .then((res) => { if (alive && res.ok && typeof res.maximized === 'boolean') setMaximized(res.maximized); })
      .catch((err: unknown) => { console.debug('winIsMaximized failed', err); });
    return () => {
      alive = false;
      if (prev) win.__hmWinMaximized = prev;
      else delete win.__hmWinMaximized;
    };
  }, [frameless]);

  const onMouseDown = useCallback((e: ReactMouseEvent<HTMLElement>) => {
    if (frameless && e.button === 0 && e.detail === 1 && !isInteractiveTarget(e.target)) postWindowsCommand('winStartDrag');
  }, [frameless]);

  const onDoubleClick = useCallback((e: ReactMouseEvent<HTMLElement>) => {
    if (frameless && !isInteractiveTarget(e.target)) postWindowsCommand('winToggleMaximize');
  }, [frameless]);

  return { frameless, maximized, onMouseDown, onDoubleClick };
}

function WindowsWindowControls({ maximized, flushRight = false }: { maximized: boolean; flushRight?: boolean }) {
  const btn = 'flex h-full w-11 items-center justify-center text-muted transition-colors hover:bg-white/10 hover:text-white';
  return (
    <div className={cx('flex h-full items-stretch', flushRight && '-mr-2 ml-1')} data-no-drag>
      <button type="button" aria-label="Свернуть" title="Свернуть" onClick={() => postWindowsCommand('winMinimize')} className={btn}>
        <Icon name="minus" size={15} />
      </button>
      <button
        type="button"
        aria-label={maximized ? 'Восстановить' : 'Развернуть'}
        title={maximized ? 'Восстановить' : 'Развернуть'}
        onClick={() => postWindowsCommand('winToggleMaximize')}
        className={btn}
      >
        <Icon name={maximized ? 'winRestore' : 'winMax'} size={13} />
      </button>
      <button
        type="button"
        aria-label="Закрыть"
        title="Закрыть"
        onClick={() => postWindowsCommand('winClose')}
        className="flex h-full w-11 items-center justify-center text-muted transition-colors hover:bg-[#e81123] hover:text-white"
      >
        <Icon name="x" size={15} />
      </button>
    </div>
  );
}

export function WindowsMinimalTitleBar() {
  const { frameless, maximized } = useFramelessWindow();

  useEffect(() => {
    if (!frameless) return;
    const onMouseDown = (e: MouseEvent) => {
      if (e.button === 0 && e.detail === 1 && e.clientY <= 44 && !isInteractiveTarget(e.target)) {
        postWindowsCommand('winStartDrag');
      }
    };
    const onDoubleClick = (e: MouseEvent) => {
      if (e.clientY <= 44 && !isInteractiveTarget(e.target)) {
        postWindowsCommand('winToggleMaximize');
      }
    };
    window.addEventListener('mousedown', onMouseDown);
    window.addEventListener('dblclick', onDoubleClick);
    return () => {
      window.removeEventListener('mousedown', onMouseDown);
      window.removeEventListener('dblclick', onDoubleClick);
    };
  }, [frameless]);

  if (!frameless) return null;
  return (
    <div className="fixed right-0 top-0 z-50 flex h-9 select-none items-stretch">
      <WindowsWindowControls maximized={maximized} />
    </div>
  );
}

function TopBarLeft({ nativeWin }: { nativeWin: boolean }) {
  const nav = useHistoryNav();
  const navBtn = 'flex size-8 items-center justify-center rounded-full bg-[#1f1f1f] text-fg transition-colors hover:bg-[#2a2a2a] disabled:pointer-events-none disabled:opacity-35';
  return (
    <div className="flex items-center gap-1.5 justify-self-start">
      <LogoAppearanceMenu nativeWin={nativeWin} />
      <div className="flex items-center gap-1">
        <button type="button" aria-label="Назад" title="Назад" disabled={!nav.canBack} onClick={nav.back} className={navBtn}>
          <Icon name="back" size={17} />
        </button>
        <button type="button" aria-label="Вперёд" title="Вперёд" disabled={!nav.canForward} onClick={nav.forward} className={navBtn}>
          <Icon name="chevron" size={17} />
        </button>
      </div>
    </div>
  );
}

function TopBarSearch({ routePath }: { routePath: string }) {
  const searchRef = useRef<HTMLInputElement>(null);
  const globalSearch = useGlobalSearch();
  const onHome = routePath === '/home';
  const onSearch = routePath === '/search';
  const onTags = routePath === '/tags' || routePath.startsWith('/selection/');
  const value = onSearch ? globalSearch.query : '';

  useEffect(() => {
    const focusInput = () => {
      searchRef.current?.focus();
      searchRef.current?.select();
      if (routePath !== '/search') navigate('/search');
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (isSearchShortcut(e)) {
        e.preventDefault();
        focusInput();
      }
    };
    window.addEventListener(FOCUS_SEARCH, focusInput);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener(FOCUS_SEARCH, focusInput);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [routePath]);

  const openSearchFromClick = (e: ReactMouseEvent<HTMLDivElement>) => {
    if (e.target instanceof Element && e.target.closest('[data-tags-btn]')) return;
    if (!onSearch) {
      setGlobalSearchQuery('', { immediate: true });
      setGlobalSearchTab('catalog');
      navigate('/search');
    }
    searchRef.current?.focus({ preventScroll: true });
  };

  return (
    <div className="flex w-full max-w-[34rem] items-center gap-2 justify-self-center">
      <Link
        to="/home"
        aria-label="Главная"
        title="Главная"
        aria-current={onHome ? 'page' : undefined}
        className={cx(
          'flex size-10 shrink-0 items-center justify-center rounded-full transition-[background-color,color,transform] duration-150 active:scale-95',
          onHome ? 'bg-[#2a2a2a] text-white' : 'bg-[#1f1f1f] text-muted hover:bg-[#2a2a2a] hover:text-fg',
        )}
      >
        <Icon name="home" size={20} stroke={onHome ? 2.4 : 2} />
      </Link>
      <div className="min-w-0 flex-1" onClick={openSearchFromClick}>
        <SearchPill
          size="md"
          inputRef={searchRef}
          maxLength={512}
          value={value}
          placeholder="Что ищем?"
          ariaLabel="Поиск музыки"
          className="h-10 flex-1 !bg-[#1f1f1f] hover:!bg-[#282828] focus-within:!bg-[#282828]"
          onChange={(next) => {
            setGlobalSearchQuery(next, { fromInput: true });
            if (routePath !== '/search') navigate(withQuery('/search', { q: next.trim() || undefined }));
          }}
          onSubmit={() => {
            const trimmed = value.trim();
            const link = spotifyURL(trimmed);
            if (link) { navigate(`/open?url=${enc(link)}`); return; }
            commitGlobalSearch();
            if (trimmed.length >= 2) {
              void api.rememberSearch({ kind: 'query', title: trimmed }).catch((e) => console.debug('remember search failed', e));
            }
            if (routePath !== '/search') navigate(withQuery('/search', { q: trimmed || undefined }));
          }}
          trailing={
            <>
              <span aria-hidden="true" className="mx-0.5 h-4 w-px shrink-0 bg-white/15" />
              <Link
                data-tags-btn
                to="/tags"
                title="Подборки и теги"
                aria-label="Подборки и теги"
                aria-current={onTags ? 'page' : undefined}
                className={cx('flex size-8 shrink-0 items-center justify-center rounded-full transition-colors hover:bg-white/10', onTags ? 'text-accent' : 'text-[#b3b3b3] hover:text-white')}
              >
                <Icon name="tag" size={17} />
              </Link>
            </>
          }
        />
      </div>
    </div>
  );
}

function UserAvatar({ name, avatarUrl, size = 28 }: { name: string; avatarUrl?: string | null; size?: number }) {
  const src = imageUrl(avatarUrl);
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const initial = (name.trim().charAt(0) || '?').toUpperCase();
  if (src && failedSrc !== src) {
    return (
      <img src={src} alt="" width={size} height={size} style={{ width: size, height: size }} onError={() => setFailedSrc(src)} className="shrink-0 rounded-full object-cover" />
    );
  }
  return (
    <span style={{ width: size, height: size }} className="flex shrink-0 items-center justify-center rounded-full bg-accent text-xs font-bold text-on-accent" aria-hidden="true">
      {initial}
    </span>
  );
}

function MenuLinkItem({ to, icon, label, onSelect, trailing }: { to: string; icon: IconName; label: string; onSelect: () => void; trailing?: ReactNode }) {
  return (
    <Link to={to} role="menuitem" onClick={onSelect} className="flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm text-fg transition-colors hover:bg-fg/[0.08]">
      <Icon name={icon} size={17} className="shrink-0 text-muted" />
      <span className="min-w-0 flex-1 truncate">{label}</span>
      {trailing}
    </Link>
  );
}

function TopBarAccountMenu({ nativeWin, routeFull }: { nativeWin: boolean; routeFull: string }) {
  const { me, logout } = useSession();
  const online = useHubReachable();
  const version = useVersion();
  const staff = isStaff(me);
  const isAdmin = effectiveRole(me) === 'admin';
  const canTidy = hasPerm(me, 'manage_tidy');
  const canQuality = hasPerm(me, 'manage_files');
  const canFiles = hasAnyPerm(me, 'manage_files', 'delete_files');
  const showCurator = staff && (canTidy || canQuality || canFiles);
  const showInviteOnly = !showCurator && hasPerm(me, 'invite_users') && !isAdmin;
  const tidyWaiting = useHubQuery({ queryKey: qk.tidy.overview(), queryFn: (s) => api.tidy(s), enabled: online && canTidy, keep: 'menu:tidy' }).data?.total ?? 0;
  const windowsLatest = useHubQuery({ queryKey: qk.system.windowsLatest(), queryFn: (s) => api.windowsLatest(s), enabled: online && nativeWin, keep: 'menu:windows' }).data;
  const winHasUpdate = Boolean(nativeWin && windowsLatest?.available && (windowsLatest.version_code ?? 0) > windowsNativeVersionCode());

  const [openRoute, setOpenRoute] = useState<string | null>(null);
  const [menuPos, setMenuPos] = useState<FloatingPos | null>(null);
  const menuBtnRef = useRef<HTMLButtonElement>(null);
  const menuOpen = openRoute === routeFull;
  const closeMenu = useCallback(() => setOpenRoute(null), []);

  const toggleMenu = () => {
    if (menuOpen) { setOpenRoute(null); return; }
    const rect = menuBtnRef.current?.getBoundingClientRect();
    if (!rect) return;
    setMenuPos(placeFloatingPanel(rect, 256, 380, 'right'));
    setOpenRoute(routeFull);
  };

  const onPanelKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp' && e.key !== 'Home' && e.key !== 'End') return;
    const items = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('a[href], button:not(:disabled)'));
    if (!items.length) return;
    e.preventDefault();
    const cur = document.activeElement instanceof HTMLElement ? items.indexOf(document.activeElement) : -1;
    const nextIdx = e.key === 'ArrowDown' ? (cur < 0 ? 0 : (cur + 1) % items.length)
      : e.key === 'ArrowUp' ? (cur <= 0 ? items.length - 1 : cur - 1)
      : e.key === 'End' ? items.length - 1 : 0;
    items[nextIdx]?.focus();
  };

  const handleLogout = async () => {
    closeMenu();
    if (await confirmDialog({ title: 'Выйти из аккаунта?', okLabel: 'Выйти' })) await logout();
  };

  const roleLabel = ROLE_FULL_LABELS[effectiveRole(me)];

  return (
    <>
      <button
        ref={menuBtnRef}
        type="button"
        aria-expanded={menuOpen}
        aria-haspopup="menu"
        aria-label="Профиль и меню"
        title="Профиль и меню"
        onClick={toggleMenu}
        className={cx('relative flex h-9 items-center gap-1.5 rounded-full p-1 pr-2.5 text-fg transition-colors hover:bg-[#2a2a2a]', menuOpen ? 'bg-[#2a2a2a]' : 'bg-[#1f1f1f]')}
      >
        <UserAvatar name={me.username} avatarUrl={me.avatar_url} size={28} />
        <Icon name="down" size={14} className={cx('text-muted transition-transform duration-150', menuOpen && 'rotate-180')} />
        {(version.fresh || winHasUpdate) && <span className="absolute -right-0.5 -top-0.5 size-2 rounded-full bg-accent ring-2 ring-black" aria-hidden="true" />}
      </button>
      <FloatingPanel open={menuOpen} at={menuPos} onClose={closeMenu} anchorRef={menuBtnRef} label="Меню аккаунта" className="w-64 p-1.5">
        <div role="menu" aria-label="Меню аккаунта" onKeyDown={onPanelKeyDown} className="flex flex-col">
          <Link to="/user/me" role="menuitem" onClick={closeMenu} className="flex items-center gap-2.5 rounded-lg px-2.5 py-2 transition-colors hover:bg-fg/[0.08]">
            <UserAvatar name={me.username} avatarUrl={me.avatar_url} size={32} />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-semibold text-fg">{me.username}</span>
              <span className="block truncate text-xs text-muted">{roleLabel} · Профиль, статистика и история</span>
            </span>
          </Link>
          <hr aria-hidden="true" className="my-1 border-line/70" />
          <MenuLinkItem
            to="/settings"
            icon="settings"
            label="Настройки"
            onSelect={closeMenu}
            trailing={
              winHasUpdate ? (
                <span className="rounded-full bg-accent/15 px-1.5 py-0.5 text-[11px] font-semibold leading-none text-accent">Обновление</span>
              ) : version.fresh ? (
                <span className="size-2 rounded-full bg-accent" aria-hidden="true" />
              ) : (
                <span className="text-[11px] text-dim">Ctrl+,</span>
              )
            }
          />
          <MenuLinkItem to="/settings?tab=appearance" icon="palette" label="Оформление" onSelect={closeMenu} />
          <MenuLinkItem to="/settings?tab=services" icon="transfer" label="Перенос и загрузка музыки" onSelect={closeMenu} />
          {(showCurator || showInviteOnly || isAdmin) && <hr aria-hidden="true" className="my-1 border-line/70" />}
          {showCurator && (
            <MenuLinkItem
              to="/admin?tab=curator"
              icon="wand"
              label="Куратор медиатеки"
              onSelect={closeMenu}
              trailing={tidyWaiting > 0 ? <span className="rounded-full bg-accent px-1.5 py-0.5 text-[11px] font-bold leading-none tabular-nums text-on-accent">{tidyWaiting > 99 ? '99+' : tidyWaiting}</span> : undefined}
            />
          )}
          {showInviteOnly && (
            <MenuLinkItem to="/admin?tab=users" icon="users" label="Приглашения и участники" onSelect={closeMenu} />
          )}
          {isAdmin && <MenuLinkItem to="/admin" icon="server" label="Управление сервером" onSelect={closeMenu} />}
          <hr aria-hidden="true" className="my-1 border-line/70" />
          <button type="button" role="menuitem" onClick={() => void handleLogout()} className="flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm text-danger transition-colors hover:bg-danger/12">
            <Icon name="logout" size={17} className="shrink-0" />
            <span>Выйти</span>
          </button>
        </div>
      </FloatingPanel>
    </>
  );
}

export type TopBarUpdateAction =
  | { kind: 'win_applying' }
  | { kind: 'win_downloading'; pct: number | null }
  | { kind: 'win_waiting' }
  | { kind: 'win_available'; versionName?: string | null }
  | { kind: 'web_available'; applying: boolean };

export interface TopBarUpdateInput {
  nativeWin: boolean;
  winPhase: WindowsUpdatePhase;
  winDownloadedBytes: number;
  winTotalBytes: number;
  winSkippedCode: number | null;
  winLatestAvailable: boolean;
  winLatestCode: number;
  winLatestVersion?: string | null;
  winCurrentCode: number;
  webAvailable: string | null;
  webApplying: boolean;
}

export function resolveTopBarUpdate(input: TopBarUpdateInput): TopBarUpdateAction | null {
  if (input.nativeWin) {
    if (input.winPhase === 'applying') return { kind: 'win_applying' };
    if (input.winPhase === 'downloading') {
      const pct = input.winTotalBytes > 0
        ? Math.min(100, Math.max(0, Math.round((input.winDownloadedBytes / input.winTotalBytes) * 100)))
        : null;
      return { kind: 'win_downloading', pct };
    }
    if (input.winPhase === 'waiting_track') return { kind: 'win_waiting' };
    const winHasUpdate = Boolean(
      input.winLatestAvailable
      && input.winLatestCode > input.winCurrentCode
      && input.winSkippedCode !== input.winLatestCode,
    );
    if (winHasUpdate) return { kind: 'win_available', versionName: input.winLatestVersion };
  }
  if (input.webAvailable) {
    return { kind: 'web_available', applying: input.webApplying };
  }
  return null;
}

function TopBarUpdatePill({ nativeWin, online }: { nativeWin: boolean; online: boolean }) {
  const windowsLatest = useHubQuery({
    queryKey: qk.system.windowsLatest(),
    queryFn: (s) => api.windowsLatest(s),
    enabled: online && nativeWin,
    keep: 'menu:windows',
  }).data;
  const winState = useWindowsUpdateState();
  const webUpdate = useUpdateState();

  const action = resolveTopBarUpdate({
    nativeWin,
    winPhase: winState.phase,
    winDownloadedBytes: winState.downloadedBytes,
    winTotalBytes: winState.totalBytes,
    winSkippedCode: winState.skippedCode,
    winLatestAvailable: Boolean(windowsLatest?.available),
    winLatestCode: windowsLatest?.version_code ?? 0,
    winLatestVersion: windowsLatest?.version_name,
    winCurrentCode: windowsNativeVersionCode(),
    webAvailable: webUpdate.available,
    webApplying: webUpdate.applying,
  });

  if (!action) return null;

  const pillBase = 'mr-1 inline-flex h-8 w-8 shrink-0 items-center justify-center gap-1.5 rounded-full text-xs font-semibold transition-[filter,background-color,transform] duration-150 xl:w-auto xl:px-3';
  const accentPill = cx(pillBase, 'bg-accent text-on-accent hover:brightness-110 active:scale-95');

  if (action.kind === 'win_applying') {
    return (
      <div role="status" aria-live="polite" title="Обновляем и перезапускаем…" className={cx(pillBase, 'bg-[#1f1f1f] text-fg')}>
        <Spinner size={13} className="shrink-0 text-accent" />
        <span className="hidden xl:inline">Обновляем…</span>
      </div>
    );
  }

  if (action.kind === 'win_downloading') {
    return (
      <button
        type="button"
        onClick={openWindowsUpdate}
        aria-label={action.pct !== null ? `Загрузка обновления ${action.pct}%` : 'Загрузка обновления'}
        title="Открыть окно обновления"
        className={cx(pillBase, 'bg-[#1f1f1f] text-fg hover:bg-[#2a2a2a] active:scale-95')}
      >
        <Spinner size={13} className="shrink-0 text-accent" />
        <span className="hidden xl:inline tabular-nums">
          {action.pct !== null ? `Загрузка ${action.pct}%` : 'Загрузка…'}
        </span>
      </button>
    );
  }

  if (action.kind === 'win_waiting') {
    return (
      <button
        type="button"
        onClick={() => void applyWindowsUpdateNow()}
        aria-label="Перезапустить для обновления"
        title="Обновление скачано — нажмите для перезапуска"
        className={accentPill}
      >
        <Icon name="refresh" size={14} className="shrink-0" />
        <span className="hidden xl:inline">Перезапустить →</span>
      </button>
    );
  }

  if (action.kind === 'win_available') {
    return (
      <button
        type="button"
        onClick={openWindowsUpdate}
        aria-label="Доступно обновление"
        title={action.versionName ? `Обновить до v${action.versionName}` : 'Доступно обновление'}
        className={accentPill}
      >
        <Icon name="install" size={14} className="shrink-0" />
        <span className="hidden xl:inline">Обновить →</span>
      </button>
    );
  }

  return (
    <button
      type="button"
      disabled={action.applying}
      onClick={() => void applyUpdateNow()}
      aria-label={action.applying ? 'Обновляем…' : 'Обновить приложение'}
      title={action.applying ? 'Обновляем…' : 'Доступна новая версия — нажмите для обновления'}
      className={cx(accentPill, 'disabled:opacity-70')}
    >
      {action.applying ? <Spinner size={13} className="shrink-0" /> : <Icon name="refresh" size={14} className="shrink-0" />}
      <span className="hidden xl:inline">{action.applying ? 'Обновляем…' : 'Обновить →'}</span>
    </button>
  );
}

function TopBarRight({ nativeWin, frameless, maximized, routePath, routeFull }: {
  nativeWin: boolean; frameless: boolean; maximized: boolean; routePath: string; routeFull: string;
}) {
  const { showOffline } = useOfflineBannerState();
  const activeDownloads = useActiveDownloads();
  const online = useHubReachable();
  const downloadsReview = useHubQuery({
    queryKey: qk.downloads.overview(),
    queryFn: (s) => api.downloadsOverview(s),
    enabled: online,
    staleTime: 120_000,
    keep: 'menu:downloads',
  }).data?.review ?? 0;
  const unseen = useUnseenReleases();

  const onDownloads = routePath.startsWith('/downloads');
  const onSubs = routePath === '/subscriptions';
  const onCommunity = routePath === '/users' || routePath === '/community/map';
  const iconBtn = 'relative flex size-9 items-center justify-center rounded-full transition-colors hover:bg-[#1f1f1f]';

  return (
    <div className="flex h-full items-center gap-1 justify-self-end">
      {showOffline && (
        <Link to="/offline" className="mr-1 inline-flex h-8 items-center gap-1.5 rounded-full bg-info/16 px-3 text-xs font-semibold text-info transition-colors hover:bg-info/24">
          <Icon name="wifiOff" size={14} />
          <span>Без сети</span>
        </Link>
      )}
      <TopBarUpdatePill nativeWin={nativeWin} online={online} />
      <Link to="/downloads" aria-label="Загрузки" title="Загрузки" aria-current={onDownloads ? 'page' : undefined} className={cx(iconBtn, onDownloads ? 'bg-[#1f1f1f] text-white' : 'text-muted hover:text-fg')}>
        <Icon name="download" size={19} />
        {activeDownloads > 0 ? (
          <span className="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[10px] font-bold leading-none tabular-nums text-on-accent ring-2 ring-black">
            {activeDownloads > 99 ? '99+' : activeDownloads}
          </span>
        ) : downloadsReview > 0 ? (
          <span className="absolute right-1.5 top-1.5 size-2 rounded-full bg-warn ring-2 ring-black" aria-hidden="true" />
        ) : null}
      </Link>
      <Link to="/subscriptions" aria-label="Новинки" title={unseen > 0 ? `Новинки подписок · ${unseen}` : 'Новинки'} aria-current={onSubs ? 'page' : undefined} className={cx(iconBtn, onSubs ? 'bg-[#1f1f1f] text-white' : 'text-muted hover:text-fg')}>
        <Icon name="bell" size={19} />
        {unseen > 0 && <span className="absolute right-1.5 top-1.5 size-2 rounded-full bg-accent ring-2 ring-black" title={`Новинки подписок · ${unseen}`} aria-hidden="true" />}
      </Link>
      <Link to="/users" aria-label="Люди и сообщество" title="Люди и сообщество" aria-current={onCommunity ? 'page' : undefined} className={cx(iconBtn, onCommunity ? 'bg-[#1f1f1f] text-white' : 'text-muted hover:text-fg')}>
        <Icon name="users" size={19} />
      </Link>
      <TopBarAccountMenu nativeWin={nativeWin} routeFull={routeFull} />
      {frameless && <WindowsWindowControls maximized={maximized} flushRight />}
    </div>
  );
}

export function isSearchShortcut(
  e: Pick<KeyboardEvent, 'defaultPrevented' | 'ctrlKey' | 'metaKey' | 'shiftKey' | 'altKey' | 'key' | 'code'>,
): boolean {
  if (e.defaultPrevented || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey) return false;
  return e.code === 'KeyK' || e.key === 'k' || e.key === 'K' || e.key === 'л' || e.key === 'Л';
}

export function handleSettingsShortcut(
  e: Pick<KeyboardEvent, 'defaultPrevented' | 'ctrlKey' | 'metaKey' | 'shiftKey' | 'altKey' | 'key' | 'code' | 'preventDefault'>,
  currentHash = typeof window !== 'undefined' ? window.location.hash : '',
): boolean {
  if (e.defaultPrevented || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey) return false;
  if (e.key !== ',' && e.code !== 'Comma') return false;
  e.preventDefault();
  if (parseHash(currentHash).path === '/settings') {
    const input = typeof document !== 'undefined' ? document.getElementById('settings-search-input') : null;
    if (input && 'focus' in input && typeof input.focus === 'function') {
      input.focus();
      if ('select' in input && typeof input.select === 'function') input.select();
    }
    return true;
  }
  navigate('/settings');
  return true;
}

export function DesktopTopBar() {
  const route = useRoute();
  const nativeWin = isNativeWindows();
  const { frameless, maximized, onMouseDown, onDoubleClick } = useFramelessWindow();

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      handleSettingsShortcut(e);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  return (
    <header
      onMouseDown={onMouseDown}
      onDoubleClick={onDoubleClick}
      className="hm-topbar fixed inset-x-0 top-0 z-30 grid h-14 select-none grid-cols-[minmax(max-content,1fr)_minmax(220px,34rem)_minmax(max-content,1fr)] items-center gap-3 bg-black px-2"
    >
      <TopBarLeft nativeWin={nativeWin} />
      <TopBarSearch routePath={route.path} />
      <TopBarRight nativeWin={nativeWin} frameless={frameless} maximized={maximized} routePath={route.path} routeFull={route.full} />
    </header>
  );
}
