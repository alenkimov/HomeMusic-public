import { useEffect, useState, type CSSProperties, type ReactNode } from 'react';
import { api } from '../api/client';
import { openAndroidUpdate } from '../lib/androidUpdate';
import { useDesktop } from '../lib/desktop';
import { useDislikes } from '../lib/dislikes';
import { activeEqLabel, openEqualizer, useEqualizer } from '../lib/equalizer';
import { isIosUpdateAvailable, openIosUpdate } from '../lib/iosUpdate';
import { IOS, IOS_BROWSER } from '../lib/listenState';
import { getNativeAndroid, isAndroidBrowser } from '../lib/nativeAndroid';
import { getNativeIos, iosNativeVersionName, openIosServerPrompt } from '../lib/nativeIos';
import { getNativeWindows, isWindowsBrowser, openWindowsServerPrompt } from '../lib/nativeWindows';
import {
  updatePlaybackSettings,
  usePlaybackSettings,
  type CrossfadeSec,
} from '../lib/playbackSettings';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link } from '../lib/router';
import { useSession } from '../lib/session';
import { openTelegramSetup } from '../lib/telegram';
import { applyUpdateNow, useUpdateState } from '../lib/update';
import { useVersion, WEB_VERSION } from '../lib/version';
import { openWindowsUpdate } from '../lib/windowsUpdate';
import { BrandIcon } from './BrandIcon';
import { Icon, type IconName } from './Icon';
import { NowPlayingCard } from './NowPlayingCard';
import { Badge, SwitchVisual, cx } from './ui';

interface InstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>;
}

let deferredInstall: InstallPromptEvent | null = null;
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    deferredInstall = e as InstallPromptEvent;
  });
}

export function SettingsGroup({
  title,
  right,
  children,
}: {
  title?: string;
  right?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="@container">
      {(title || right) && (
        <div className="mb-2 flex items-center justify-between gap-2 px-1">
          {title && <h2 className="text-[13px] font-semibold tracking-tight text-muted">{title}</h2>}
          {right}
        </div>
      )}
      <ul className="divide-y divide-line/50 overflow-hidden rounded-2xl border border-line/70 bg-surface">{children}</ul>
    </section>
  );
}

export function SettingsIconTile({ icon, brand }: { icon: IconName; brand?: string }) {
  return (
    <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-fg/[0.05] text-muted">
      {brand ? <BrandIcon service={brand} size={18} /> : <Icon name={icon} size={17} />}
    </span>
  );
}

export function SettingsSwitchItem({
  icon,
  brand,
  title,
  subtitle,
  checked,
  disabled,
  onToggle,
}: {
  icon: IconName;
  brand?: string;
  title: string;
  subtitle?: string;
  checked: boolean;
  disabled?: boolean;
  onToggle: () => void;
}) {
  return (
    <li>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        disabled={disabled}
        onClick={onToggle}
        className="flex min-h-13.5 w-full items-center gap-3 px-4 py-2.5 text-left text-sm transition-colors duration-150 hover:bg-fg/[0.04] active:bg-fg/[0.08] disabled:pointer-events-none disabled:opacity-50"
      >
        <SettingsIconTile icon={icon} brand={brand} />
        <span className="min-w-0 flex-1">
          <span className="block font-semibold text-fg">{title}</span>
          {subtitle && <span className="mt-0.5 block text-xs leading-snug text-muted">{subtitle}</span>}
        </span>
        <SwitchVisual checked={checked} disabled={disabled} />
      </button>
    </li>
  );
}

export function SettingsControlItem({
  icon,
  brand,
  title,
  subtitle,
  control,
  stack = false,
}: {
  icon?: IconName;
  brand?: string;
  title: string;
  subtitle?: string;
  control: ReactNode;
  stack?: boolean;
}) {
  return (
    <li
      className={cx(
        'px-4 py-3 text-sm',
        stack
          ? 'flex flex-col gap-2.5 @xl:flex-row @xl:items-center @xl:justify-between'
          : 'flex flex-wrap items-center justify-between gap-3',
      )}
    >
      <div className="flex min-w-0 flex-1 items-center gap-3">
        {icon && <SettingsIconTile icon={icon} brand={brand} />}
        <div className="min-w-0 flex-1">
          <div className="font-semibold text-fg">{title}</div>
          {subtitle && <div className="mt-0.5 text-xs leading-snug text-muted">{subtitle}</div>}
        </div>
      </div>
      <div className={cx('shrink-0', stack && icon && 'pl-11 @xl:pl-0')}>{control}</div>
    </li>
  );
}

