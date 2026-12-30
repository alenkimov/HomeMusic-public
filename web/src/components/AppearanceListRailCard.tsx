import { LIST_RAIL_STYLES, setListRailStyle, useListRailStyle, type ListRailStyle } from '../lib/appearance';
import { Icon } from './Icon';
import { cx } from './ui';

const LIST_RAIL_OPTIONS: ReadonlyArray<{
  value: ListRailStyle;
  label: string;
  subtitle: string;
}> = [
  {
    value: 'off',
    label: 'Выключено',
    subtitle: 'Чистый список без шкалы справа',
  },
  {
    value: 'labels',
    label: 'Годы и буквы',
    subtitle: 'Шкала справа и плашка даты сверху',
  },
  {
    value: 'tracks',
    label: 'Годы и трек',
    subtitle: 'Шкала справа и обложка яркого трека сверху',
  },
];

function ListRailMiniPreview({ mode }: { mode: ListRailStyle }) {
  const ticks = ['2026', '•', '2024', '•', '2021'];
  const rows = [
    { wTitle: 'w-16', wArtist: 'w-10', active: false },
    { wTitle: 'w-20', wArtist: 'w-12', active: mode !== 'off' },
    { wTitle: 'w-14', wArtist: 'w-9', active: false },
  ];

  return (
    <div className="relative flex h-28 w-full flex-col justify-between overflow-hidden rounded-xl border border-line/50 bg-[#0e0e11] p-2">
      <div className="flex items-center justify-between px-1">
        <span className="flex items-center gap-1 text-muted">
          <Icon name="back" size={10} />
          <span className="h-1.5 w-10 rounded-full bg-fg/20" />
        </span>
        <span className="h-3 w-3 rounded-full bg-accent/80" />
      </div>

      {mode === 'labels' && (
        <div className="pointer-events-none mx-auto rounded-full border border-white/14 bg-surface/95 px-2.5 py-0.5 text-[9px] font-semibold text-fg tabular-nums shadow-md">
          2024
        </div>
      )}

      {mode === 'tracks' && (
        <div className="pointer-events-none mx-auto flex w-[84%] items-center gap-1.5 rounded-lg border border-white/14 bg-surface/95 p-1 pr-2 shadow-md">
          <span className="grid size-5 shrink-0 place-items-center rounded bg-gradient-to-br from-[#42d675] to-[#1b7a42] text-bg">
            <Icon name="note" size={9} />
          </span>
          <span className="flex min-w-0 flex-1 flex-col gap-0.5">
            <span className="text-[8px] font-bold leading-none text-accent tabular-nums">2024</span>
            <span className="h-1.5 w-14 rounded-full bg-fg/30" />
            <span className="h-1 w-9 rounded-full bg-fg/14" />
          </span>
        </div>
      )}

      <div className={cx('flex items-end justify-between gap-2 px-1', mode !== 'off' && 'pr-0.5')}>
        <div className="min-w-0 flex-1 space-y-1.5">
          {rows.map((row, idx) => (
            <div key={idx} className="flex items-center gap-1.5">
              <span className={cx('size-3 shrink-0 rounded', row.active ? 'bg-accent/25' : 'bg-white/[0.08]')} />
              <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                <span className={cx('h-1.5 rounded-full bg-fg/22', row.wTitle)} />
                <span className={cx('h-1 rounded-full bg-fg/10', row.wArtist)} />
              </span>
            </div>
          ))}
        </div>

        {mode !== 'off' && (
          <div aria-hidden="true" className="flex flex-col items-center justify-between gap-0.5 py-0.5 text-[7px] leading-none tabular-nums">
            {ticks.map((tick, idx) => (
              <span
                key={idx}
                className={idx === 2 ? 'font-bold text-accent' : tick === '•' ? 'text-dim/60' : 'text-muted/80'}
              >
                {tick}
              </span>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

/** Account-synced selector for the fast-scroll index rail and top-center HUD card. */
export function ListRailStyleSection() {
  const value = useListRailStyle();
  const options = LIST_RAIL_STYLES.map((id) => LIST_RAIL_OPTIONS.find((opt) => opt.value === id)!);

  return (
    <div className="space-y-2.5 rounded-2xl border border-line/70 bg-surface p-3.5">
      <div>
        <div className="text-[15px] font-semibold leading-snug text-fg">Быстрая шкала справа в списках</div>
        <p className="text-xs text-muted">
          Переход по годам и буквам при прокрутке длинных плейлистов и медиатеки
        </p>
      </div>
      <div
        role="radiogroup"
        aria-label="Быстрая шкала справа в списках"
        className="grid grid-cols-1 gap-2.5 sm:grid-cols-3"
      >
        {options.map((opt) => {
          const active = value === opt.value;
          return (
            <button
              key={opt.value}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => setListRailStyle(opt.value)}
              className={cx(
                'flex min-h-11 flex-col gap-2 rounded-xl border bg-[#101013] p-2 text-left transition-colors',
                active ? 'border-accent ring-1 ring-accent/40' : 'border-line/60 hover:border-fg/30',
              )}
            >
              <ListRailMiniPreview mode={opt.value} />
              <span className="flex w-full items-start justify-between gap-2 px-1 pb-0.5">
                <span className="min-w-0">
                  <span className="block truncate text-xs font-semibold text-fg">{opt.label}</span>
                  <span className="mt-0.5 block text-[11px] leading-snug text-muted">{opt.subtitle}</span>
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
