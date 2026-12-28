import { APP_ICONS, getAppIconSpec, setAppIcon, useAppIcon, type AppIconId } from '../lib/appIcon';

const joinClass = (...xs: Array<string | false | null | undefined>) => xs.filter(Boolean).join(' ');

export function AppLogoMark({
  size = 26,
  iconId,
  className,
}: {
  size?: number;
  iconId?: AppIconId;
  className?: string;
}) {
  const activeIcon = useAppIcon();
  const spec = getAppIconSpec(iconId ?? activeIcon);
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 256 256"
      aria-hidden="true"
      className={joinClass('shrink-0 text-accent', className)}
    >
      <path
        fill="currentColor"
        fillRule={spec.evenOdd ? 'evenodd' : undefined}
        d={spec.path}
      />
    </svg>
  );
}

export function AppLogoTile({
  size = 56,
  iconId,
  className,
}: {
  size?: number;
  iconId?: AppIconId;
  className?: string;
}) {
  const activeIcon = useAppIcon();
  const spec = getAppIconSpec(iconId ?? activeIcon);
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 256 256"
      aria-hidden="true"
      className={joinClass('shrink-0 text-accent', className)}
    >
      <rect
        x="2"
        y="2"
        width="252"
        height="252"
        rx="56"
        fill="#131316"
        stroke="currentColor"
        strokeOpacity="0.24"
        strokeWidth="4"
      />
      <g transform="translate(40.96 40.96) scale(0.68)">
        <path
          fill="currentColor"
          fillRule={spec.evenOdd ? 'evenodd' : undefined}
          d={spec.path}
        />
      </g>
    </svg>
  );
}

export function AppIconPicker() {
  const current = useAppIcon();
  return (
    <fieldset>
      <legend className="mb-2 font-semibold">Иконка приложения</legend>
      <div className="grid grid-cols-3 gap-2 sm:grid-cols-5">
        {APP_ICONS.map((item) => {
          const active = item.id === current;
          return (
            <button
              key={item.id}
              type="button"
              aria-pressed={active}
              title={`${item.label} — ${item.subtitle}`}
              onClick={() => setAppIcon(item.id)}
              className={joinClass(
                'flex flex-col items-center gap-1.5 rounded-xl border p-2.5 transition-colors',
                active ? 'border-accent bg-accent/10' : 'border-line/70 bg-surface hover:bg-raised',
              )}
            >
              <AppLogoTile iconId={item.id} size={44} />
              <span className="text-xs font-semibold text-fg">{item.label}</span>
            </button>
          );
        })}
      </div>
    </fieldset>
  );
}