export function SettingsItem({
  icon,
  title,
  subtitle,
  value,
  badge,
  badgeTone = 'accent',
  dot,
  to,
  href,
  onClick,
  right,
  brand,
}: {
  brand?: string;
  icon: IconName;
  title: string;
  subtitle?: string;
  value?: string;
  badge?: string;
  badgeTone?: 'accent' | 'warn' | 'muted';
  dot?: boolean;
  to?: string;
  href?: string;
  onClick?: () => void;
  right?: ReactNode;
}) {
  const interactive = Boolean(to || href || onClick);
  const inner = (
    <>
      <SettingsIconTile icon={icon} brand={brand} />
      <span className="flex min-h-12 min-w-0 flex-1 items-center gap-2.5 py-2">
        <span className="min-w-0 flex-1">
          <span className="block truncate font-semibold text-fg">{title}</span>
          {subtitle && <span className="mt-0.5 block truncate text-xs text-muted">{subtitle}</span>}
        </span>
        {value && <span className="max-w-[42%] shrink-0 truncate text-[13px] text-muted">{value}</span>}
        {badge && <Badge solid={badgeTone !== 'muted'} size="sm" tone={badgeTone}>{badge}</Badge>}
        {!badge && dot && <span className="size-2 shrink-0 rounded-full bg-accent" aria-hidden="true" />}
        {right}
        {interactive && <Icon name={href ? 'external' : 'chevron'} size={16} className="shrink-0 text-dim" />}
      </span>
    </>
  );
  const baseCls = 'flex w-full items-center gap-3 px-4 text-left text-sm';
  const interactiveCls = cx(baseCls, 'transition-colors duration-150 hover:bg-fg/[0.04] active:bg-fg/[0.08]');
  return (
    <li>
      {to ? (
        <Link to={to} className={interactiveCls}>{inner}</Link>
      ) : href ? (
        <a href={href} target="_blank" rel="noopener noreferrer" className={interactiveCls}>{inner}</a>
      ) : onClick ? (
        <button type="button" onClick={onClick} className={interactiveCls}>{inner}</button>
      ) : (
        <div className={baseCls}>{inner}</div>
      )}
    </li>
  );
}

export function AudioSettingsSection() {
  const playback = usePlaybackSettings();
  const eq = useEqualizer();
  const hiddenCount = useDislikes().length;

  return (
    <div className="space-y-6">
      <SettingsGroup title="Громкость и переходы">
        {!IOS_BROWSER && (
          <SettingsSwitchItem
            icon="volume"
            title="Выравнивание громкости"
            subtitle="Одинаковая громкость тихих и громких записей (−14 LUFS)"
            checked={playback.normalizeLoudness}
            onToggle={() => updatePlaybackSettings({ normalizeLoudness: !playback.normalizeLoudness })}
          />
        )}
        {!IOS && (
          <SettingsItem
            icon="equalizer"
            title="Эквалайзер"
            subtitle="10 полос, свои пресеты и память для каждого выхода"
            value={activeEqLabel(eq)}
            onClick={openEqualizer}
          />
        )}
        {!IOS_BROWSER && (
          <li className="px-4 py-3 text-sm">
            <div className="flex items-center justify-between gap-3">
              <div className="flex min-w-0 flex-1 items-center gap-3">
                <SettingsIconTile icon="crossfade" />
                <div className="min-w-0 flex-1">
                  <div className="font-semibold text-fg">Плавный переход между треками</div>
                  <div className="mt-0.5 text-xs leading-snug text-muted">
                    Следующая песня мягко вступает до затухания текущей
                  </div>
                </div>
              </div>
              <Badge
                tone={playback.crossfadeSec > 0 ? 'accent' : 'muted'}
                className="tabular-nums"
              >
                {playback.crossfadeSec === 0 ? 'Выкл' : `${playback.crossfadeSec} с`}
              </Badge>
            </div>
            <div className="mt-2.5 pl-11">
              <input
                type="range"
                min={0}
                max={12}
                step={1}
                value={playback.crossfadeSec}
                aria-label="Длительность плавного перехода"
                aria-valuetext={playback.crossfadeSec === 0 ? 'Выключено' : `${playback.crossfadeSec} сек.`}
                style={{ '--p': `${(playback.crossfadeSec / 12) * 100}%` } as CSSProperties}
                className="hm-range hm-settings-range w-full"
                onChange={(e) => updatePlaybackSettings({ crossfadeSec: Number(e.target.value) as CrossfadeSec })}
              />
              <div className="flex justify-between text-[11px] tabular-nums text-dim">
                <span>Выкл</span>
                <span>12 с</span>
              </div>
            </div>
          </li>
        )}
        <SettingsSwitchItem
          icon="wave"
          title="Умные переходы"
          subtitle="Пропуск тишины в начале и конце; внутри альбома паузы сохраняются"
          checked={playback.smartTransitions}
          onToggle={() => updatePlaybackSettings({ smartTransitions: !playback.smartTransitions })}
        />
      </SettingsGroup>

      <SettingsGroup title="Фильтр рекомендаций">
        <SettingsItem
          icon="ban"
          title="Скрытые треки и артисты"
          subtitle="Что не попадает в «Мою волну» и миксы"
          value={hiddenCount ? String(hiddenCount) : undefined}
          to="/hidden"
        />
      </SettingsGroup>
    </div>
  );
}

