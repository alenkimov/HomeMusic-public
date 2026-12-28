import { AccentPicker } from '../components/Accent';
import { AppIconPicker } from '../components/AppLogo';
import { BackgroundPolicyCard } from '../components/BackgroundPolicyCard';
import { NowPlayingCard } from '../components/NowPlayingCard';
import { PasskeysCard } from '../components/PasskeysCard';
import { openTelegramSetup } from '../lib/telegram';
import { useEffect, useState, type ReactNode } from 'react';
import { useSession } from '../lib/session';
import { effectiveRole, hasAnyPerm, hasPerm, isStaff, ROLE_FULL_LABELS } from '../lib/permissions';
import { imageUrl } from '../lib/img';
import { api } from '../api/client';
import { useDislikes } from '../lib/dislikes';
import { tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { offlineSupported, useKeptLists } from '../lib/offline';
import { BrandIcon } from '../components/BrandIcon';
import { Icon, type IconName } from '../components/Icon';
import { IconButton, PageHeader, Badge, Segmented, cx } from '../components/ui';
import { setDockLyricEnabled, useDockLyricEnabled } from '../components/SeekLine';
import { setForYouStyle, useForYouStyle, type ForYouStyle } from '../components/ForYouTiles';
import { setPlayerCardStyle, usePlayerCardStyle, type PlayerCardStyle } from '../components/PlayerDetails';
import { activeEqLabel, openEqualizer, useEqualizer } from '../lib/equalizer';
import {
  CROSSFADE_STEPS,
  updatePlaybackSettings,
  usePlaybackSettings,
  type CrossfadeSec,
} from '../lib/playbackSettings';
import { useActiveDownloads } from '../lib/activeDownloads';
import { useOfflineBannerState } from '../lib/netNotice';
import { Link, useRoute } from '../lib/router';
import { openAndroidUpdate } from '../lib/androidUpdate';
import { openIosUpdate } from '../lib/iosUpdate';
import { openWindowsUpdate } from '../lib/windowsUpdate';
import { IOS, IOS_BROWSER } from '../lib/listenState';
import { getNativeAndroid, isAndroidBrowser } from '../lib/nativeAndroid';
import { getNativeIos, openIosServerPrompt } from '../lib/nativeIos';
import { getNativeWindows, isWindowsBrowser, openWindowsServerPrompt } from '../lib/nativeWindows';
import { WEB_VERSION, useVersion } from '../lib/version';
import { confirmDialog } from '../lib/ui';

interface InstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>;
}

// beforeinstallprompt fires early, possibly before this page mounts: keep it globally.
let deferredInstall: InstallPromptEvent | null = null;
window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  deferredInstall = e as InstallPromptEvent;
});

