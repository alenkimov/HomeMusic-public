import { api } from '../api/client';
import { Link, useRoute } from '../lib/router';
import { useActiveDownloads } from '../lib/activeDownloads';
import {
  LIBRARY_CYCLE_ORDER,
  cycleLibraryFilterOnTabTap,
  libraryFilterTabMeta,
  useLibraryFilter,
  type LibraryFilter,
} from '../lib/libraryFilterStore';
import { primeMobileSearchFocus } from '../lib/mobileSearch';
import { getNativeAndroid } from '../lib/nativeAndroid';
import { isIosUpdateAvailable } from '../lib/iosUpdate';
import { getNativeIos } from '../lib/nativeIos';
import { useOfflineBannerState } from '../lib/netNotice';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useUpdateState } from '../lib/update';
import { useVersion } from '../lib/version';
import { Icon, type IconName } from './Icon';
import { cx } from './ui';

/** «Поиск» was tapped while it is open: `pages/Search.tsx` puts the cursor into its field. */
export const FOCUS_SEARCH = 'hm:focus-search';

export type Tab = 'home' | 'search' | 'downloads' | 'library' | 'more';

/** The tabs of a phone: what is listened to — «Главная»,
 * «Поиск», «Библиотека» — and «Настройки» with everything else (the downloads among it: the number of
 * downloads under way stands on «Настройки»). */
const TABS: Array<{ id: Tab; to: string; label: string; icon: IconName }> = [
  { id: 'home', to: '/home', label: 'Главная', icon: 'home' },
  { id: 'search', to: '/search', label: 'Поиск', icon: 'search' },
  { id: 'library', to: '/library', label: 'Библиотека', icon: 'library' },
  { id: 'more', to: '/settings', label: 'Настройки', icon: 'settings' },
];

/** The tab a route's own tab shows under: the downloads live in «Настройки». */
const shownTab = (t: Tab | null): Tab | null => (t && !TABS.some((x) => x.id === t) ? 'more' : t);

export function shouldFocusSearchOnTabTap(tabId: Tab, isAlreadyActive: boolean, target: string): boolean {
  return tabId === 'search' && isAlreadyActive && (target === '/search' || target.startsWith('/search?'));
}

export function resolveMoreTabAppearance(showOffline: boolean, hasAnyUpdate: boolean): { icon: IconName; dotTone?: 'info' | 'accent' } {
  if (showOffline) return { icon: 'settings', dotTone: 'info' };
  if (hasAnyUpdate) return { icon: 'settings', dotTone: 'accent' };
  return { icon: 'settings' };
}

export function resolveLibraryTabAppearance(
  onLibraryPage: boolean,
  filter: LibraryFilter,
): { label: string; icon: IconName; showCycleDots: boolean } {
  if (!onLibraryPage || filter === 'all') {
    return { label: 'Библиотека', icon: 'library', showCycleDots: false };
  }
  const meta = libraryFilterTabMeta(filter);
  return { label: meta.label, icon: meta.icon, showCycleDots: true };
}

