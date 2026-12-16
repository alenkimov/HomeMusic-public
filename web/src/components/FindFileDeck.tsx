import { useEffect, useEffectEvent, useRef, useState, type CSSProperties } from 'react';
import type { FileComparisonOut } from '../api/types';
import { fmtDuration } from '../lib/format';
import { Icon } from './Icon';
import { Button, Spinner, cx } from './ui';

export type Interval = [number, number];

export interface PreviewState {
  ref: string;
  url: string;
  at: number;
  duration: number | null;
  excerpt?: Interval;
}

export interface DeckRow {
  ref: string;
  title: string;
  artist: string;
  duration_s?: number | null;
}

const clock = (seconds: number) => fmtDuration(Math.floor(Math.max(0, seconds))) || '0:00';

const VERDICT_LABEL: Record<string, { text: string; tone: string }> = {
  same: { text: 'Та же запись', tone: 'text-accent' },
  alike: { text: 'Похожая запись', tone: 'text-warn' },
  other: { text: 'Другая запись', tone: 'text-danger' },
  unknown: { text: 'Сходство не определено', tone: 'text-muted' },
};

/** Compact inline volume control shown on desktop headers of the pinned preview deck. */
function CompactVolume({ value, onChange }: { value: number; onChange: (v: number) => void }) {
  const control = useRef<HTMLInputElement>(null);
  const adjust = useEffectEvent(onChange);
  useEffect(() => {
    const node = control.current;
    if (!node) return;
    const wheel = (event: WheelEvent) => {
      if (event.ctrlKey || !event.deltaY) return;
      event.preventDefault();
      adjust(Math.min(1, Math.max(0, node.valueAsNumber / 100 - Math.sign(event.deltaY) * 0.05)));
    };
    node.addEventListener('wheel', wheel, { passive: false });
    return () => node.removeEventListener('wheel', wheel);
  }, []);
  const pct = Math.round(value * 100);
  return (
    <label className="flex items-center gap-1.5 text-muted">
      <Icon name={pct === 0 ? 'volumeOff' : pct < 50 ? 'volumeLow' : 'volume'} size={15} className="shrink-0" />
      <input
        ref={control}
        type="range"
        min={0}
        max={100}
        value={pct}
        aria-label="Громкость"
        aria-valuetext={`${pct}%`}
        className="hm-range !h-6 w-20 min-w-0"
        style={{ '--p': `${pct}%` } as CSSProperties}
        onChange={(e) => onChange(e.currentTarget.valueAsNumber / 100)}
      />
    </label>
  );
}

/** Interactive loudness waveform lane: tap the icon to toggle play/pause, tap anywhere on the wave to seek,
 * or tap red bars to play server-cut censored excerpts. */
function WaveLane({
  label,
  main,
  bars,
  length,
  marks,
  preview,
  onToggle,
  onSeek,
  onExcerpt,
}: {
  label: string;
  main: boolean;
  bars: number[];
  length: number;
  marks: Interval[];
  preview: PreviewState | null;
  onToggle: () => void;
  onSeek: (at: number) => void;
  onExcerpt: (mark: Interval) => void;
}) {
  const n = Math.min(112, bars.length);
  const spans = marks.flatMap(([start, end]): Interval[] => {
    const from = Math.max(0, start);
    const to = Math.min(length, end);
    return to > from ? [[from, to]] : [];
  });
  const playing = preview != null;
  return (
    <div className="grid grid-cols-[1.75rem_minmax(0,1fr)_2.75rem] items-center gap-2">
      <button
        type="button"
        onClick={onToggle}
        aria-label={(playing ? 'Пауза · ' : 'Слушать · ') + label}
        title={label}
        className={cx(
          'flex h-7 w-7 items-center justify-center rounded-full transition-colors',
          playing
            ? 'bg-accent/20 text-accent'
            : main
              ? 'bg-warn/15 text-warn hover:bg-warn/25'
              : 'bg-fg/10 text-muted hover:bg-fg/15 hover:text-fg',
        )}
      >
        <Icon name={playing ? 'pause' : main ? 'star' : 'search'} size={14} filled={playing || main} />
      </button>
      <div className="relative min-w-0">
        <button
          type="button"
          className="flex h-9 w-full items-center gap-px sm:h-10"
          aria-label={'Перемотать · ' + label}
          onClick={(e) => {
            const rect = e.currentTarget.getBoundingClientRect();
            const at = e.detail ? Math.min(0.999, Math.max(0, (e.clientX - rect.left) / rect.width)) * length : 0;
            onSeek(at);
          }}
        >
          {n ? (
            Array.from({ length: n }, (_, i) => {
              const start = (i / n) * length;
              const end = ((i + 1) / n) * length;
              const red = spans.some(([from, to]) => start < to && end > from);
              const sourceStart = Math.floor((i * bars.length) / n);
              const sourceEnd = Math.floor(((i + 1) * bars.length) / n);
              const height = Math.max(8, ...bars.slice(sourceStart, sourceEnd));
              return (
                <span
                  key={i}
                  className={cx(
                    'min-w-0 flex-1 rounded-sm',
                    red ? 'bg-danger' : preview && start <= preview.at ? 'bg-accent' : 'bg-fg/30',
                  )}
                  style={{ height: `${height}%` }}
                />
              );
            })
          ) : (
            <span className="h-1 w-full rounded bg-fg/15" />
          )}
        </button>
        {spans.map(([from, to]) => {
          const active = preview?.excerpt?.[0] === from && preview.excerpt[1] === to;
          const range = `${clock(from)}–${clock(to)}`;
          return (
            <button
              type="button"
              key={`${from}:${to}`}
              className={cx(
                'absolute inset-y-0 min-w-3 -translate-x-1/2 rounded border border-transparent hover:border-danger/70 focus-visible:border-danger',
                active && 'border-danger bg-danger/15',
              )}
              style={{ left: `${((from + to) / 2 / length) * 100}%`, width: `${((to - from) / length) * 100}%` }}
              aria-label={`${active ? 'Остановить отрывок ' : 'Слушать отрывок '}${range} · ${label}`}
              title={range}
              aria-pressed={active}
              onClick={() => onExcerpt([from, to])}
            />
          );
        })}
      </div>
      <span className={cx('text-right text-xs tabular-nums', playing ? 'font-medium text-fg' : 'text-dim')}>
        {playing ? clock(preview.at) : clock(length)}
      </span>
    </div>
  );
}