export function MorePage() {
  const { me, logout } = useSession();
  const dockLyric = useDockLyricEnabled();
  const forYouStyle = useForYouStyle();
  const playerCardStyle = usePlayerCardStyle();
  const playback = usePlaybackSettings();
  const eq = useEqualizer();
  const section = useRoute().query.get('section');
  const adminOpen = me.is_admin && section === 'admin';
  const settings = section === 'settings';
  const importing = section === 'import';
  const overview = !adminOpen && !settings && !importing;
  const [canInstall, setCanInstall] = useState(!!deferredInstall);
  const downloads = useActiveDownloads();
  const { showOffline } = useOfflineBannerState();
  const canQuality = hasPerm(me, 'manage_files');
  const canTidy = hasPerm(me, 'manage_tidy');
  const canFiles = hasAnyPerm(me, 'manage_files', 'delete_files');
  const staff = isStaff(me);
  const roleLabel = ROLE_FULL_LABELS[effectiveRole(me)];
  // what stands now behind the lines: asked once the menu opens, kept between visits — a line waits for none of it
  const quality = useHubQuery({ queryKey: qk.system.quality(), queryFn: (s) => api.quality(s), enabled: overview && canQuality, keep: 'menu:quality' });
  // what «Наведение порядка» found and waits for an answer: a count draws the eye to it
  const tidy = useHubQuery({ queryKey: qk.tidy.overview(), queryFn: (s) => api.tidy(s), enabled: overview && canTidy, keep: 'menu:tidy' });
  const tidyWaiting = tidy.data?.total ?? 0;
  // the backups, for an admin: a red word when they are not going off the server
  const version = useVersion(); // the number at the bottom, and a dot while a release is not opened yet
  const backup = useHubQuery({ queryKey: qk.system.backup(), queryFn: (s) => api.backup(s), enabled: me.is_admin && adminOpen, keep: 'menu:backup' }).data;
  // what the Hub is built of that is behind (yt-dlp first): a count by «О сервере»
  const behind = useHubQuery({ queryKey: qk.system.updates(), queryFn: (s) => api.updates(s), enabled: me.is_admin && adminOpen, keep: 'menu:updates' }).data?.outdated.length ?? 0;
  // the outside services broken or answering otherwise («Проверка сервисов»)
  const checksWrong = useHubQuery({ queryKey: qk.system.serviceChecks(), queryFn: (s) => api.serviceChecks(s), enabled: me.is_admin && adminOpen, keep: 'menu:checks' }).data?.attention ?? 0;
  const backupWord = !backup ? undefined : !backup.connected ? 'не настроены' : backup.stale || backup.error ? 'не отправляются' : undefined;
  // what waits for the user in «Загрузки»: files to choose, failed ones — a transfer's too
  const review = useHubQuery({ queryKey: qk.downloads.overview(), queryFn: (s) => api.downloadsOverview(s), enabled: overview, keep: 'menu:downloads' }).data?.review ?? 0;
  const telegram = useHubQuery({ queryKey: qk.system.telegram(), queryFn: (s) => api.telegram(s), enabled: settings });
  const kept = useKeptLists().tracks;
  const hiddenCount = useDislikes().length;
  const waiting = (quality.data?.rows ?? []).filter((r) => r.state === 'found').length;
  const weak = quality.data?.weak ?? 0;
  const telegramLabel = telegram.data?.ready ? 'подключён' : telegram.data?.configured ? 'не подключён' : telegram.data ? 'не настроен' : undefined;
  const standalone = window.matchMedia('(display-mode: standalone)').matches;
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
  const iosVersionCode = nativeIos?.getVersionCode?.() ?? nativeIos?.versionCode ?? 0;
  const iosVersionName = nativeIos?.getVersionName?.() ?? nativeIos?.versionName ?? '';
  const winVersionCode = nativeWin?.getVersionCode?.() ?? nativeWin?.versionCode ?? 0;
  const winVersionName = nativeWin?.getVersionName?.() ?? nativeWin?.versionName ?? '';
  const androidHasUpdate = Boolean(
    nativeApp && androidLatest?.available && androidLatest.version_code > nativeVersionCode,
  );
  const iosHasUpdate = Boolean(
    nativeIos && iosLatest?.available && (iosLatest.version_code ?? 0) > iosVersionCode,
  );
  const winHasUpdate = Boolean(
    nativeWin && windowsLatest?.available && (windowsLatest.version_code ?? 0) > winVersionCode,
  );
  const appUpdate = iosHasUpdate
    ? { version: iosLatest?.version_name, open: openIosUpdate }
    : androidHasUpdate
      ? { version: androidLatest?.version_name, open: openAndroidUpdate }
      : winHasUpdate
        ? { version: windowsLatest?.version_name, open: openWindowsUpdate }
        : null;
  const apkSizeLabel = androidLatest?.size_bytes
    ? `${(androidLatest.size_bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} МБ`
    : undefined;
  const ipaSizeLabel = iosLatest?.size_bytes
    ? `${(iosLatest.size_bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} МБ`
    : undefined;
  const winSizeLabel = windowsLatest?.size_bytes
    ? `${(windowsLatest.size_bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} МБ`
    : undefined;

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

  const doLogout = async () => {
    if (await confirmDialog({ title: 'Выйти из аккаунта?', okLabel: 'Выйти' })) await logout();
  };

  if (!overview) {
    return <div className="mx-auto max-w-2xl pb-6">
      <PageHeader title={adminOpen ? 'Администрирование' : importing ? 'Перенести музыку' : 'Настройки'} back="/more" />
      <div className="space-y-6 px-3 sm:px-5">
        {adminOpen ? (
          <Group>
            <Item icon="install" to="/admin/backup" title="Резервные копии" badge={backupWord} badgeTone="warn" />
            <Item icon="chart" to="/admin/outbound" title="Прокси и запросы" />
            <Item icon="check" to="/admin/checks" title="Проверка сервисов" badge={checksWrong ? String(checksWrong) : undefined} badgeTone="warn" />
            <Item icon="help" to="/admin/about" title="О сервере" badge={behind ? String(behind) : undefined} badgeTone="warn" />
          </Group>
        ) : importing ? (
          <Group title="Выберите сервис">
            <Item icon="transfer" brand="yandex" to="/import?from=yandex" title="Я.Музыка" />
            <Item icon="transfer" brand="vk" to="/import?from=vk" title="ВКонтакте" />
            <Item icon="transfer" brand="spotify" to="/import?from=spotify" title="Spotify" />
          </Group>
        ) : <>
          <PasskeysCard />
          <AccentPicker id={me.id} />
          <AppIconPicker id={me.id} />
          <Group title="Интерфейс">
            <li className="flex flex-wrap items-center gap-3 px-2 py-2.5 text-[15px]">
              <span className="grid size-6 shrink-0 place-items-center text-muted">
                <Icon name="sparkle" size={17} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate">Оформление «Для вас»</span>
                <span className="block text-xs text-muted">Плитки со значками или графические обложки</span>
              </span>
              <Segmented<ForYouStyle>
                label="Оформление раздела «Для вас»"
                value={forYouStyle}
                onChange={setForYouStyle}
                options={[
                  { value: 'cards', label: 'Плитки' },
                  { value: 'sleeves', label: 'Обложки' },
                ]}
              />
            </li>
            <li className="px-2 py-2.5 text-[15px]">
              <div className="flex items-center gap-3">
                <span className="grid size-6 shrink-0 place-items-center text-muted">
                  <Icon name="disc" size={17} />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate">Фон карточек в плеере</span>
                  <span className="block text-xs text-muted">Блоки исполнителей, альбома, файла и тегов под обложкой</span>
                </span>
              </div>
              <div className="pl-9 pt-2">
                <Segmented<PlayerCardStyle>
                  label="Фон карточек в плеере"
                  value={playerCardStyle}
                  onChange={setPlayerCardStyle}
                  options={[
                    { value: 'solid', label: 'Глухой' },
                    { value: 'liquid', label: 'iOS Liquid Glass' },
                    { value: 'smoked', label: 'Тёмное стекло' },
                    { value: 'unified', label: 'Единая панель' },
                  ]}
                />
              </div>
            </li>
            <li>
              <button
                type="button"
                role="switch"
                aria-checked={dockLyric}
                onClick={() => setDockLyricEnabled(!dockLyric)}
                className="flex w-full items-center gap-3 rounded-lg px-2 py-2.5 text-left text-[15px] transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11]"
              >
                <span className="grid size-6 shrink-0 place-items-center text-muted">
                  <Icon name="lyrics" size={17} />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate">Слово караоке над полосой</span>
                  <span className="block text-xs text-muted">Текущее слово над полосой перемотки в плеере на ПК</span>
                </span>
                <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', dockLyric ? 'bg-accent' : 'bg-fg/20')}>
                  <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', dockLyric ? 'left-[18px]' : 'left-0.5')} />
                </span>
              </button>
            </li>
          </Group>
          <Group title="Воспроизведение">
            {!IOS_BROWSER && (
              <li>
                <button
                  type="button"
                  role="switch"
                  aria-checked={playback.normalizeLoudness}
                  onClick={() => updatePlaybackSettings({ normalizeLoudness: !playback.normalizeLoudness })}
                  className="flex w-full items-center gap-3 rounded-lg px-2 py-2.5 text-left text-[15px] transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11]"
                >
                  <span className="grid size-6 shrink-0 place-items-center text-muted">
                    <Icon name="volume" size={17} />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">Выравнивание громкости</span>
                    <span className="block text-xs text-muted">Единый уровень −14 LUFS без перегруза по пикам</span>
                  </span>
                  <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', playback.normalizeLoudness ? 'bg-accent' : 'bg-fg/20')}>
                    <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', playback.normalizeLoudness ? 'left-[18px]' : 'left-0.5')} />
                  </span>
                </button>
              </li>
            )}
            <li>
              <button
                type="button"
                role="switch"
                aria-checked={playback.smartTransitions}
                onClick={() => updatePlaybackSettings({ smartTransitions: !playback.smartTransitions })}
                className="flex w-full items-center gap-3 rounded-lg px-2 py-2.5 text-left text-[15px] transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11]"
              >
                <span className="grid size-6 shrink-0 place-items-center text-muted">
                  <Icon name="sparkle" size={17} />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate">Умные переходы</span>
                  <span className="block text-xs text-muted">Пропуск тишины в начале и конце; внутри альбома паузы сохраняются</span>
                </span>
                <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', playback.smartTransitions ? 'bg-accent' : 'bg-fg/20')}>
                  <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', playback.smartTransitions ? 'left-[18px]' : 'left-0.5')} />
                </span>
              </button>
            </li>
            {!IOS_BROWSER && (
              <li className="flex flex-wrap items-center gap-3 px-2 py-2.5 text-[15px]">
                <span className="grid size-6 shrink-0 place-items-center text-muted">
                  <Icon name="shuffle" size={17} />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate">Плавный переход</span>
                  <span className="block text-xs text-muted">Наложение треков между собой (Crossfade)</span>
                </span>
                <Segmented
                  label="Длительность плавного перехода"
                  value={String(playback.crossfadeSec)}
                  onChange={(v) => updatePlaybackSettings({ crossfadeSec: Number(v) as CrossfadeSec })}
                  options={CROSSFADE_STEPS.map((sec) => ({
                    value: String(sec),
                    label: sec === 0 ? 'Выкл' : `${sec} с`,
                  }))}
                />
              </li>
            )}
            {!IOS && (
              <Item
                icon="sliders"
                title="Эквалайзер"
                value={activeEqLabel(eq)}
                onClick={openEqualizer}
              />
            )}
          </Group>
          {me.is_admin && <BackgroundPolicyCard />}
          <Group title="Подключения">
            <Item icon="link" to="/integrations" title="Сторонние сервисы" />
            {me.is_admin && <Item icon="lyrics" to="/lyrics-sources" title="Тексты и перевод" />}
            <Item icon="send" brand="telegram" title="Бот Telegram" value={telegramLabel} onClick={() => openTelegramSetup()} />
          </Group>
          <NowPlayingCard />
          {me.public_music_url && (
            <Group title="Сервер">
              <Item icon="external" brand="navidrome" href={me.public_music_url} title="Navidrome" />
            </Group>
          )}
          {(nativeApp || nativeIos || nativeWin || (androidBrowser && androidLatest?.available) || (IOS_BROWSER && iosLatest?.available) || (windowsBrowser && windowsLatest?.available) || (canInstall && !standalone)) && (
            <Group title="Это устройство">
              {nativeApp && (
                <>
                  <Item
                    icon="install"
                    title="Приложение Android"
                    value={androidHasUpdate ? undefined : `v${nativeVersionName}`}
                    badge={androidHasUpdate ? 'Обновить' : undefined}
                    onClick={androidHasUpdate ? openAndroidUpdate : undefined}
                  />
                  <Item
                    icon="sliders"
                    title="Работа в фоне (батарея)"
                    value="Настройки"
                    onClick={() => nativeApp.openBatterySettings()}
                  />
                </>
              )}
              {nativeIos && (
                <>
                  <Item
                    icon="install"
                    title="Приложение iPhone"
                    value={iosHasUpdate ? undefined : `v${iosVersionName}`}
                    badge={iosHasUpdate ? 'Обновить' : undefined}
                    onClick={iosLatest?.available ? openIosUpdate : undefined}
                  />
                  <Item
                    icon="link"
                    title="Адрес сервера"
                    value={nativeIos.serverUrl.replace(/^https?:\/\//, '')}
                    onClick={openIosServerPrompt}
                  />
                </>
              )}
              {nativeWin && (
                <>
                  <Item
                    icon="install"
                    title="Приложение Windows"
                    value={winHasUpdate ? undefined : `v${winVersionName}`}
                    badge={winHasUpdate ? 'Обновить' : undefined}
                    onClick={winHasUpdate ? openWindowsUpdate : undefined}
                  />
                  <Item
                    icon="link"
                    title="Адрес сервера"
                    value={nativeWin.serverUrl.replace(/^https?:\/\//, '')}
                    onClick={openWindowsServerPrompt}
                  />
                </>
              )}
              {!nativeApp && androidBrowser && androidLatest?.available && (
                <Item
                  icon="download"
                  title="Приложение Android"
                  value={apkSizeLabel ?? (androidLatest.version_name ? `v${androidLatest.version_name}` : 'APK')}
                  href={androidLatest.download_url ?? '/api/android/apk'}
                />
              )}
              {!nativeIos && IOS_BROWSER && iosLatest?.available && iosLatest.download_url && (
                <Item
                  icon="download"
                  title="Приложение iPhone (IPA)"
                  value={ipaSizeLabel ?? (iosLatest.version_name ? `v${iosLatest.version_name}` : 'IPA')}
                  href={iosLatest.download_url}
                />
              )}
              {!nativeWin && windowsBrowser && windowsLatest?.available && (
                <Item
                  icon="download"
                  title="Приложение Windows"
                  value={winSizeLabel ?? (windowsLatest.version_name ? `v${windowsLatest.version_name}` : 'EXE')}
                  href={windowsLatest.download_url ?? '/api/windows/HomeMusic-Setup.exe'}
                />
              )}
              {!nativeApp && !nativeIos && !nativeWin && canInstall && !standalone && (
                <Item icon="install" title="Установить веб-приложение" onClick={install} />
              )}
            </Group>
          )}
        </>}
      </div>
    </div>;
  }

  return (
    <div className="hm-collection pb-6 pt-safe">
      <h1 className="hm-page-title flex min-h-16 items-center @[44rem]:min-h-20">Меню</h1>
      {showOffline && (
        <Link
          to="/offline"
          role="status"
          className="mb-4 flex items-center gap-3 rounded-xl border border-info/25 bg-info/10 px-3.5 py-2.5 text-sm text-fg transition-colors hover:bg-info/15 active:bg-info/20"
        >
          <Icon name="wifiOff" size={18} className="shrink-0 text-info" />
          <span className="min-w-0 flex-1 truncate font-medium">Без сети · доступны скачанные треки</span>
          <Icon name="chevron" size={16} className="shrink-0 text-info/75" />
        </Link>
      )}
      {appUpdate && (
        <button
          type="button"
          onClick={appUpdate.open}
          className="mb-4 flex min-h-11 w-full items-center gap-3 rounded-xl border border-accent/30 bg-accent/12 px-3.5 py-2.5 text-left text-sm text-fg transition-colors hover:bg-accent/18 active:bg-accent/24"
        >
          <Icon name="install" size={18} className="shrink-0 text-accent" />
          <span className="min-w-0 flex-1 truncate font-medium">
            {appUpdate.version ? `Доступно обновление приложения · v${appUpdate.version}` : 'Доступно обновление приложения'}
          </span>
          <Icon name="chevron" size={16} className="shrink-0 text-accent/80" />
        </button>
      )}
      <div className="grid items-start gap-(--section-gap) @[46rem]:grid-cols-2 @[46rem]:gap-x-10">
        <div className="min-w-0 space-y-5">
          <Group>
            <li className="flex min-h-[4.25rem] items-center gap-2 rounded-xl pr-2 transition-colors hover:bg-fg/[0.05]">
              <Link to="/user/me" className="flex min-w-0 flex-1 items-center gap-3.5 py-2 pl-3.5">
                {me.avatar_url ? (
                  <img src={imageUrl(me.avatar_url)} alt="" className="h-11 w-11 shrink-0 rounded-full object-cover" />
                ) : (
                  <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-accent/15 text-lg font-bold uppercase text-accent">
                    {me.username.slice(0, 1)}
                  </span>
                )}
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-2">
                    <span className="truncate font-semibold">{me.username}</span>
                    {effectiveRole(me) !== 'user' && (
                      <Badge solid={me.is_admin} tone="accent">{effectiveRole(me) === 'admin' ? 'Админ' : 'Модер'}</Badge>
                    )}
                  </span>
                  <span className="block truncate text-[13px] text-muted">
                    {[roleLabel, me.email].filter(Boolean).join(' · ')} · профиль и статистика
                  </span>
                </span>
              </Link>
              <IconButton icon="logout" size={20} label="Выйти из аккаунта" onClick={doLogout} className="text-muted hover:text-danger" />
            </li>
          </Group>
          <Group title="Моя музыка">
            <Item icon="history" to="/history" title="История" />
            <Item icon="download" to="/downloads" title="Загрузки" value={downloads > 0 ? `качается ${downloads > 99 ? '99+' : downloads}` : undefined} badge={review ? (review > 999 ? '999+' : String(review)) : undefined} badgeTone="warn" />
            <Item icon="upload" to="/upload" title="Загрузить файлы" />
            <Item icon="user" to="/taste" title="Мои исполнители" />
            {me.artist_map && <Item icon="wave" to="/map" title="Карта похожих" />}
            {offlineSupported() && <Item icon="download" to="/offline" title="Офлайн" value={kept ? tracksWord(kept) : undefined} />}
            <Item icon="ban" to="/hidden" title="Скрытое" value={hiddenCount ? String(hiddenCount) : undefined} />
          </Group>
        </div>
        <div className="min-w-0 space-y-5">
          <Group title="Сообщество">
            <Item icon="user" to="/users" title="Люди" />
            <Item icon="nodes" to="/community/map" title="Карта вкусов" />
          </Group>
          <Group title="Каталог библиотеки">
            <Item icon="disc" to="/lib/albums" title="Все альбомы" />
            <Item icon="user" to="/artists" title="Все исполнители" />
            {!canFiles && <Item icon="folder" to="/files" title="Мои файлы" />}
          </Group>
          {staff && (canTidy || canQuality || canFiles) && (
            <Group title="Модерация">
              {canTidy && <Item icon="sparkle" to="/tidy" title="Наведение порядка и жалобы" badge={tidyWaiting ? (tidyWaiting > 99 ? '99+' : String(tidyWaiting)) : undefined} />}
              {canQuality && <Item icon="sliders" to="/quality" title="Качество звука" value={waiting ? `ждут решения: ${waiting}` : weak ? `слабых: ${weak}` : undefined} />}
              {canFiles && <Item icon="folder" to="/files" title="Все файлы и корзина" />}
            </Group>
          )}
          <Group title="Управление">
            <Item icon="sliders" to="/more?section=settings" title="Настройки" value={appUpdate ? 'Есть обновление' : undefined} />
            <Item icon="transfer" to="/more?section=import" title="Перенести музыку" />
            {me.is_admin && <Item icon="menu" to="/more?section=admin" title="Администрирование" />}
          </Group>
        </div>
      </div>

      <p className="px-6 pt-6 text-center text-xs text-dim">
        <Link to="/whats-new" className="inline-flex items-center gap-1.5 transition-[color,opacity] duration-150 hover:text-fg active:opacity-75">
          HomeMusic {version.data?.version ?? WEB_VERSION} · <span className="text-accent">Что нового</span>
          {version.fresh && <span className="size-2 rounded-full bg-accent" aria-label="есть новое" />}
        </Link>
      </p>
    </div>
  );
}

function Group({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <section>
      {title && <h2 className="px-2 pb-1 text-[17px] font-semibold tracking-tight">{title}</h2>}
      <ul className="space-y-0.5">{children}</ul>
    </section>
  );
}

/** A line of the menu: a mark, a name, then — at the right — what stands now (`value`: a count, a word) and the way
 * in. One line of text: what the place is for is said by the place itself. The rule between two lines starts where
 * the names do, not at the card's edge. */
function Item({
  icon,
  title,
  value,
  badge,
  badgeTone = 'accent',
  to,
  href,
  onClick,
  brand,
}: {
  /** the mark of a music service instead of the icon (components/BrandIcon) */
  brand?: string;
  /** the colour of the line's mark (a class of the background; grey without one) */
  icon: IconName;
  title: string;
  value?: string;
  /** a count that asks to be looked at: a green pill (yellow: things that wait for the user's decision) */
  badge?: string;
  badgeTone?: 'accent' | 'warn';
  to?: string;
  href?: string;
  onClick?: () => void;
}) {
  const inner = (
    <>
      <span className="grid size-6 shrink-0 place-items-center text-muted">
        {brand ? <BrandIcon service={brand} size={19} /> : <Icon name={icon} size={17} />}
      </span>
      <span className="flex min-h-12 min-w-0 flex-1 items-center gap-2">
        <span className="min-w-0 flex-1 truncate">{title}</span>
        {value && <span className="max-w-[42%] shrink-0 truncate text-[13px] text-muted">{value}</span>}
        {badge && <Badge solid size="md" tone={badgeTone}>{badge}</Badge>}
        <Icon name={href ? 'external' : 'chevron'} size={16} className="shrink-0 text-dim" />
      </span>
    </>
  );
  const cls = 'flex w-full items-center gap-3 rounded-lg px-2 text-left text-[15px] transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11]';
  return (
    <li className="group/item">
      {to ? (
        <Link to={to} className={cls}>
          {inner}
        </Link>
      ) : href ? (
        <a href={href} target="_blank" rel="noopener noreferrer" className={cls}>
          {inner}
        </a>
      ) : (
        <button type="button" onClick={onClick} className={cls}>
          {inner}
        </button>
      )}
    </li>
  );
}
