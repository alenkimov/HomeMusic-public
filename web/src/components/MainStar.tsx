import { Icon } from './Icon';
import { Spinner, cx } from './ui';

/** The one of several that is the main one — an artist's name, an album's or a track's name, a version of a song, a
 * track's file, the text of its words: a yellow star, the same everywhere. Filled: the main one; outlined: a press
 * makes it the main one. */
export function MainStar({ main, label, title, onMake, disabled, busy, size = 20, className }: {
  main: boolean;
  /** what a press does, for a screen reader: «Сделать основным: …» (the main one: what it is) */
  label: string;
  /** the hint under the pointer */
  title?: string;
  onMake?: () => void;
  disabled?: boolean;
  busy?: boolean;
  size?: number;
  className?: string;
}) {
  return (
    <button
      type="button"
      aria-pressed={main}
      aria-label={label}
      title={title ?? label}
      disabled={main || disabled || busy || !onMake}
      onClick={onMake}
      className={cx(
        'flex h-10 w-10 shrink-0 items-center justify-center rounded-full disabled:cursor-default',
        main ? 'text-warn' : 'text-dim enabled:hover:bg-fg/10 enabled:hover:text-warn disabled:opacity-50',
        className,
      )}
    >
      {busy ? <Spinner size={16} /> : <Icon name="star" size={size} filled={main} />}
    </button>
  );
}
