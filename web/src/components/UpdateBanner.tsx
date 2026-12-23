import { applyUpdateNow, dismissUpdate, useUpdateState } from '../lib/update';
import { Icon } from './Icon';
import { Spinner } from './ui';

/** Non-blocking banner shown when a newer web build is ready while automatic reload is deferred
 * (for example, while music is playing or a modal/input holds unsaved state). */
export function UpdateBanner() {
  const { available, dismissedFor, applying } = useUpdateState();
  if (!available || dismissedFor === available) return null;
  return (
    <div
      role="status"
      aria-live="polite"
      className="fixed left-1/2 top-[calc(var(--hm-safe-top)+0.75rem)] z-[55] flex w-[calc(100%-1.5rem)] max-w-sm -translate-x-1/2 items-center gap-2.5 rounded-2xl border border-line/60 bg-raised px-3.5 py-2.5 text-sm text-fg shadow-xl"
    >
      <Icon name="refresh" size={16} className="shrink-0 text-accent" />
      <span className="min-w-0 flex-1 font-medium">Вышло обновление</span>
      <button
        type="button"
        disabled={applying}
        onClick={() => void applyUpdateNow()}
        className="inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-full bg-accent px-3.5 text-xs font-semibold text-on-accent transition hover:brightness-110 active:scale-95 disabled:opacity-70 sm:min-h-8 sm:px-3"
      >
        {applying && <Spinner size={12} />}
        {applying ? 'Обновляем…' : 'Обновить'}
      </button>
      <button
        type="button"
        aria-label="Скрыть уведомление об обновлении"
        disabled={applying}
        onClick={dismissUpdate}
        className="grid size-11 shrink-0 place-items-center rounded-full text-muted transition hover:bg-fg/10 hover:text-fg disabled:opacity-40 sm:size-7"
      >
        <Icon name="x" size={14} />
      </button>
    </div>
  );
}
