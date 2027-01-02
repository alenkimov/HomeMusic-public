import { useMemo, useState } from 'react';
import { api } from '../api/client';
import { AppearanceShowcase } from '../components/AppearanceShowcase';
import { Icon, type IconName } from '../components/Icon';
import { LyricsPrefsCard } from '../components/LyricsPrefsCard';
import {
  AudioSettingsSection,
  DeviceSettingsSection,
  ServicesSettingsSection,
  SettingsGroup,
  SettingsItem,
  useDeviceInstallState,
} from '../components/SettingsSections';
import { Badge, Button, PageHeader, cx } from '../components/ui';
import { useActiveDownloads } from '../lib/activeDownloads';
import { useWideTable } from '../lib/desktop';
import { fmtSize, tracksWord } from '../lib/format';
import { imageUrl } from '../lib/img';
import { primeMobileSearchFocus } from '../lib/mobileSearch';
import { useOfflineBannerState } from '../lib/netNotice';
import { offlineSupported, useKeptLists } from '../lib/offline';
import { effectiveRole, hasAnyPerm, hasPerm, isStaff, ROLE_FULL_LABELS } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { Link, navigate, useRoute } from '../lib/router';
import { useSession } from '../lib/session';
import {
  parseSettingsTab,
  searchSettingsItems,
  SETTINGS_TABS,
  type SettingsSearchItem,
  type SettingsTabId,
} from '../lib/settingsCatalog';
import { confirmDialog } from '../lib/ui';
import { useRegisterPullSearch } from '../lib/topPull';
import { useVersion, WEB_VERSION } from '../lib/version';
import { OfflineContent } from './Offline';
import { SecurityContent } from './Security';

function SettingsSearchField({
  value,
  onChange,
  onClear,
}: {
  value: string;
  onChange: (next: string) => void;
  onClear: () => void;
}) {
  return (
    <div className="relative flex items-center">
      <Icon name="search" size={16} className="pointer-events-none absolute left-3 text-muted" />
      <input
        id="settings-search-input"
        type="search"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder="Поиск в настройках…"
        aria-label="Поиск в настройках"
        className="input !h-11 w-full !pl-9 !pr-11 text-sm"
      />
      {value && (
        <button
          type="button"
          aria-label="Очистить поиск"
          onClick={onClear}
          className="absolute right-0 grid size-11 place-items-center rounded-full text-muted transition-colors hover:bg-fg/10 hover:text-fg"
        >
          <Icon name="x" size={15} />
        </button>
      )}
    </div>
  );
}

