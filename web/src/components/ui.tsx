import { useEffect, useId, useRef, useState, type ButtonHTMLAttributes, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type ReactNode, type Ref } from 'react';
import { createPortal } from 'react-dom';
import { directImageFallback, imageUrl } from '../lib/img';
import { useKeptImage } from '../lib/deviceFiles';
import { useDeferUncachedCover, useIsFastScrolling } from '../lib/scrollVelocity';
import { hubReachable, useHubReachEpoch } from '../lib/reach';
import { goBack } from '../lib/router';
import { downloadStatusLabel, percent } from '../lib/format';
import { useBackDismiss } from '../lib/backDismiss';
import { useSheetSwipeDismiss } from '../lib/topPull';
import { Icon, type IconName } from './Icon';
import { ServiceText } from './ServiceBadge';

const cx = (...xs: Array<string | false | null | undefined>) => xs.filter(Boolean).join(' ');
export { cx };

// --- buttons --------------------------------------------------------------------------------------

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'danger-solid' | 'outline';

const VARIANTS: Record<Variant, string> = {
  primary: 'bg-accent text-on-accent hover:brightness-[1.08] font-semibold disabled:bg-raised disabled:text-dim disabled:opacity-100',
  secondary: 'border border-line/70 bg-raised text-fg hover:bg-hover',
  ghost: 'text-fg hover:bg-fg/[0.08]',
  danger: 'bg-danger/15 text-danger border border-danger/30 hover:bg-danger/25 hover:border-danger/50',
  'danger-solid': 'bg-danger-solid text-white hover:brightness-110 font-semibold',
  // the light buttons of a page's head (an artist's «Подписаться», «Все треки»)
  outline: 'border border-fg/35 text-fg font-semibold hover:border-fg/75 hover:bg-fg/[0.06]',
};

/** A link drawn as a `Button`: the same look (`variant`, `small`), for what leads somewhere rather than does. */
export function buttonClass(variant: Variant = 'secondary', small = false, className?: string): string {
  return cx(
    'inline-flex select-none items-center justify-center gap-2 rounded-xl transition-[background-color,border-color,color,transform,opacity,filter] duration-150 active:scale-[0.98]',
    small
      ? 'min-h-8.5 px-3 text-[13px] pointer-coarse:min-h-10'
      : 'min-h-10 px-4 text-sm pointer-coarse:min-h-11',
    VARIANTS[variant],
    className,
  );
}

/** Shared interactive look for frameless icon controls (IconButton, icon Links, custom icon toggles):
 * no circular hover backdrop — clean brighten + 1.08× scale on hover, tactile 0.92× press. */
export function iconButtonClass(className?: string): string {
  return cx(
    'inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-fg transition-[color,transform,opacity,filter] duration-150 hover:scale-[1.08] hover:brightness-110 focus-visible:bg-fg/10 active:scale-[0.92] disabled:pointer-events-none disabled:opacity-40',
    className,
  );
}

/** Shared interactive look for circular primary Play/Pause CTAs (`accent` green or `solid` white in player). */
export function playButtonClass(tone: 'accent' | 'solid' = 'accent', className?: string): string {
  return cx(
    'inline-flex shrink-0 items-center justify-center rounded-full transition-[transform,background-color,filter,opacity] duration-150 hover:scale-105 active:scale-95 disabled:pointer-events-none disabled:opacity-40',
    tone === 'accent' ? 'bg-accent text-on-accent hover:brightness-[1.08]' : 'bg-fg text-bg hover:bg-white',
    className,
  );
}

type BtnProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: Variant;
  icon?: IconName;
  busy?: boolean;
  small?: boolean;
  block?: boolean;
};

export function Button({ variant = 'secondary', icon, busy, small, block, className, children, disabled, ...rest }: BtnProps) {
  return (
    <button
      type="button"
      className={buttonClass(variant, small, cx('disabled:opacity-50 disabled:pointer-events-none', block && 'w-full', className))}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      {...rest}
    >
      {busy ? <Spinner size={small ? 16 : 18} /> : icon ? <Icon name={icon} size={small ? 18 : 20} /> : null}
      {children}
    </button>
  );
}

type IconBtnProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  ref?: Ref<HTMLButtonElement>;
  icon: IconName;
  label: string;
  busy?: boolean;
  size?: number;
  filled?: boolean;
};