export function ServicesSettingsSection() {
  const { me } = useSession();
  const telegram = useHubQuery({ queryKey: qk.system.telegram(), queryFn: (s) => api.telegram(s) });
  const telegramLabel = telegram.data?.ready
    ? 'подключён'
    : telegram.data?.configured
      ? 'не подключён'
      : telegram.data
        ? 'не настроен'
        : undefined;

  return (
    <div className="space-y-6">
      <SettingsGroup title="Перенести медиатеку">
        <SettingsItem icon="transfer" brand="yandex" to="/import?from=yandex" title="Я.Музыка" />
        <SettingsItem icon="transfer" brand="vk" to="/import?from=vk" title="ВКонтакте" />
        <SettingsItem icon="transfer" brand="spotify" to="/import?from=spotify" title="Spotify" />
        <SettingsItem icon="history" to="/user/me?tab=stats" title="Импорт истории Spotify" subtitle="Загрузка архива прослушиваний для статистики" />
        <SettingsItem icon="upload" to="/upload" title="Загрузить свои аудиофайлы" />
      </SettingsGroup>

      <SettingsGroup title="Подключения">
        <SettingsItem icon="link" to="/integrations" title="Сторонние каталоги и скробблинг" />
        <SettingsItem icon="send" brand="telegram" title="Отправка треков в Telegram" value={telegramLabel} onClick={() => openTelegramSetup()} />
        {me.public_music_url && (
          <SettingsItem icon="external" brand="navidrome" href={me.public_music_url} title="Navidrome (Subsonic)" />
        )}
      </SettingsGroup>

      <NowPlayingCard />
    </div>
  );
}

