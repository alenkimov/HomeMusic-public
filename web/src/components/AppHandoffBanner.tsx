import { confirmAppHandoff, dismissAppHandoff, useAppHandoff } from '../lib/appHandoff';
import { AppLogoTile } from './AppLogo';
import { Icon } from './Icon';
import { cx } from './ui';

export type AppHandoffBannerVariant = 'login' | 'mobile' | 'desktop';

export function AppHandoffBanner({
  variant = 'mobile',
  hideDock = false,
}: {
  variant?: AppHandoffBannerVariant;
  hideDock?: boolean;
}) {
  const handoff = useAppHandoff();
  if (!handoff) return null;

  const positionClass =
    variant === 'desktop'
      ? 'fixed right-4 bottom-[calc(var(--player-h,90px)+12px)] z-[35] w-[min(24rem,calc(100vw-2rem))]'
      : variant === 'login' || hideDock
        ? 'fixed inset-x-3 bottom-[max(12px,env(safe-area-inset-bottom))] z-[35] mx-auto max-w-md'
        : 'fixed inset-x-3 bottom-[calc(var(--tabbar-h)+var(--player-h,0px)+8px+env(safe-area-inset-bottom))] z-[35] mx-auto max-w-md';

  return (
    <aside
      aria-label="Открытие в приложении HomeMusic"
      className={cx(
        positionClass,
        'anim-up rounded-2xl border border-line bg-raised/95 px-3 py-2 shadow-2xl backdrop-blur-md',
      )}
    >
      <div className="flex items-center gap-2.5">
        <AppLogoTile size={36} />
        <div className="min-w-0 flex-1">
          <p className="truncate text-[13.5px] font-bold leading-tight text-fg">
            Открыть в приложении HomeMusic
          </p>
          <p className="truncate text-[12px] leading-tight text-muted">
            Сразу в плеере без входа через браузер
          </p>
        </div>
        <a
          href={handoff.appUrl}
          onClick={() => confirmAppHandoff()}
          className="inline-flex min-h-11 shrink-0 items-center justify-center rounded-full bg-accent px-4 text-sm font-semibold text-on-accent transition-[filter,transform] duration-150 hover:brightness-[1.08] active:scale-[0.975]"
        >
          Открыть
        </a>
        <button
          type="button"
          aria-label="Остаться в браузере"
          title="Остаться в браузере"
          onClick={() => dismissAppHandoff(true)}
          className="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-full text-muted transition-[color,transform,background-color] duration-150 hover:bg-fg/10 hover:text-fg active:scale-[0.92]"
        >
          <Icon name="x" size={18} />
        </button>
      </div>
    </aside>
  );
}