export function IconButton({ ref, icon, label, busy, size = 22, filled, className, disabled, ...rest }: IconBtnProps) {
  return (
    <button
      ref={ref}
      type="button"
      aria-label={label}
      title={label}
      className={iconButtonClass(className)}
      disabled={disabled || busy}
      {...rest}
    >
      {busy ? <Spinner size={18} /> : <Icon name={icon} size={size} filled={filled} />}
    </button>
  );
}

export function Spinner({ size = 20, className }: { size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" className={cx('animate-spin', className)} aria-hidden="true">
      <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" strokeOpacity="0.25" strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  );
}

// --- states ---------------------------------------------------------------------------------------

export function Loading({ text = 'Загрузка…' }: { text?: ReactNode }) {
  return (
    <div className="flex items-center justify-center gap-3 py-16 text-muted" role="status">
      <Spinner />
      <span>{text}</span>
    </div>
  );
}

const OFFLINE_TEXT_RE = /нет связи|офлайн|интернет|ошибка сети|не отвечает|Failed to fetch|NetworkError|Load failed/i;

export function ErrorState({ text, onRetry }: { text: string; onRetry?: () => void }) {
  useHubReachEpoch();
  const offline = (typeof navigator !== 'undefined' && navigator.onLine === false) || !hubReachable() || OFFLINE_TEXT_RE.test(text);
  const currentHash = typeof window !== 'undefined' ? (window.location.hash.replace(/^#/, '').split('?')[0] || '/home') : '/home';
  const canGoBack = currentHash !== '/home' && currentHash !== '/';
  return (
    <div className="flex flex-col items-center gap-3.5 px-6 py-14 text-center" role={offline ? 'status' : 'alert'}>
      {offline ? (
        <div className="flex h-14 w-14 items-center justify-center rounded-full bg-surface text-muted">
          <Icon name="radio" size={26} />
        </div>
      ) : (
        <Icon name="alert" size={36} className="text-danger" />
      )}
      {offline && <p className="font-semibold text-fg">Нет связи с сервером</p>}
      <p className="select-text max-w-sm text-sm text-muted [overflow-wrap:anywhere]">
        {offline && /Failed to fetch|NetworkError|Load failed/i.test(text)
          ? 'Эта страница ещё не сохранена на устройстве — она откроется, когда появится интернет.'
          : <ServiceText text={text} />}
      </p>
      {(canGoBack || onRetry) && (
        <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
          {canGoBack && (
            <Button small variant={offline ? 'primary' : 'secondary'} icon="back" onClick={() => goBack('/home')}>
              Вернуться назад
            </Button>
          )}
          {onRetry && (
            <Button small icon="refresh" onClick={onRetry}>
              Повторить
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

export function Empty({ icon = 'note', title, text, children }: { icon?: IconName; title: string; text?: ReactNode; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-3 px-6 py-14 text-center">
      <div className="flex h-16 w-16 items-center justify-center rounded-full bg-surface text-dim">
        <Icon name={icon} size={30} />
      </div>
      <p className="max-w-full font-semibold [overflow-wrap:anywhere]">{title}</p>
      {text && <p className="max-w-xs text-sm text-muted [overflow-wrap:anywhere]">{text}</p>}
      {children}
    </div>
  );
}

export function SkeletonRows({ n = 6 }: { n?: number }) {
  return (
    <div className="space-y-3 px-4 py-2" aria-hidden="true">
      {Array.from({ length: n }, (_, i) => (
        <div key={i} className="flex items-center gap-3">
          <div className="skeleton h-12 w-12 rounded-md" />
          <div className="flex-1 space-y-2">
            <div className="skeleton h-3.5 w-3/5 rounded" />
            <div className="skeleton h-3 w-2/5 rounded" />
          </div>
        </div>
      ))}
    </div>
  );
}

export function HeroSkeleton({ round, banner, rows = 8 }: { round?: boolean; banner?: boolean; rows?: number }) {
  return (
    <div role="status" aria-label="Загрузка" aria-busy="true" className="@container hm-delayed-skeleton">
      <div aria-hidden="true">
        {round ? (
          banner ? (
            <div className="hm-artist-placeholder skeleton" />
          ) : (
            <div className="hm-artist flex items-center gap-5 px-4 pb-4 pt-2 lg:px-6">
              <div className="hm-portrait skeleton shrink-0 rounded-full" />
              <div className="min-w-0 flex-1 space-y-3">
                <div className="skeleton h-3.5 w-20 rounded" />
                <div className="hm-artist-name skeleton h-[0.95em] w-2/3 max-w-md rounded-lg" />
                <div className="skeleton h-3.5 w-1/3 max-w-xs rounded" />
              </div>
            </div>
          )
        ) : (
          <div className="hm-record">
            <div className="hm-record-art skeleton" />
            <div className="hm-record-copy space-y-3">
              <div className="skeleton h-4 w-1/4 rounded" />
              <div className="hm-record-name skeleton h-[1em] w-3/4 rounded" />
              <div className="skeleton h-4 w-1/2 rounded" />
            </div>
            <div className="hm-record-actions"><div className="skeleton size-12 rounded-full" /></div>
          </div>
        )}
        <div className="lg:px-2">
          <SkeletonRows n={rows} />
        </div>
      </div>
    </div>
  );
}

export function PageSkeleton() {
  return (
    <div role="status" aria-label="Загрузка страницы" aria-busy="true" className="hm-delayed-skeleton">
      <div className="pt-bar-safe">
        <div className="flex min-h-(--hm-bar-row-h) items-center gap-3 px-4 lg:px-6">
          <div className="skeleton h-8 w-8 rounded-full" />
          <div className="skeleton h-5 w-40 rounded-lg" />
        </div>
        <div className="mx-4 mt-1 h-0.5 overflow-hidden rounded-full bg-surface lg:mx-6" aria-hidden="true">
          <div className="skeleton h-full w-2/5 rounded-full" />
        </div>
      </div>
      <div className="space-y-3 px-4 pt-5 lg:px-6" aria-hidden="true">
        <div className="skeleton h-4 w-2/5 rounded" />
        <div className="skeleton h-3.5 w-3/5 rounded" />
        <div className="skeleton h-3.5 w-1/2 rounded" />
      </div>
    </div>
  );
}

// --- layout -----------------------------------------------------------------------------------

/** The page's top controls sit before the space stretched by a mobile pull. */
export function PageBar({ ref, className, children, toolbar }: { ref?: Ref<HTMLElement>; className?: string; children: ReactNode; toolbar?: ReactNode }) {
  return (
    <>
      <header ref={ref} className={className}>{children}</header>
      {toolbar}
      <div aria-hidden="true" className="hm-page-pull-space" />
    </>
  );
}

/** `hero`: the page has its own big head below (a cover in its own light, the name in large letters): the bar is
 * only «back» and its buttons over that light — the name is not said twice, and the bar leaves with the page. */
export function PageHeader({ title, back, right, sub, hero, toolbar }: { title: ReactNode; back?: string; right?: ReactNode; sub?: ReactNode; hero?: boolean; toolbar?: ReactNode }) {
  return (
    <PageBar className={cx('pt-bar-safe z-20', hero ? 'relative' : 'sticky top-(--page-top) bg-bg')} toolbar={toolbar}>
      {hero && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-0 top-0 -z-10 h-[calc(var(--hm-page-bar-height)+0.75rem)] bg-gradient-to-b from-black/55 via-black/20 to-transparent"
        />
      )}
      <div className="flex min-h-(--hm-bar-row-h) items-center gap-1 px-2">
        {back !== undefined ? (
          <IconButton
            icon="back"
            label="Назад"
            onClick={() => goBack(back)}
            className={hero ? 'ml-0.5 !h-9 !w-9 bg-black/52 text-white ring-1 ring-white/14 backdrop-blur-md hover:bg-black/68 sm:!h-10 sm:!w-10' : undefined}
          />
        ) : (
          <span className="w-2" />
        )}
        <div className="min-w-0 flex-1">
          {!hero && <h1 className="truncate text-lg font-bold">{title}</h1>}
          {!hero && sub && <div className="truncate text-xs text-muted">{sub}</div>}
        </div>
        {right}
      </div>
    </PageBar>
  );
}

/** The heading of a section of a page. `note`: a small word after it (how many, where from); `right`: a control at
 * the other end; `page`: the page's own side margins (wider on a computer), for a page whose content has them. */
export function SectionTitle({ children, right, note, page, id }: { children: ReactNode; right?: ReactNode; note?: ReactNode; page?: boolean; id?: string }) {
  return (
    <div className={cx('flex items-center justify-between gap-3 px-4 pb-2 pt-5', page && 'lg:px-6')}>
      <h2 id={id} className="flex min-w-0 items-baseline gap-2 text-lg font-bold">
        {children}
        {note && <span className="text-xs font-normal text-dim">{note}</span>}
      </h2>
      {right}
    </div>
  );
}

export function SectionCard({
  title,
  subtitle,
  right,
  flush = false,
  className,
  bodyClassName,
  id,
  children,
}: {
  title?: ReactNode;
  subtitle?: ReactNode;
  right?: ReactNode;
  flush?: boolean;
  className?: string;
  bodyClassName?: string;
  id?: string;
  children: ReactNode;
}) {
  return (
    <section id={id} className={cx('@container', className)}>
      {(title || right || subtitle) && (
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2 px-1">
          <div className="min-w-0">
            {title && <h2 className="text-[13px] font-semibold tracking-tight text-muted">{title}</h2>}
            {subtitle && <p className="mt-0.5 text-xs text-dim">{subtitle}</p>}
          </div>
          {right}
        </div>
      )}
      <div className={cx('overflow-hidden rounded-2xl border border-line/70 bg-surface', !flush && 'p-4', bodyClassName)}>
        {children}
      </div>
    </section>
  );
}

// --- badges -----------------------------------------------------------------------------------

/** The mark of the track that is playing now: three bars that move while it plays and stand while it is paused. */
export function PlayingBars({ on, className }: { on: boolean; className?: string }) {
  return (
    <span aria-hidden="true" className={cx('hm-bars shrink-0 text-accent', on && 'on', className)}>
      <i />
      <i />
      <i />
    </span>
  );
}

/** A small word or count in a pill: «новый», «в библиотеке», «ИИ не настроен», the counter of a menu's line. `tone`:
 * accent (good, new), warn (wants a look), danger, muted; `solid`: filled with it (what calls to be looked at, a
 * count), else a tint; `size`: `sm` beside a name, `md` a menu's counter. */
export function Badge({ children, tone = 'accent', solid = false, size = 'sm', icon, className }: {
  children: ReactNode; tone?: 'accent' | 'warn' | 'danger' | 'muted'; solid?: boolean; size?: 'sm' | 'md'; icon?: IconName; className?: string;
}) {
  const look = solid
    ? { accent: 'bg-accent text-on-accent', warn: 'bg-warn text-bg', danger: 'bg-danger text-white', muted: 'bg-fg/20 text-fg' }[tone]
    : { accent: 'bg-accent/15 text-accent', warn: 'bg-warn/15 text-warn', danger: 'bg-danger/15 text-danger', muted: 'bg-fg/10 text-muted' }[tone];
  return (
    <span className={cx('inline-flex shrink-0 items-center justify-center gap-1 whitespace-nowrap rounded-full',
      size === 'md' ? 'h-6 min-w-6 px-2 text-[13px] font-bold' : cx('px-2 py-0.5 text-[11px]', solid ? 'font-bold' : 'font-medium'), look, className)}>
      {icon && <Icon name={icon} size={12} stroke={3} />}
      {children}
    </span>
  );
}

const CHIP: Record<string, string> = {
  queued: 'bg-fg/8 text-muted',
  searching: 'bg-info/15 text-info',
  downloading: 'bg-info/15 text-info',
  tagging: 'bg-info/15 text-info',
  importing: 'bg-info/15 text-info',
  done: 'bg-accent/15 text-accent',
  failed: 'bg-danger/15 text-danger',
  needs_review: 'bg-warn/15 text-warn',
  cancelled: 'bg-fg/5 text-dim',
};

export function StatusChip({ status, progress = 0 }: { status: string; progress?: number }) {
  return (
    <span className={cx('inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium', CHIP[status] ?? 'bg-fg/8 text-muted')}>
      {['searching', 'downloading', 'tagging', 'importing'].includes(status) && <Spinner size={10} />}
      {downloadStatusLabel(status, progress)}
    </span>
  );
}

export function ProgressBar({ value, className, label }: { value: number; className?: string; label?: string }) {
  return (
    <div className={cx('h-1 w-full overflow-hidden rounded-full bg-fg/10', className)} role="progressbar" aria-label={label} aria-valuenow={percent(value)} aria-valuemin={0} aria-valuemax={100}>
      <div className="h-full rounded-full bg-accent transition-[width] duration-300" style={{ width: `${percent(value)}%` }} />
    </div>
  );
}

// --- cover image ---------------------------------------------------------------------------------

export function Cover({
  src,
  alt = '',
  size,
  round,
  className,
  icon = 'note',
  eager = false,
}: {
  src?: string | null;
  alt?: string;
  size?: number;
  round?: boolean;
  className?: string;
  icon?: IconName;
  eager?: boolean;
}) {
  const rawSrc = src;
  const epoch = useHubReachEpoch();
  const fastScrolling = useIsFastScrolling();
  const kept = useKeptImage(rawSrc, !eager && fastScrolling); // a cover kept on the device shows from its file, with the network and without
  const online = hubReachable();
  const hubSrc = imageUrl(rawSrc);
  const directSrc = directImageFallback(rawSrc);
  const candidates: string[] = [];
  if (kept && kept !== rawSrc) candidates.push(kept);
  if (!online && directSrc && directSrc !== hubSrc) {
    if (!candidates.includes(directSrc)) candidates.push(directSrc);
  } else {
    if (hubSrc && !candidates.includes(hubSrc)) candidates.push(hubSrc);
    if (directSrc && !candidates.includes(directSrc)) candidates.push(directSrc);
  }
  const failScope = `${rawSrc ?? ''}\0${epoch}`;
  const [failedState, setFailedState] = useState<{ scope: string; urls: readonly string[] } | null>(null);
  const failedUrls = failedState?.scope === failScope ? failedState.urls : [];
  const activeSrc = candidates.find((u) => !failedUrls.includes(u));
  const deferUncached = useDeferUncachedCover(eager ? undefined : activeSrc);
  const deferred = !eager && deferUncached;
  const style = size ? { width: size, height: size } : undefined;
  const shape = round ? 'rounded-full' : 'rounded-md';
  if (!activeSrc || deferred) {
    return (
      <div className={cx('flex shrink-0 items-center justify-center bg-raised text-dim', shape, className)} style={style} role="img" aria-label={alt || undefined}>
        {!activeSrc && <Icon name={icon} size={size ? Math.max(16, Math.round(size * 0.4)) : 28} />}
      </div>
    );
  }
  return (
    <img
      key={activeSrc}
      src={activeSrc}
      alt={alt}
      width={size}
      height={size}
      loading="lazy"
      decoding="async"
      referrerPolicy={activeSrc.startsWith('http') ? 'no-referrer' : undefined}
      onError={() => setFailedState({ scope: failScope, urls: [...failedUrls, activeSrc] })}
      className={cx('shrink-0 bg-raised object-cover', shape, className)}
      style={style}
    />
  );
}

// --- forms ---------------------------------------------------------------------------------------

export function Field({ label, htmlFor, children, className }: { label: string; htmlFor?: string; children: ReactNode; className?: string }) {
  if (htmlFor) {
    return (
      <div className={cx('block', className)}>
        <label htmlFor={htmlFor} className="label">{label}</label>
        {children}
      </div>
    );
  }
  return (
    <label className={cx('block', className)}>
      <span className="label">{label}</span>
      {children}
    </label>
  );
}

export interface UnderlineTabOption<T extends string> {
  value: T;
  label: string;
  count?: number | null;
  countSuffix?: string;
  dot?: boolean;
  accentCount?: boolean;
  urgent?: boolean;
}

export function UnderlineTabs<T extends string>({
  label,
  value,
  options,
  onChange,
  right,
  className,
  idPrefix,
  panelIdPrefix,
}: {
  label: string;
  value: T;
  options: ReadonlyArray<UnderlineTabOption<T>>;
  onChange: (v: T) => void;
  right?: ReactNode;
  className?: string;
  idPrefix?: string;
  panelIdPrefix?: string;
}) {
  const listRef = useRef<HTMLDivElement>(null);

  const select = (v: T, el: HTMLButtonElement | null) => {
    onChange(v);
    el?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  };

  const onKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!options.length) return;
    const idx = Math.max(0, options.findIndex((o) => o.value === value));
    let nextIdx = -1;
    if (e.key === 'ArrowRight') nextIdx = (idx + 1) % options.length;
    else if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + options.length) % options.length;
    else if (e.key === 'Home') nextIdx = 0;
    else if (e.key === 'End') nextIdx = options.length - 1;
    if (nextIdx < 0) return;
    e.preventDefault();
    const next = options[nextIdx];
    const buttons = listRef.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]');
    const btn = buttons?.[nextIdx] ?? null;
    btn?.focus();
    select(next.value, btn);
  };

  return (
    <div className={cx('flex items-center gap-3 border-b border-line/70', className)}>
      <div
        ref={listRef}
        role="tablist"
        aria-label={label}
        onKeyDown={onKeyDown}
        className="no-scrollbar flex min-w-0 flex-1 items-center gap-5 overflow-x-auto overscroll-x-contain sm:gap-7"
      >
        {options.map((opt, idx) => {
          const active = value === opt.value || (!options.some((o) => o.value === value) && idx === 0);
          return (
            <button
              key={opt.value}
              id={idPrefix ? `${idPrefix}-${opt.value}` : undefined}
              type="button"
              role="tab"
              tabIndex={active ? 0 : -1}
              aria-selected={active}
              aria-controls={panelIdPrefix ? `${panelIdPrefix}-${opt.value}` : undefined}
              onClick={(e) => select(opt.value, e.currentTarget)}
              className={cx(
                'relative inline-flex min-h-11 shrink-0 items-center gap-1.5 whitespace-nowrap text-sm font-medium transition-colors duration-150',
                'after:pointer-events-none after:absolute after:inset-x-0 after:bottom-0 after:border-b-2 after:content-[""]',
                active
                  ? 'text-fg after:border-accent'
                  : 'text-muted after:border-transparent hover:text-fg/90',
              )}
            >
              {opt.dot && <span className="h-2 w-2 rounded-full bg-accent" aria-hidden="true" />}
              <span>{opt.label}</span>
              {opt.count != null && (
                <span
                  className={cx(
                    'rounded-full px-1.5 py-0.5 text-[11px] font-semibold leading-none tabular-nums',
                    opt.urgent && opt.count > 0
                      ? 'bg-warn/16 text-warn'
                      : opt.accentCount && opt.count > 0
                        ? 'bg-accent/15 text-accent'
                        : active
                          ? 'bg-fg/12 text-fg'
                          : 'bg-fg/[0.06] text-muted',
                  )}
                >
                  {opt.count}
                  {opt.countSuffix}
                </span>
              )}
            </button>
          );
        })}
      </div>
      {right && <div className="shrink-0 pb-1">{right}</div>}
    </div>
  );
}

export interface ChoiceOption<T extends string> {
  value: T;
  label: ReactNode;
  count?: number | null;
  urgent?: boolean;
  disabled?: boolean;
}

export function ChoicePills<T extends string>({
  value,
  options,
  onChange,
  label,
  after,
  wrap = false,
  role = 'group',
  className,
}: {
  value: T | null | '';
  options: ReadonlyArray<ChoiceOption<T>>;
  onChange: (v: T) => void;
  label: string;
  after?: ReactNode;
  wrap?: boolean;
  role?: 'tablist' | 'radiogroup' | 'group';
  className?: string;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const itemRole = role === 'tablist' ? 'tab' : role === 'radiogroup' ? 'radio' : undefined;
  const roving = itemRole === 'tab' || itemRole === 'radio';
  const enabledOptions = options.filter((o) => !o.disabled);

  const onKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!roving || !enabledOptions.length) return;
    const cur = Math.max(0, enabledOptions.findIndex((o) => o.value === value));
    let nextIdx = -1;
    if (e.key === 'ArrowRight' || e.key === 'ArrowDown') nextIdx = (cur + 1) % enabledOptions.length;
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') nextIdx = (cur - 1 + enabledOptions.length) % enabledOptions.length;
    else if (e.key === 'Home') nextIdx = 0;
    else if (e.key === 'End') nextIdx = enabledOptions.length - 1;
    if (nextIdx < 0) return;
    e.preventDefault();
    const target = enabledOptions[nextIdx];
    const domIdx = options.findIndex((o) => o.value === target.value);
    const buttons = listRef.current?.querySelectorAll<HTMLButtonElement>(`[role="${itemRole}"]`);
    buttons?.[domIdx]?.focus();
    onChange(target.value);
  };

  const hasActive = options.some((o) => !o.disabled && o.value === value);
  const firstEnabledIdx = options.findIndex((o) => !o.disabled);

  return (
    <div
      ref={listRef}
      role={role}
      aria-label={label}
      onKeyDown={roving ? onKeyDown : undefined}
      className={cx(
        'flex min-w-0 max-w-full gap-1.5',
        wrap ? 'flex-wrap' : 'no-scrollbar overflow-x-auto overscroll-x-contain',
        className,
      )}
    >
      {options.map((o, idx) => {
        const active = value === o.value;
        const tabStop = !roving ? undefined : active || (!hasActive && idx === firstEnabledIdx) ? 0 : -1;
        return (
          <button
            key={o.value}
            type="button"
            role={itemRole}
            tabIndex={tabStop}
            aria-selected={itemRole === 'tab' ? active : undefined}
            aria-checked={itemRole === 'radio' ? active : undefined}
            aria-pressed={!itemRole ? active : undefined}
            disabled={o.disabled}
            onClick={() => onChange(o.value)}
            className={cx(
              'inline-flex min-h-8.5 shrink-0 items-center justify-center gap-1.5 rounded-lg px-3 text-[13px] transition-[background-color,color,box-shadow,transform] duration-150 active:scale-[0.98] disabled:pointer-events-none disabled:opacity-45 pointer-coarse:min-h-10',
              active
                ? o.urgent
                  ? 'bg-danger/18 font-semibold text-danger ring-1 ring-inset ring-danger/50'
                  : 'bg-accent/16 font-semibold text-accent ring-1 ring-inset ring-accent/45'
                : o.urgent
                  ? 'bg-danger/10 text-danger ring-1 ring-inset ring-danger/30 hover:bg-danger/18'
                  : 'bg-raised/90 text-muted ring-1 ring-inset ring-line/60 hover:bg-hover hover:text-fg',
            )}
          >
            <span>{o.label}</span>
            {o.count != null && (
              <span className={cx('text-[11.5px] tabular-nums', active || o.urgent ? 'opacity-85' : 'text-dim')}>
                {o.count}
              </span>
            )}
          </button>
        );
      })}
      {after}
    </div>
  );
}

export function Segmented<T extends string>({
  value,
  options,
  onChange,
  label,
  after,
  wrap = false,
}: {
  value: T;
  /** `count`: a number after the name; `urgent`: what needs doing at once, in red */
  options: Array<{ value: T; label: string; count?: number | null; urgent?: boolean }>;
  /** called with the tapped choice, the chosen one too (a filter that a second tap takes off) */
  onChange: (v: T) => void;
  label: string;
  /** one more thing in the row, after the choices (it scrolls with them) */
  after?: ReactNode;
  wrap?: boolean;
}) {
  return <ChoicePills value={value} options={options} onChange={onChange} label={label} after={after} wrap={wrap} />;
}

export function SwitchVisual({ checked, disabled, className }: { checked: boolean; disabled?: boolean; className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cx(
        'relative inline-flex h-6 w-10 shrink-0 rounded-full border transition-colors duration-150',
        checked ? 'border-accent bg-accent' : 'border-line/80 bg-raised',
        disabled && 'opacity-45',
        className,
      )}
    >
      <span
        className={cx(
          'pointer-events-none absolute top-0.5 size-4.5 rounded-full transition-transform duration-150',
          checked ? 'translate-x-[17px] bg-on-accent' : 'translate-x-0.5 bg-fg/85',
        )}
      />
    </span>
  );
}

export function Switch({
  checked,
  onChange,
  label,
  disabled,
  id,
  className,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label?: string;
  disabled?: boolean;
  id?: string;
  className?: string;
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cx(
        'inline-flex shrink-0 items-center justify-center rounded-full py-1 disabled:pointer-events-none pointer-coarse:min-h-11 pointer-coarse:min-w-11',
        className,
      )}
    >
      <SwitchVisual checked={checked} disabled={disabled} />
    </button>
  );
}

export function Checkbox({ checked, onChange, label, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <button
      type="button"
      role="checkbox"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="flex h-11 w-11 shrink-0 items-center justify-center disabled:opacity-40"
    >
      <span
        className={cx(
          'flex h-5.5 w-5.5 items-center justify-center rounded-md border-2 transition',
          checked ? 'border-accent bg-accent text-on-accent' : 'border-dim',
        )}
      >
        {checked && <Icon name="check" size={14} stroke={3.5} />}
      </span>
    </button>
  );
}

export function Radio({ checked }: { checked: boolean }) {
  return (
    <span className={cx('flex h-5 w-5 shrink-0 items-center justify-center rounded-full border-2', checked ? 'border-accent' : 'border-dim')} aria-hidden="true">
      {checked && <span className="h-2.5 w-2.5 rounded-full bg-accent" />}
    </span>
  );
}

// --- sheet (bottom modal) -------------------------------------------------------------------------

export function Sheet({ open, onClose, title, children, footer, wide }: { open: boolean; onClose: () => void; title: ReactNode; children: ReactNode; footer?: ReactNode; wide?: boolean }) {
  const headingId = useId();
  const sheetRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const backdropRef = useRef<HTMLButtonElement>(null);
  useBackDismiss(open, onClose);
  useSheetSwipeDismiss({ enabled: open, sheetRef, scrollRef, backdropRef, onClose });
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
    };
  }, [open, onClose]);
  if (!open) return null;
  // Drawn at the end of the document, not where it is asked for: a window over everything must not be inside what
  // makes a layer of its own (a sticky bar, a column of the player, a row that moves) — there it is over that layer
  // only, and whatever is drawn above the layer shows through it (the seek bar's hint over «Перевод текста», a sheet
  // under the tab bar).
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-end justify-center overflow-hidden overscroll-contain sm:items-center" role="dialog" aria-modal="true" aria-labelledby={headingId}>
      <button ref={backdropRef} type="button" aria-label="Закрыть" className="absolute inset-0 touch-none overflow-hidden overscroll-contain bg-black/70" onClick={onClose} />
      <div ref={sheetRef} className={cx('anim-up pb-safe relative flex max-h-[88dvh] w-full flex-col overflow-hidden overscroll-contain rounded-t-2xl bg-surface sm:rounded-2xl', wide ? 'max-w-2xl' : 'max-w-lg')}>
        <div className="touch-none">
          <div className="flex justify-center pt-2 sm:hidden" aria-hidden="true">
            <span className="h-1 w-9 rounded-full bg-line" />
          </div>
          <div className="flex items-center gap-2 border-b border-line px-4 py-2">
            <h2 id={headingId} className="min-w-0 flex-1 truncate text-base font-bold">{title}</h2>
            <IconButton icon="x" label="Закрыть" onClick={onClose} />
          </div>
        </div>
        <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-3">{children}</div>
        {footer && <div className="border-t border-line px-4 py-3">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

export function Notice({ kind = 'warn', children }: { kind?: 'warn' | 'error' | 'info'; children: ReactNode }) {
  const color = kind === 'error' ? 'text-danger bg-danger/10' : kind === 'info' ? 'text-info bg-info/10' : 'text-warn bg-warn/10';
  return (
    <div className={cx('flex items-start gap-2 rounded-lg px-3 py-2 text-sm', color)}>
      <Icon name="alert" size={18} className="mt-0.5 shrink-0" />
      <div className="select-text min-w-0">{children}</div>
    </div>
  );
}

/** A line that may be too long for its place: cut with «…» as ever, and under the mouse it runs slowly to its end and
 * back, so it can be read whole (25px a second, resting at both ends). A line that fits stays still. */
export function Marquee({ children, className }: { children: ReactNode; className?: string }) {
  const inner = useRef<HTMLSpanElement>(null);
  const [shift, setShift] = useState(0);
  return (
    <span
      className={cx('block min-w-0 overflow-hidden', className)}
      onMouseEnter={() => {
        const el = inner.current;
        if (el) setShift(Math.max(0, el.scrollWidth - el.clientWidth));
      }}
      onMouseLeave={() => setShift(0)}
    >
      <span
        ref={inner}
        className={shift ? 'marquee-run inline-block whitespace-nowrap' : 'block truncate'}
        style={shift ? ({ '--shift': `-${shift}px`, '--dur': `${Math.max(2.5, shift / 25)}s` } as CSSProperties) : undefined}
      >
        {children}
      </span>
    </span>
  );
}

const PLAIN_PASSWORD_INPUT = { autoCapitalize: 'none', autoCorrect: 'off', spellCheck: false } as const;

export function PasswordInput({
  id,
  name,
  value,
  onChange,
  autoComplete,
  minLength,
  placeholder,
  enterKeyHint,
  className,
  shown: controlledShown,
  onShownChange,
}: {
  id: string;
  name: string;
  value: string;
  onChange: (value: string) => void;
  autoComplete: 'current-password' | 'new-password';
  minLength?: number;
  placeholder?: string;
  enterKeyHint?: 'next' | 'done';
  className?: string;
  shown?: boolean;
  onShownChange?: (shown: boolean) => void;
}) {
  const [localShown, setLocalShown] = useState(false);
  const shown = controlledShown ?? localShown;
  const toggleShown = () => (onShownChange ? onShownChange(!shown) : setLocalShown((v) => !v));
  return (
    <div className="relative">
      <input
        id={id}
        name={name}
        className={cx('input pr-12', className)}
        type={shown ? 'text' : 'password'}
        autoComplete={autoComplete}
        minLength={minLength}
        placeholder={placeholder}
        enterKeyHint={enterKeyHint}
        {...(shown ? PLAIN_PASSWORD_INPUT : {})}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        required
      />
      <button
        type="button"
        aria-label={shown ? 'Скрыть пароль' : 'Показать пароль'}
        aria-pressed={shown}
        onClick={toggleShown}
        className="absolute inset-y-0 right-1 grid w-11 place-items-center rounded-lg text-muted transition-colors hover:text-fg"
      >
        <Icon name={shown ? 'eyeOff' : 'eye'} size={18} />
      </button>
    </div>
  );
}