/** Single-track scrub bar shown whenever a file is playing without an active waveform comparison. */
function ScrubBar({
  preview,
  row,
  onStop,
  onSeek,
}: {
  preview: PreviewState;
  row?: DeckRow;
  onStop: () => void;
  onSeek: (at: number) => void;
}) {
  const total = preview.duration || row?.duration_s || 0;
  const pct = total > 0 ? Math.min(100, Math.max(0, (preview.at / total) * 100)) : 0;
  return (
    <div className="flex items-center gap-2.5">
      <button
        type="button"
        onClick={onStop}
        aria-label="Пауза"
        className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-accent text-on-accent"
      >
        <Icon name="pause" size={14} filled />
      </button>
      <span className="w-9 shrink-0 text-right text-xs tabular-nums text-fg">{clock(preview.at)}</span>
      <input
        type="range"
        min={0}
        max={total > 0 ? Math.round(total * 10) : 100}
        step={1}
        value={total > 0 ? Math.min(Math.round(total * 10), Math.round(preview.at * 10)) : 0}
        disabled={total <= 0 || !!preview.excerpt}
        aria-label={`Перемотать${row ? ` · ${row.title}` : ''}`}
        aria-valuetext={clock(preview.at)}
        className="hm-range !h-8 min-w-0 flex-1"
        style={{ '--p': `${pct}%` } as CSSProperties}
        onChange={(e) => onSeek(e.currentTarget.valueAsNumber / 10)}
      />
      <span className="w-9 shrink-0 text-xs tabular-nums text-muted">{total > 0 ? clock(total) : '–:––'}</span>
    </div>
  );
}