function SettingsSearchResults({
  hits,
  query,
  onSelect,
}: {
  hits: readonly SettingsSearchItem[];
  query: string;
  onSelect: (to: string) => void;
}) {
  if (!hits.length) {
    return (
      <div className="rounded-2xl border border-line/70 bg-surface px-5 py-10 text-center">
        <p className="text-sm font-semibold text-fg">По запросу «{query.trim()}» ничего не найдено</p>
        <p className="mt-1 text-xs text-muted">
          Попробуйте: кеш, эквалайзер, плавный переход, караоке, пароль, токен, Spotify или оформление
        </p>
      </div>
    );
  }
  return (
    <section aria-label="Результаты поиска в настройках" className="space-y-2">
      <div className="px-1 text-[13px] font-semibold tracking-tight text-muted">
        Найдено: {hits.length}
      </div>
      <ul className="divide-y divide-line/50 overflow-hidden rounded-2xl border border-line/70 bg-surface">
        {hits.map((hit) => (
          <li key={hit.id}>
            <button
              type="button"
              onClick={() => onSelect(hit.to)}
              className="flex min-h-13 w-full items-center gap-3 px-3.5 py-2.5 text-left transition-colors hover:bg-fg/[0.06]"
            >
              <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-fg/[0.06] text-accent">
                <Icon name={hit.icon} size={17} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm font-semibold text-fg">{hit.title}</span>
                <span className="block truncate text-xs text-muted">
                  {hit.section} · {hit.subtitle}
                </span>
              </span>
              <Icon name="chevron" size={16} className="shrink-0 text-dim" />
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function StorageTabContent({ downloads, review }: { downloads: number; review: number }) {
  return (
    <div className="space-y-6">
      <SettingsGroup title="Загрузки">
        <SettingsItem
          icon="download"
          title="Очередь загрузок"
          subtitle="Активные скачивания и треки, ждущие выбора"
          value={downloads > 0 ? `качается ${downloads > 99 ? '99+' : downloads}` : undefined}
          badge={review ? (review > 999 ? '999+' : String(review)) : undefined}
          badgeTone="warn"
          to="/downloads"
        />
      </SettingsGroup>
      <OfflineContent className="space-y-6" />
    </div>
  );
}

function SettingsTabContent({
  tab,
  meId,
  downloads,
  review,
}: {
  tab: SettingsTabId;
  meId: number;
  downloads: number;
  review: number;
}) {
  switch (tab) {
    case 'account':
      return <SecurityContent />;
    case 'audio':
      return <AudioSettingsSection />;
    case 'lyrics':
      return <LyricsPrefsCard />;
    case 'appearance':
      return <AppearanceShowcase meId={meId} />;
    case 'storage':
      return <StorageTabContent downloads={downloads} review={review} />;
    case 'services':
      return <ServicesSettingsSection />;
    case 'device':
      return <DeviceSettingsSection />;
  }
}

function useSettingsStatusBadges() {
  const { me } = useSession();
  const online = useHubReachable();
  const staff = isStaff(me);
  const isAdmin = effectiveRole(me) === 'admin';
  const canTidy = hasPerm(me, 'manage_tidy');
  const tidy = useHubQuery({
    queryKey: qk.tidy.overview(),
    queryFn: (s) => api.tidy(s),
    enabled: online && canTidy,
    keep: 'menu:tidy',
  }).data;
  const review = useHubQuery({
    queryKey: qk.downloads.overview(),
    queryFn: (s) => api.downloadsOverview(s),
    enabled: online,
    keep: 'menu:downloads',
  }).data?.review ?? 0;
  const backup = useHubQuery({
    queryKey: qk.system.backup(),
    queryFn: (s) => api.backup(s),
    enabled: online && isAdmin,
    keep: 'menu:backup',
  }).data;
  const behind = useHubQuery({
    queryKey: qk.system.updates(),
    queryFn: (s) => api.updates(s),
    enabled: online && isAdmin,
    keep: 'menu:updates',
  }).data?.outdated.length ?? 0;
  const checksWrong = useHubQuery({
    queryKey: qk.system.serviceChecks(),
    queryFn: (s) => api.serviceChecks(s),
    enabled: online && isAdmin,
    keep: 'menu:checks',
  }).data?.attention ?? 0;

  const backupWord = !backup ? undefined : !backup.connected ? 'не настроены' : backup.stale || backup.error ? 'сбой' : undefined;
  const adminWarnCount = checksWrong + behind + (backupWord ? 1 : 0);
  const showCurator = staff && (canTidy || hasAnyPerm(me, 'manage_files', 'delete_files', 'edit_metadata'));
  const showInviteOnly = !showCurator && hasPerm(me, 'invite_users') && !isAdmin;

  return {
    isAdmin,
    showCurator,
    showInviteOnly,
    tidyWaiting: tidy?.total ?? 0,
    review,
    adminWarnCount,
  };
}

function SettingsDesktopView({
  meId,
  activeTab,
  searchQuery,
  setSearchQuery,
  searchHits,
  downloads,
  badges,
  hasDeviceUpdate,
  versionLabel,
  versionFresh,
  onSelectHit,
  onLogout,
}: {
  meId: number;
  activeTab: SettingsTabId;
  searchQuery: string;
  setSearchQuery: (v: string) => void;
  searchHits: readonly SettingsSearchItem[];
  downloads: number;
  badges: ReturnType<typeof useSettingsStatusBadges>;
  hasDeviceUpdate: boolean;
  versionLabel: string;
  versionFresh: boolean;
  onSelectHit: (to: string) => void;
  onLogout: () => void;
}) {
  const searching = searchQuery.trim().length > 0;
  const activeMeta = SETTINGS_TABS.find((t) => t.id === activeTab) ?? SETTINGS_TABS[0];

  return (
    <div className="mx-auto max-w-5xl px-4 pb-8 pt-2">
      <div className="flex items-start gap-7">
        <aside
          aria-label="Разделы настроек"
          className="sticky top-[calc(var(--page-top)+0.75rem)] w-64 shrink-0 space-y-4 self-start"
        >
          <h1 className="px-2 text-2xl font-bold tracking-tight">Настройки</h1>
          <SettingsSearchField value={searchQuery} onChange={setSearchQuery} onClear={() => setSearchQuery('')} />

          <nav className="space-y-0.5" aria-label="Личные настройки">
            {SETTINGS_TABS.map((t) => {
              const selected = !searching && activeTab === t.id;
              const hasDeviceDot = t.id === 'device' && (hasDeviceUpdate || versionFresh);
              return (
                <button
                  key={t.id}
                  type="button"
                  aria-current={selected ? 'page' : undefined}
                  onClick={() => {
                    setSearchQuery('');
                    navigate(`/settings?tab=${t.id}`, { replace: true });
                  }}
                  className={cx(
                    'flex min-h-10 w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-sm transition-colors',
                    selected ? 'bg-fg/[0.09] font-semibold text-fg' : 'text-muted hover:bg-fg/[0.05] hover:text-fg',
                  )}
                >
                  <Icon name={t.icon} size={17} className={selected ? 'shrink-0 text-accent' : 'shrink-0 text-muted'} />
                  <span className="min-w-0 flex-1 truncate">{t.title}</span>
                  {hasDeviceDot && <span className="size-2 shrink-0 rounded-full bg-accent" aria-hidden="true" />}
                </button>
              );
            })}
          </nav>

          {(badges.showCurator || badges.showInviteOnly || badges.isAdmin) && (
            <>
              <hr className="border-line/60" />
              <div className="space-y-1">
                {badges.showCurator && (
                  <Link
                    to="/admin?tab=curator"
                    className="flex min-h-10 items-center gap-2.5 rounded-xl px-3 py-2 text-sm text-muted transition-colors hover:bg-fg/[0.05] hover:text-fg"
                  >
                    <Icon name="wand" size={17} className="shrink-0" />
                    <span className="min-w-0 flex-1 truncate">Куратор медиатеки</span>
                    {badges.tidyWaiting > 0 && (
                      <Badge solid tone="accent">{badges.tidyWaiting > 99 ? '99+' : badges.tidyWaiting}</Badge>
                    )}
                  </Link>
                )}
                {badges.showInviteOnly && (
                  <Link
                    to="/admin?tab=users"
                    className="flex min-h-10 items-center gap-2.5 rounded-xl px-3 py-2 text-sm text-muted transition-colors hover:bg-fg/[0.05] hover:text-fg"
                  >
                    <Icon name="users" size={17} className="shrink-0" />
                    <span className="min-w-0 flex-1 truncate">Приглашения и участники</span>
                  </Link>
                )}
                {badges.isAdmin && (
                  <Link
                    to="/admin"
                    className="flex min-h-10 items-center gap-2.5 rounded-xl px-3 py-2 text-sm text-muted transition-colors hover:bg-fg/[0.05] hover:text-fg"
                  >
                    <Icon name="server" size={17} className="shrink-0" />
                    <span className="min-w-0 flex-1 truncate">Управление сервером</span>
                    {badges.adminWarnCount > 0 && <Badge solid tone="warn">{badges.adminWarnCount}</Badge>}
                  </Link>
                )}
              </div>
            </>
          )}

          <div className="space-y-1 border-t border-line/60 pt-3">
            <button
              type="button"
              onClick={onLogout}
              className="flex min-h-10 w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-sm text-danger transition-colors hover:bg-danger/10"
            >
              <Icon name="logout" size={17} className="shrink-0" />
              <span>Выйти из аккаунта</span>
            </button>
            <Link
              to="/whats-new"
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs text-dim transition-colors hover:text-fg"
            >
              <span>HomeMusic {versionLabel}</span>
              <span>·</span>
              <span className="text-accent">Что нового</span>
              {versionFresh && <span className="size-1.5 rounded-full bg-accent" aria-hidden="true" />}
            </Link>
          </div>
        </aside>

        <section aria-label={searching ? 'Результаты поиска' : activeMeta.title} className="min-w-0 flex-1 space-y-5">
          {searching ? (
            <SettingsSearchResults hits={searchHits} query={searchQuery} onSelect={onSelectHit} />
          ) : (
            <>
              <header className="border-b border-line/50 pb-3">
                <h2 className="text-xl font-bold tracking-tight text-fg">{activeMeta.title}</h2>
                <p className="mt-0.5 text-xs text-muted">{activeMeta.subtitle}</p>
              </header>
              <SettingsTabContent tab={activeTab} meId={meId} downloads={downloads} review={badges.review} />
            </>
          )}
        </section>
      </div>
    </div>
  );
}

function SettingsMobileHeaderCards({ downloads, review }: { downloads: number; review: number }) {
  const { me } = useSession();
  const { showOffline } = useOfflineBannerState();
  const device = useDeviceInstallState();
  const role = effectiveRole(me);
  const roleLabel = ROLE_FULL_LABELS[role];

  return (
    <>
      {showOffline && (
        <Link
          to="/offline"
          role="status"
          className="flex min-h-11 items-center gap-3 rounded-xl border border-info/25 bg-info/10 px-3.5 py-2.5 text-sm text-fg transition-colors hover:bg-info/15"
        >
          <Icon name="wifiOff" size={18} className="shrink-0 text-info" />
          <span className="min-w-0 flex-1 truncate font-medium">Без сети · доступны скачанные треки</span>
          <Icon name="chevron" size={16} className="shrink-0 text-info/75" />
        </Link>
      )}

      {(downloads > 0 || review > 0) && (
        <Link
          to="/downloads"
          className={cx(
            'flex min-h-11 items-center gap-3 rounded-xl border px-3.5 py-2.5 text-sm text-fg transition-colors',
            downloads > 0
              ? 'border-accent/30 bg-accent/10 hover:bg-accent/16'
              : 'border-warn/30 bg-warn/10 hover:bg-warn/16',
          )}
        >
          <Icon name="download" size={18} className={cx('shrink-0', downloads > 0 ? 'text-accent' : 'text-warn')} />
          <span className="min-w-0 flex-1 truncate font-medium">
            {downloads > 0
              ? `Очередь загрузок · качается ${downloads > 99 ? '99+' : downloads}`
              : `Очередь загрузок · ждут выбора ${review > 999 ? '999+' : review}`}
          </span>
          <Badge solid tone={downloads > 0 ? 'accent' : 'warn'}>
            {downloads > 0 ? (downloads > 99 ? '99+' : String(downloads)) : (review > 999 ? '999+' : String(review))}
          </Badge>
          <Icon name="chevron" size={16} className="shrink-0 text-dim" />
        </Link>
      )}

      {device.appUpdate && (
        <button
          type="button"
          disabled={device.appUpdate.disabled}
          onClick={device.appUpdate.open}
          className="flex min-h-11 w-full items-center gap-3 rounded-xl border border-accent/30 bg-accent/12 px-3.5 py-2.5 text-left text-sm text-fg transition-colors hover:bg-accent/18 disabled:opacity-70"
        >
          <Icon name="install" size={18} className="shrink-0 text-accent" />
          <span className="min-w-0 flex-1 truncate font-medium">
            {device.appUpdate.version
              ? `Доступно обновление приложения · v${device.appUpdate.version}`
              : 'Доступно обновление приложения'}
          </span>
          {device.appUpdate.badge ? (
            <Badge solid size="md" tone="accent">{device.appUpdate.badge}</Badge>
          ) : (
            <Icon name="chevron" size={16} className="shrink-0 text-accent/80" />
          )}
        </button>
      )}

      <Link
        to="/user/me"
        className="flex min-h-[4.25rem] items-center gap-3.5 rounded-2xl border border-line/70 bg-surface px-3.5 py-2.5 transition-colors hover:bg-fg/[0.05]"
      >
        {me.avatar_url ? (
          <img src={imageUrl(me.avatar_url)} alt="" className="h-11 w-11 shrink-0 rounded-full object-cover" />
        ) : (
          <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-accent/15 text-lg font-bold uppercase text-accent">
            {me.username.slice(0, 1)}
          </span>
        )}
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-2">
            <span className="truncate font-semibold text-fg">{me.username}</span>
            {role !== 'user' && (
              <Badge solid={role === 'admin'} tone="accent">{role === 'admin' ? 'Админ' : 'Модер'}</Badge>
            )}
          </span>
          <span className="block truncate text-xs text-muted">
            {roleLabel} · Мой профиль, статистика и история
          </span>
        </span>
        <Icon name="chevron" size={16} className="shrink-0 text-dim" />
      </Link>
    </>
  );
}

function SettingsMobileOverview({
  searchQuery,
  setSearchQuery,
  searchHits,
  downloads,
  badges,
  onSelectHit,
  onLogout,
}: {
  searchQuery: string;
  setSearchQuery: (v: string) => void;
  searchHits: readonly SettingsSearchItem[];
  downloads: number;
  badges: ReturnType<typeof useSettingsStatusBadges>;
  onSelectHit: (to: string) => void;
  onLogout: () => void;
}) {
  const version = useVersion();
  const kept = useKeptLists();
  const device = useDeviceInstallState();
  const searching = searchQuery.trim().length > 0;

  const quickStrip: Array<{ to: string; icon: IconName; label: string }> = [
    { to: '/history', icon: 'history', label: 'История' },
    { to: '/users', icon: 'users', label: 'Люди' },
    { to: '/taste', icon: 'mix', label: 'Настройка вкуса' },
  ];

  return (
    <div className="hm-collection pt-safe pb-8">
      <h1 className="hm-page-title flex min-h-16 items-center">Настройки</h1>

      <div className="space-y-5">
        <SettingsMobileHeaderCards downloads={downloads} review={badges.review} />

        <SettingsSearchField value={searchQuery} onChange={setSearchQuery} onClear={() => setSearchQuery('')} />

        {searching ? (
          <SettingsSearchResults hits={searchHits} query={searchQuery} onSelect={onSelectHit} />
        ) : (
          <>
            <nav aria-label="Быстрый доступ" className="no-scrollbar flex gap-2 overflow-x-auto pb-1">
              {quickStrip.map((q) => (
                <Link
                  key={q.to}
                  to={q.to}
                  className="inline-flex min-h-11 shrink-0 items-center gap-2 rounded-full border border-line/70 bg-surface px-3.5 py-2 text-sm font-medium text-fg transition-colors hover:bg-raised"
                >
                  <Icon name={q.icon} size={16} className="shrink-0 text-muted" />
                  <span>{q.label}</span>
                </Link>
              ))}
            </nav>

            <SettingsGroup>
              {SETTINGS_TABS.map((t) => {
                const storageValue =
                  t.id === 'storage' && offlineSupported() && kept.tracks
                    ? `${tracksWord(kept.tracks)} · ${fmtSize(kept.bytes)}`
                    : undefined;
                const storageBadge =
                  t.id === 'storage'
                    ? downloads > 0
                      ? (downloads > 99 ? '99+' : String(downloads))
                      : badges.review > 0
                        ? (badges.review > 999 ? '999+' : String(badges.review))
                        : undefined
                    : undefined;
                const deviceBadge =
                  t.id === 'device' && (device.hasNativeUpdate || device.webUpdate.available)
                    ? 'Обновить'
                    : undefined;
                return (
                  <SettingsItem
                    key={t.id}
                    icon={t.icon}
                    title={t.title}
                    subtitle={storageValue ?? t.subtitle}
                    badge={storageBadge ?? deviceBadge}
                    badgeTone={t.id === 'storage' && downloads === 0 && badges.review > 0 ? 'warn' : 'accent'}
                    dot={t.id === 'device' && !deviceBadge && version.fresh}
                    to={`/settings?tab=${t.id}`}
                  />
                );
              })}
            </SettingsGroup>

            {(badges.showCurator || badges.showInviteOnly || badges.isAdmin) && (
              <SettingsGroup title="Куратор и сервер">
                {badges.showCurator && (
                  <SettingsItem
                    icon="wand"
                    title="Куратор медиатеки"
                    subtitle="Порядок, качество аудио, файлы и скрытые релизы"
                    badge={badges.tidyWaiting > 0 ? (badges.tidyWaiting > 99 ? '99+' : String(badges.tidyWaiting)) : undefined}
                    to="/admin?tab=curator"
                  />
                )}
                {badges.showInviteOnly && (
                  <SettingsItem
                    icon="users"
                    title="Приглашения и участники"
                    subtitle="Права доступа, квоты диска и ссылки-приглашения"
                    to="/admin?tab=users"
                  />
                )}
                {badges.isAdmin && (
                  <SettingsItem
                    icon="server"
                    title="Управление сервером"
                    subtitle="GPU, проверки сервисов, прокси, бэкапы и парсеры"
                    badge={badges.adminWarnCount > 0 ? String(badges.adminWarnCount) : undefined}
                    badgeTone="warn"
                    to="/admin"
                  />
                )}
              </SettingsGroup>
            )}

            <Button variant="danger" block icon="logout" onClick={onLogout}>
              Выйти из аккаунта
            </Button>

            <p className="pt-2 text-center text-xs text-dim">
              <Link to="/whats-new" className="inline-flex items-center gap-1.5 transition-colors hover:text-fg">
                HomeMusic {version.data?.version ?? WEB_VERSION} · <span className="text-accent">Что нового</span>
                {version.fresh && <span className="size-2 rounded-full bg-accent" aria-label="есть новое" />}
              </Link>
            </p>
          </>
        )}
      </div>
    </div>
  );
}

export function SettingsPage({ forcedTab }: { forcedTab?: SettingsTabId }) {
  const desktop = useWideTable();
  const route = useRoute();
  const { me, logout } = useSession();
  const version = useVersion();
  const downloads = useActiveDownloads();
  const device = useDeviceInstallState();
  const badges = useSettingsStatusBadges();
  const [searchQuery, setSearchQuery] = useState('');

  const queryTab = forcedTab ?? parseSettingsTab(route.query.get('tab'));
  const activeTab: SettingsTabId = queryTab ?? 'account';
  const searchHits = useMemo(() => searchSettingsItems(searchQuery, me), [searchQuery, me]);

  useRegisterPullSearch(
    !desktop && !queryTab
      ? () => {
          primeMobileSearchFocus();
          const input = document.getElementById('settings-search-input');
          if (input instanceof HTMLInputElement) {
            input.focus({ preventScroll: true });
            input.select();
          }
        }
      : null,
  );

  const doLogout = async () => {
    if (await confirmDialog({ title: 'Выйти из аккаунта?', okLabel: 'Выйти' })) await logout();
  };

  const openSearchHit = (to: string) => {
    setSearchQuery('');
    navigate(to);
  };

  if (desktop) {
    return (
      <SettingsDesktopView
        meId={me.id}
        activeTab={activeTab}
        searchQuery={searchQuery}
        setSearchQuery={setSearchQuery}
        searchHits={searchHits}
        downloads={downloads}
        badges={badges}
        hasDeviceUpdate={device.hasNativeUpdate || Boolean(device.webUpdate.available)}
        versionLabel={version.data?.version ?? WEB_VERSION}
        versionFresh={version.fresh}
        onSelectHit={openSearchHit}
        onLogout={() => void doLogout()}
      />
    );
  }

  if (queryTab) {
    const activeMeta = SETTINGS_TABS.find((t) => t.id === queryTab) ?? SETTINGS_TABS[0];
    return (
      <div className="mx-auto max-w-2xl pb-8">
        <PageHeader title={activeMeta.title} back="/settings" />
        <div className="px-3 sm:px-5">
          <SettingsTabContent tab={queryTab} meId={me.id} downloads={downloads} review={badges.review} />
        </div>
      </div>
    );
  }

  return (
    <SettingsMobileOverview
      searchQuery={searchQuery}
      setSearchQuery={setSearchQuery}
      searchHits={searchHits}
      downloads={downloads}
      badges={badges}
      onSelectHit={openSearchHit}
      onLogout={() => void doLogout()}
    />
  );
}