export function useDeviceInstallState() {
  const [canInstall, setCanInstall] = useState(!!deferredInstall);
  const standalone = typeof window !== 'undefined' && window.matchMedia?.('(display-mode: standalone)').matches;
  const nativeApp = getNativeAndroid();
  const nativeIos = getNativeIos();
  const nativeWin = getNativeWindows();
  const androidBrowser = isAndroidBrowser();
  const windowsBrowser = isWindowsBrowser();

  const androidLatest = useHubQuery({
    queryKey: qk.system.androidLatest(),
    queryFn: (s) => api.androidLatest(s),
    enabled: nativeApp !== null || androidBrowser,
    keep: 'menu:android',
  }).data;
  const iosLatest = useHubQuery({
    queryKey: qk.system.iosLatest(),
    queryFn: (s) => api.iosLatest(s),
    enabled: nativeIos !== null || IOS_BROWSER,
    keep: 'menu:ios',
  }).data;
  const windowsLatest = useHubQuery({
    queryKey: qk.system.windowsLatest(),
    queryFn: (s) => api.windowsLatest(s),
    enabled: nativeWin !== null || windowsBrowser,
    keep: 'menu:windows',
  }).data;

  const nativeVersionCode = nativeApp?.getVersionCode() ?? 0;
  const nativeVersionName = nativeApp?.getVersionName() ?? '';
  const iosVersionName = iosNativeVersionName(nativeIos);
  const winVersionCode = nativeWin?.getVersionCode?.() ?? nativeWin?.versionCode ?? 0;
  const winVersionName = nativeWin?.getVersionName?.() ?? nativeWin?.versionName ?? '';

  const androidHasUpdate = Boolean(nativeApp && androidLatest?.available && androidLatest.version_code > nativeVersionCode);
  const iosHasUpdate = isIosUpdateAvailable(nativeIos, iosLatest);
  const winHasUpdate = Boolean(nativeWin && windowsLatest?.available && (windowsLatest.version_code ?? 0) > winVersionCode);
  const webUpdate = useUpdateState();
  const hasNativeUpdate = iosHasUpdate || androidHasUpdate || winHasUpdate;

  const appUpdate = iosHasUpdate
    ? { version: iosLatest?.version_name, badge: undefined as string | undefined, disabled: false, open: openIosUpdate }
    : androidHasUpdate
      ? { version: androidLatest?.version_name, badge: undefined as string | undefined, disabled: false, open: openAndroidUpdate }
      : winHasUpdate
        ? { version: windowsLatest?.version_name, badge: undefined as string | undefined, disabled: false, open: openWindowsUpdate }
        : webUpdate.available
          ? {
              version: undefined,
              badge: webUpdate.applying ? 'Обновляем…' : 'Обновить',
              disabled: webUpdate.applying,
              open: () => { void applyUpdateNow(); },
            }
          : null;

  useEffect(() => {
    const on = () => setCanInstall(!!deferredInstall);
    window.addEventListener('beforeinstallprompt', on);
    window.addEventListener('appinstalled', on);
    return () => {
      window.removeEventListener('beforeinstallprompt', on);
      window.removeEventListener('appinstalled', on);
    };
  }, []);

  const install = async () => {
    if (!deferredInstall) return;
    await deferredInstall.prompt();
    await deferredInstall.userChoice.catch((e) => console.debug('pwa install choice failed', e));
    deferredInstall = null;
    setCanInstall(false);
  };

  return {
    canInstall,
    standalone,
    nativeApp,
    nativeIos,
    nativeWin,
    androidBrowser,
    windowsBrowser,
    androidLatest,
    iosLatest,
    windowsLatest,
    nativeVersionName,
    iosVersionName,
    winVersionName,
    androidHasUpdate,
    iosHasUpdate,
    winHasUpdate,
    hasNativeUpdate,
    webUpdate,
    appUpdate,
    install,
  };
}

const fmtMb = (bytes?: number | null) =>
  bytes ? `${(bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} МБ` : undefined;

