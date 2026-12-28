import { useRef, type ReactNode } from 'react';
import { cx } from './ui';

export interface UnderlineTabOption<T extends string> {
  value: T;
  label: string;
  count?: number | null;
  countSuffix?: string;
  dot?: boolean;
  accentCount?: boolean;
}

/**
 * Clean single-row horizontal underline tab bar following Modern Web Guidance (`tabs`) and Bluesky/Twenty:
 * - Semantic `role="tablist"` & `role="tab"` with `aria-selected`
 * - Non-layout-shifting underline drawn via pseudo-element border (works in forced-colors mode)
 * - Smooth single-row horizontal scrolling with `scrollIntoView` on selection change.
 */
export function UnderlineTabs<T extends string>({
  label,
  value,
  options,
  onChange,
  right,
  className,
  idPrefix,
}: {
  label: string;
  value: T;
  options: ReadonlyArray<UnderlineTabOption<T>>;
  onChange: (v: T) => void;
  right?: ReactNode;
  className?: string;
  idPrefix?: string;
}) {
  const listRef = useRef<HTMLDivElement>(null);

  const select = (v: T, el: HTMLButtonElement) => {
    onChange(v);
    el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  };

  return (
    <div className={cx('flex items-center gap-3 border-b border-line/70', className)}>
      <div
        ref={listRef}
        role="tablist"
        aria-label={label}
        className="no-scrollbar flex min-w-0 flex-1 items-center gap-5 overflow-x-auto overscroll-x-contain sm:gap-7"
      >
        {options.map((opt) => {
          const active = value === opt.value;
          return (
            <button
              key={opt.value}
              id={idPrefix ? `${idPrefix}-${opt.value}` : undefined}
              type="button"
              role="tab"
              aria-selected={active}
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
                    opt.accentCount && opt.count > 0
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