export function TabBar({ active: routeTab, last }: { active: Tab | null; last: Partial<Record<Tab, string>> }) {
  const route = useRoute();
  const libraryFilter = useLibraryFilter();
  const onLibraryPage = route.path === '/library';
  const libraryLook = resolveLibraryTabAppearance(onLibraryPage, libraryFilter);
  const activeDownloads = useActiveDownloads();
  const fresh = useVersion().fresh; // a release not opened yet: a dot on «Настройки»
  const { showOffline } = useOfflineBannerState();
  const webUpdate = useUpdateState();
  const nativeAndroid = getNativeAndroid();
  const nativeIos = getNativeIos();
  const androidLatest = useHubQuery({
    queryKey: qk.system.androidLatest(),
    queryFn: (s) => api.androidLatest(s),
    enabled: nativeAndroid !== null,
    keep: 'menu:android',
  }).data;
  const iosLatest = useHubQuery({
    queryKey: qk.system.iosLatest(),
    queryFn: (s) => api.iosLatest(s),
    enabled: nativeIos !== null,
    keep: 'menu:ios',
  }).data;
  const androidCode = nativeAndroid?.getVersionCode() ?? 0;
  const hasAppUpdate = Boolean(
    (nativeAndroid && androidLatest?.available && androidLatest.version_code > androidCode)
    || isIosUpdateAvailable(nativeIos, iosLatest),
  );
  const hasAnyUpdate = hasAppUpdate || Boolean(webUpdate.available);
  const moreLook = resolveMoreTabAppearance(showOffline, hasAnyUpdate);
  const active = shownTab(routeTab);

  return (
    <nav className="pb-safe fixed inset-x-0 bottom-0 z-30" aria-label="Разделы">
      {/* no plate under the tabs: the page fades into the background behind them and the small player */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 bottom-0 -z-10 h-[calc(var(--tabbar-h)+var(--player-h,0px)+env(safe-area-inset-bottom)+72px)] bg-[linear-gradient(to_top,var(--color-bg)_0%,var(--color-bg)_38%,rgb(11_11_12/0.82)_58%,rgb(11_11_12/0.38)_80%,transparent_100%)]"
      />
      <ul className="mx-auto flex max-w-(--app-w)">
        {TABS.map((t) => {
          const on = active === t.id;
          const target = on ? t.to : (last[t.id] ?? t.to);
          const focusSearch = shouldFocusSearchOnTabTap(t.id, on, target);
          const repeatLibraryTap = t.id === 'library' && on && onLibraryPage;
          const tabIcon = t.id === 'more' ? moreLook.icon : t.id === 'library' ? libraryLook.icon : t.icon;
          const tabLabel = t.id === 'library' ? libraryLook.label : t.label;
          return (
            <li key={t.id} className="flex-1">
              <Link
                to={target}
                aria-current={on ? 'page' : undefined}
                onClick={
                  focusSearch
                    ? () => {
                        primeMobileSearchFocus();
                        window.dispatchEvent(new Event(FOCUS_SEARCH));
                      }
                    : repeatLibraryTap
                      ? (e) => {
                          e.preventDefault();
                          if (typeof window !== 'undefined' && window.scrollY > 24) {
                            window.scrollTo({ top: 0, behavior: 'smooth' });
                          } else {
                            cycleLibraryFilterOnTabTap();
                          }
                        }
                      : undefined
                }
                className={cx('relative flex h-(--tabbar-h) flex-col items-center justify-center gap-1 text-[11px] transition-[color,transform,opacity] duration-150 active:scale-95 active:opacity-80', on ? 'text-fg' : 'text-muted hover:text-fg')}
              >
                <span className="relative">
                  <Icon
                    name={tabIcon}
                    size={24}
                    stroke={on ? 2.4 : 2}
                  />
                  {t.id === 'more' && activeDownloads > 0 && (
                    <span className="absolute -right-2.5 -top-1.5 min-w-4 rounded-full bg-accent px-1 text-center text-[10px] font-bold leading-4 text-on-accent">
                      {activeDownloads > 99 ? '99+' : activeDownloads}
                    </span>
                  )}
                  {t.id === 'more' && !activeDownloads && (moreLook.dotTone || fresh) && (
                    <span
                      className={cx('absolute -right-1 -top-0.5 size-2 rounded-full', moreLook.dotTone === 'info' ? 'bg-info' : 'bg-accent')}
                      aria-label={showOffline ? 'Без сети' : hasAnyUpdate ? 'Доступно обновление' : 'Что нового'}
                    />
                  )}
                </span>
                <span className={cx(on && 'font-semibold')}>{tabLabel}</span>
                {t.id === 'library' && libraryLook.showCycleDots && (
                  <span className="absolute bottom-1 flex items-center gap-1" aria-hidden="true">
                    {LIBRARY_CYCLE_ORDER.map((step) => (
                      <span
                        key={step}
                        className={cx('size-1 rounded-full transition-colors', step === libraryFilter ? 'bg-accent' : 'bg-fg/25')}
                      />
                    ))}
                  </span>
                )}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