export function DeviceSettingsSection() {
  const version = useVersion();
  const desktop = useDesktop();
  const d = useDeviceInstallState();
  const hasPlatformControls = Boolean(
    d.nativeApp || d.nativeIos || d.nativeWin
    || (d.androidBrowser && d.androidLatest?.available)
    || (IOS_BROWSER && d.iosLatest?.available)
    || (d.windowsBrowser && d.windowsLatest?.available)
    || (d.canInstall && !d.standalone)
    || d.webUpdate.available,
  );

  return (
    <div className="space-y-6">
      {hasPlatformControls && (
        <SettingsGroup title="Это устройство">
          {d.nativeApp && (
            <>
              <SettingsItem
                icon="install"
                title="Приложение Android"
                value={d.androidHasUpdate ? undefined : `v${d.nativeVersionName}`}
                badge={d.androidHasUpdate ? 'Обновить' : undefined}
                onClick={d.androidHasUpdate ? openAndroidUpdate : undefined}
              />
              <SettingsItem
                icon="activity"
                title="Работа в фоне (батарея)"
                value="Настройки"
                onClick={() => d.nativeApp?.openBatterySettings()}
              />
            </>
          )}
          {d.nativeIos && (
            <>
              <SettingsItem
                icon="install"
                title="Приложение iPhone"
                value={d.iosHasUpdate ? undefined : `v${d.iosVersionName}`}
                badge={d.iosHasUpdate ? 'Обновить' : undefined}
                onClick={d.iosHasUpdate ? openIosUpdate : undefined}
              />
              <SettingsItem
                icon="globe"
                title="Адрес сервера"
                value={d.nativeIos.serverUrl.replace(/^https?:\/\//, '')}
                onClick={openIosServerPrompt}
              />
            </>
          )}
          {d.nativeWin && (
            <>
              <SettingsItem
                icon="install"
                title="Приложение Windows"
                value={d.winHasUpdate ? undefined : `v${d.winVersionName}`}
                badge={d.winHasUpdate ? 'Обновить' : undefined}
                onClick={d.winHasUpdate ? openWindowsUpdate : undefined}
              />
              <SettingsItem
                icon="globe"
                title="Адрес сервера"
                value={d.nativeWin.serverUrl.replace(/^https?:\/\//, '')}
                onClick={openWindowsServerPrompt}
              />
            </>
          )}
          {!d.nativeApp && d.androidBrowser && d.androidLatest?.available && (
            <SettingsItem
              icon="download"
              title="Приложение Android"
              value={fmtMb(d.androidLatest.size_bytes) ?? (d.androidLatest.version_name ? `v${d.androidLatest.version_name}` : 'APK')}
              href={d.androidLatest.download_url ?? '/api/android/apk'}
            />
          )}
          {!d.nativeIos && IOS_BROWSER && d.iosLatest?.available && d.iosLatest.download_url && (
            <SettingsItem
              icon="download"
              title="Приложение iPhone (IPA)"
              value={fmtMb(d.iosLatest.size_bytes) ?? (d.iosLatest.version_name ? `v${d.iosLatest.version_name}` : 'IPA')}
              href={d.iosLatest.download_url}
            />
          )}
          {!d.nativeWin && d.windowsBrowser && d.windowsLatest?.available && (
            <SettingsItem
              icon="download"
              title="Приложение Windows"
              value={fmtMb(d.windowsLatest.size_bytes) ?? (d.windowsLatest.version_name ? `v${d.windowsLatest.version_name}` : 'EXE')}
              href={d.windowsLatest.download_url ?? '/api/windows/HomeMusic-Setup.exe'}
            />
          )}
          {!d.nativeApp && !d.nativeIos && !d.nativeWin && d.canInstall && !d.standalone && (
            <SettingsItem icon="install" title="Установить веб-приложение" onClick={() => void d.install()} />
          )}
          {d.webUpdate.available && (
            <SettingsItem
              icon="refresh"
              title="Обновить веб-приложение"
              badge={d.webUpdate.applying ? 'Обновляем…' : 'Обновить'}
              onClick={() => void applyUpdateNow()}
            />
          )}
        </SettingsGroup>
      )}

      {!hasPlatformControls && desktop && (
        <SettingsGroup title="Горячие клавиши">
          <li className="flex min-h-12 items-center justify-between gap-3 px-4 py-2.5 text-sm">
            <span className="text-fg">Быстрый поиск музыки</span>
            <kbd className="shrink-0 rounded-md border border-line/70 bg-raised px-2 py-0.5 font-mono text-xs font-medium text-muted">
              {typeof navigator !== 'undefined' && /Mac|iPhone|iPad|iPod/i.test(navigator.userAgent) ? '⌘ K' : 'Ctrl + K'}
            </kbd>
          </li>
          <li className="flex min-h-12 items-center justify-between gap-3 px-4 py-2.5 text-sm">
            <span className="text-fg">Настройки и поиск по ним</span>
            <kbd className="shrink-0 rounded-md border border-line/70 bg-raised px-2 py-0.5 font-mono text-xs font-medium text-muted">
              {typeof navigator !== 'undefined' && /Mac|iPhone|iPad|iPod/i.test(navigator.userAgent) ? '⌘ ,' : 'Ctrl + ,'}
            </kbd>
          </li>
        </SettingsGroup>
      )}

      <SettingsGroup title="О приложении">
        <SettingsItem
          icon="changelog"
          title="Что нового в релизах"
          value={`v${version.data?.version ?? WEB_VERSION}`}
          dot={version.fresh}
          to="/whats-new"
        />
      </SettingsGroup>
    </div>
  );
}
