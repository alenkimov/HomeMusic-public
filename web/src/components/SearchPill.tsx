import { useRef, type ReactNode, type RefObject } from 'react';
import { isCommittedEnter } from '../lib/keys';
import { Icon } from './Icon';
import { cx } from './ui';

export type SearchPillSize = 'pill' | 'md' | 'lg';

export interface SearchPillProps {
  value: string;
  onChange: (next: string) => void;
  placeholder?: string;
  ariaLabel?: string;
  size?: SearchPillSize;
  count?: number | null;
  inputRef?: RefObject<HTMLInputElement | null>;
  autoFocus?: boolean;
  maxLength?: number;
  onSubmit?: () => void;
  /** Called when clicking `✕` while `value` is already empty (for closable inline list search). If omitted, `✕` only renders when `value` is non-empty. */
  onCloseEmpty?: () => void;
  /** Optional Tab handler (used by PlaylistFilterBar tag completion). Return true if handled. */
  onTab?: () => boolean;
  trailing?: ReactNode;
  className?: string;
}

const SIZE_STYLES: Record<
  SearchPillSize,
  {
    capsule: string;
    iconSize: number;
    iconClass: string;
    input: string;
    clearBtn: string;
    clearIconSize: number;
  }
> = {
  lg: {
    capsule:
      'group/search flex h-12 min-w-0 items-center gap-2.5 rounded-full bg-[#242424] pl-4 pr-1.5 transition-[background-color,box-shadow] duration-150 hover:bg-[#2a2a2a] hover:ring-1 hover:ring-inset hover:ring-white/18 focus-within:bg-[#2a2a2a] focus-within:ring-2 focus-within:ring-inset focus-within:ring-white',
    iconSize: 20,
    iconClass: 'pointer-events-none shrink-0 text-[#b3b3b3] transition-colors group-focus-within/search:text-white',
    input: 'text-base pointer-fine:text-[15px] text-fg placeholder:text-[#a7a7a7]',
    clearBtn:
      'flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-[#b3b3b3] transition-colors hover:bg-white/10 hover:text-white',
    clearIconSize: 18,
  },
  md: {
    capsule:
      'group/search flex h-[38px] min-w-0 items-center gap-2 rounded-full bg-[#242424] pl-3.5 pr-1 transition-[background-color,box-shadow] duration-150 hover:bg-[#2a2a2a] hover:ring-1 hover:ring-inset hover:ring-white/18 focus-within:bg-[#2a2a2a] focus-within:ring-2 focus-within:ring-inset focus-within:ring-white/90',
    iconSize: 16,
    iconClass: 'pointer-events-none shrink-0 text-[#b3b3b3] transition-colors group-focus-within/search:text-white',
    input: 'text-base pointer-fine:text-sm text-fg placeholder:text-[#a7a7a7]',
    clearBtn:
      'flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[#b3b3b3] transition-colors hover:bg-white/10 hover:text-white',
    clearIconSize: 15,
  },
  pill: {
    capsule:
      'group/search flex h-[30px] min-w-0 items-center gap-1.5 rounded-full bg-white/[0.12] pl-3 pr-1 transition-[background-color,box-shadow] duration-150 hover:bg-white/[0.16] focus-within:bg-[#28282d] focus-within:ring-1 focus-within:ring-inset focus-within:ring-white/80',
    iconSize: 13,
    iconClass: 'pointer-events-none shrink-0 text-fg/75 transition-colors group-focus-within/search:text-fg',
    input: 'text-base pointer-fine:text-xs font-medium text-fg placeholder:text-fg/55',
    clearBtn:
      'flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-fg/70 transition-colors hover:bg-white/12 hover:text-fg',
    clearIconSize: 12,
  },
};

export function SearchPill({
  value,
  onChange,
  placeholder,
  ariaLabel,
  size = 'md',
  count,
  inputRef,
  autoFocus,
  maxLength,
  onSubmit,
  onCloseEmpty,
  onTab,
  trailing,
  className,
}: SearchPillProps) {
  const fallbackRef = useRef<HTMLInputElement>(null);
  const resolvedRef = inputRef ?? fallbackRef;
  const styles = SIZE_STYLES[size];
  const hasValue = Boolean(value);
  const showClear = hasValue || Boolean(onCloseEmpty);

  return (
    <search className={cx(styles.capsule, className)}>
      <Icon name="search" size={styles.iconSize} className={styles.iconClass} />
      <input
        ref={resolvedRef}
        type="search"
        enterKeyHint="search"
        autoCorrect="off"
        autoCapitalize="none"
        spellCheck={false}
        autoFocus={autoFocus}
        maxLength={maxLength}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (
            e.key === 'Tab' &&
            !e.shiftKey &&
            !e.ctrlKey &&
            !e.altKey &&
            !e.metaKey &&
            !e.nativeEvent.isComposing &&
            onTab?.()
          ) {
            e.preventDefault();
            return;
          }
          if (!isCommittedEnter(e)) return;
          e.preventDefault();
          e.currentTarget.blur();
          onSubmit?.();
        }}
        placeholder={placeholder}
        aria-label={ariaLabel ?? placeholder ?? 'Поиск'}
        className={cx(
          'h-full w-0 min-w-0 flex-1 appearance-none bg-transparent outline-none [&::-webkit-search-cancel-button]:appearance-none',
          styles.input,
        )}
      />
      {value.trim() && count !== null && count !== undefined && (
        <span className="shrink-0 text-xs tabular-nums text-muted">{count}</span>
      )}
      {showClear && (
        <button
          type="button"
          aria-label={hasValue ? 'Очистить поиск' : 'Закрыть поиск'}
          title={hasValue ? 'Очистить поиск' : 'Закрыть поиск'}
          onClick={() => {
            if (hasValue) {
              onChange('');
              resolvedRef.current?.focus({ preventScroll: true });
              return;
            }
            onCloseEmpty?.();
          }}
          className={styles.clearBtn}
        >
          <Icon name="x" size={styles.clearIconSize} />
        </button>
      )}
      {trailing}
    </search>
  );
}