/** Pinned preview & A/B audio comparison dock anchored above the FindFile footer so seeking is always visible. */
export function FindFileDeck({
  desktop,
  main,
  other,
  reversed,
  comparing,
  result,
  comparisonError,
  comparisonLoading,
  onRetryComparison,
  preview,
  previewRow,
  volume,
  onVolume,
  onStop,
  onPlayAt,
  onExcerpt,
  onSeekActive,
}: {
  desktop: boolean;
  main?: DeckRow;
  other?: DeckRow;
  reversed: boolean;
  comparing: boolean;
  result: FileComparisonOut | null;
  comparisonError?: string;
  comparisonLoading: boolean;
  onRetryComparison: () => void;
  preview: PreviewState | null;
  previewRow?: DeckRow;
  volume: number;
  onVolume: (v: number) => void;
  onStop: () => void;
  onPlayAt: (ref: string, at?: number) => void;
  onExcerpt: (ref: string, part: Interval) => void;
  onSeekActive: (at: number) => void;
}) {
  const [collapsed, setCollapsed] = useState(false);

  if (!comparing && !preview) return null;

  const verdict = result ? (VERDICT_LABEL[result.verdict] ?? VERDICT_LABEL.unknown) : null;
  const activeInPair = main && other && preview && (preview.ref === main.ref || preview.ref === other.ref);
  const switchTarget = activeInPair ? (preview.ref === main.ref ? other : main) : null;
  const switchToMain = switchTarget?.ref === main?.ref;

  function renderWave(file: DeckRow, index: 'mine' | 'other', data: FileComparisonOut, isMainLane: boolean) {
    const label = isMainLane ? 'Основной файл' : 'Файл для сравнения';
    const lanePreview = preview?.ref === file.ref ? preview : null;
    const length = data.length[index];
    return (
      <WaveLane
        label={label}
        main={isMainLane}
        bars={data.peaks[index]}
        length={length}
        marks={data.gaps.map((gap) => (index === 'mine' ? [gap.at, gap.to] : [gap.other_at, gap.other_to]))}
        preview={lanePreview}
        onToggle={() => {
          if (lanePreview) {
            onStop();
          } else {
            const startAt = preview && !preview.excerpt ? Math.min(preview.at, Math.max(0, length - 0.5)) : undefined;
            onPlayAt(file.ref, startAt);
          }
        }}
        onSeek={(at) => onPlayAt(file.ref, at)}
        onExcerpt={(part) => onExcerpt(file.ref, part)}
      />
    );
  }

  return (
    <section
      aria-label={comparing ? 'Сравнение по звуку' : 'Прослушивание'}
      className="shrink-0 space-y-1.5 border-t border-line bg-raised/70 px-3 py-2 backdrop-blur-md sm:px-4 sm:py-2.5"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          {comparing ? (
            <>
              <span className={cx('truncate text-xs font-semibold', verdict ? verdict.tone : 'text-fg')}>
                {verdict ? verdict.text : 'Сравнение по звуку'}
              </span>
              {preview?.excerpt && <span className="shrink-0 text-xs tabular-nums text-muted">{clock(preview.at)}</span>}
            </>
          ) : (
            <span className="truncate text-xs font-medium text-fg">
              {previewRow ? `${previewRow.title} · ${previewRow.artist}` : 'Прослушивание'}
            </span>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {result && switchTarget && preview && !preview.excerpt && (
            <button
              type="button"
              onClick={() => onPlayAt(switchTarget.ref, preview.at)}
              className="inline-flex h-7 items-center gap-1 rounded-full bg-fg/10 px-2.5 text-[11px] font-semibold text-fg transition hover:bg-fg/18 active:scale-[0.98]"
              title="Слушать эту же секунду в другом файле"
            >
              <Icon name={switchToMain ? 'star' : 'search'} size={12} filled={switchToMain} className={switchToMain ? 'text-warn' : 'text-muted'} />
              <span className="tabular-nums">с {clock(preview.at)}</span>
            </button>
          )}
          {desktop && <CompactVolume value={volume} onChange={onVolume} />}
          {comparing && (
            <button
              type="button"
              onClick={() => setCollapsed((v) => !v)}
              aria-label={collapsed ? 'Развернуть сравнение' : 'Свернуть сравнение'}
              aria-expanded={!collapsed}
              className="flex h-7 w-7 items-center justify-center rounded-full text-muted transition hover:bg-fg/10 hover:text-fg"
            >
              <Icon name="down" size={16} className={cx('transition-transform', collapsed && 'rotate-180')} />
            </button>
          )}
        </div>
      </div>

      {comparing && !collapsed ? (
        result && main && other ? (
          <div className="space-y-1">
            {renderWave(main, reversed ? 'other' : 'mine', result, true)}
            {renderWave(other, reversed ? 'mine' : 'other', result, false)}
            {preview && preview.ref !== main.ref && preview.ref !== other.ref && (
              <div className="pt-1">
                <ScrubBar preview={preview} row={previewRow} onStop={onStop} onSeek={onSeekActive} />
              </div>
            )}
          </div>
        ) : comparisonError && !comparisonLoading ? (
          <div className="space-y-1.5">
            {preview && <ScrubBar preview={preview} row={previewRow} onStop={onStop} onSeek={onSeekActive} />}
            <div className="flex flex-wrap items-center gap-2 text-xs text-danger" role="alert">
              {comparisonError}
              <Button small onClick={onRetryComparison}>Повторить</Button>
            </div>
          </div>
        ) : (
          <div className="space-y-1.5">
            {preview && <ScrubBar preview={preview} row={previewRow} onStop={onStop} onSeek={onSeekActive} />}
            <div role="status" aria-label="Сравниваем файлы" className="flex items-center gap-2 py-0.5 text-xs text-muted">
              <Spinner size={14} /> Строим волны для сравнения…
            </div>
          </div>
        )
      ) : preview ? (
        <ScrubBar preview={preview} row={previewRow} onStop={onStop} onSeek={onSeekActive} />
      ) : null}
    </section>
  );
}
