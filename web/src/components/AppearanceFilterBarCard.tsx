import { setFilterBarStyle, useFilterBarStyle, type FilterBarStyle } from '../lib/appearance';
import { Icon } from './Icon';
import { cx } from './ui';

const FILTER_BAR_OPTIONS: ReadonlyArray<{
  value: FilterBarStyle;
  label: string;
  subtitle: string;
  note?: string;
}> = [
  {
    value: 'ribbon',
    label: 'Лента с тегами',
    subtitle: 'Полоса «Поиск · Теги» всегда под рукой',
  },
  {
    value: 'icon',
    label: 'Кнопка в шапке',
    subtitle: 'Только значок поиска рядом с сортировкой',
    note: 'Поиск и теги открываются по нажатию',
  },
];

function FilterBarMiniPreview({ mode }: { mode: FilterBarStyle }) {
  const trackRows = [
    { wTitle: 'w-16', wArtist: 'w-10' },
    { wTitle: 'w-20', wArtist: 'w-12' },
    ...(mode === 'icon' ? [{ wTitle: 'w-14', wArtist: 'w-9' }] : []),
  ];

  return (
    <div className="flex h-28 w-full flex-col justify-between rounded-xl border border-line/50 bg-[#0e0e11] p-2">
      <div className="flex items-center justify-between px-1">
        <span className="flex items-center gap-1 text-muted">
          <Icon name="back" size={10} />
          <span className="h-1.5 w-9 rounded-full bg-fg/20" />
        </span>
        {mode === 'icon' ? (
          <span className="flex items-center gap-1.5">
            <span className="grid size-4 place-items-center rounded-full bg-accent/18 text-accent">
              <Icon name="search" size={9} />
            </span>
            <Icon name="arrowsUpDown" size={10} className="text-muted" />
            <span className="grid size-4 place-items-center rounded-full bg-accent text-on-accent">
              <Icon name="play" size={8} filled />
            </span>
          </span>
        ) : (
          <span className="flex items-center gap-1.5 text-muted">
            <Icon name="arrowsUpDown" size={10} />
            <span className="grid size-4 place-items-center rounded-full bg-accent text-on-accent">
              <Icon name="play" size={8} filled />
            </span>
          </span>
        )}
      </div>

      <div className="space-y-1.5 px-1">
        {trackRows.map((row, idx) => (
          <div key={idx} className="flex items-center gap-1.5">
            <span className="size-3.5 shrink-0 rounded bg-white/[0.08]" />
            <span className="flex min-w-0 flex-1 flex-col gap-0.5">
              <span className={cx('h-1.5 rounded-full bg-fg/22', row.wTitle)} />
              <span className={cx('h-1 rounded-full bg-fg/10', row.wArtist)} />
            </span>
          </div>
        ))}
      </div>

      {mode === 'ribbon' ? (
        <div className="flex items-center gap-1 overflow-hidden px-0.5 pt-0.5">
          <span className="inline-flex items-center gap-0.5 rounded-full bg-raised px-1.5 py-0.5 text-[9px] font-medium text-fg">
            <Icon name="search" size={8} />
            <span>Поиск</span>
          </span>
          <span className="inline-flex items-center gap-0.5 rounded-full bg-raised px-1.5 py-0.5 text-[9px] font-medium text-fg">
            <Icon name="tag" size={8} />
            <span>Теги</span>
          </span>
          <span className="rounded-full bg-accent/20 px-1.5 py-0.5 text-[9px] font-medium text-accent">Рок</span>
        </div>
      ) : (
        <div className="h-1" aria-hidden="true" />
      )}
    </div>
  );
}

/** Visual selector for how search & tag filters appear inside track lists («ribbon» vs compact header «icon»). */
export function FilterBarStyleSection() {
  const value = useFilterBarStyle();

  return (
    <div className="space-y-2.5 rounded-2xl border border-line/70 bg-surface p-3.5">
      <div>
        <div className="text-[15px] font-semibold leading-snug text-fg">Поиск и теги в списках</div>
        <p className="text-xs text-muted">
          Всегда показывать ленту фильтров или оставить только кнопку поиска в шапке
        </p>
      </div>
      <div
        role="radiogroup"
        aria-label="Поиск и теги в списках"
        className="grid grid-cols-1 gap-2.5 sm:grid-cols-2"
      >
        {FILTER_BAR_OPTIONS.map((opt) => {
          const active = value === opt.value;
          return (
            <button
              key={opt.value}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => setFilterBarStyle(opt.value)}
              className={cx(
                'flex min-h-11 flex-col gap-2 rounded-xl border bg-[#101013] p-2 text-left transition-colors',
                active ? 'border-accent ring-1 ring-accent/40' : 'border-line/60 hover:border-fg/30',
              )}
            >
              <FilterBarMiniPreview mode={opt.value} />
              <span className="flex w-full items-start justify-between gap-2 px-1 pb-0.5">
                <span className="min-w-0">
                  <span className="block truncate text-xs font-semibold text-fg">{opt.label}</span>
                  <span className="mt-0.5 block text-[11px] leading-snug text-muted">{opt.subtitle}</span>
                  {opt.note && (
                    <span className="mt-0.5 block text-[10px] leading-snug text-dim">{opt.note}</span>
                  )}
                </span>
                <span
                  aria-hidden="true"
                  className={cx(
                    'grid size-5 shrink-0 place-items-center rounded-full border transition-colors',
                    active ? 'border-accent bg-accent text-on-accent' : 'border-fg/25 bg-transparent text-transparent',
                  )}
                >
                  <Icon name="check" size={12} stroke={3} />
                </span>
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
