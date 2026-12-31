import { useState } from 'react';
import { api } from '../api/client';
import type { AudioIntelStatusOut, TidyTab } from '../api/types';
import { useHubEvent } from '../lib/events';
import { fmtWhen, pctLabel } from '../lib/format';
import { useInterval } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Icon } from './Icon';
import { ProgressBar, Spinner, cx } from './ui';

const num = (n: number) => n.toLocaleString('ru-RU');

function etaLabel(minutes: number | null | undefined): string | null {
  if (!minutes || minutes <= 0) return null;
  if (minutes < 60) return `≈ ${minutes} мин`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `≈ ${hours} ч`;
  const days = Math.floor(hours / 24);
  const remH = hours % 24;
  return remH ? `≈ ${days} д ${remH} ч` : `≈ ${days} д`;
}

function StateBadge({ state }: { state: AudioIntelStatusOut['state'] }) {
  if (state === 'working') {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-accent/15 px-2.5 py-0.5 text-[11px] font-semibold text-accent">
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />
        Идёт разбор
      </span>
    );
  }
  if (state === 'paused_gpu') {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-warn/15 px-2.5 py-0.5 text-[11px] font-semibold text-warn">
        <span className="h-1.5 w-1.5 rounded-full bg-warn" />
        Уступила GPU
      </span>
    );
  }
  if (state === 'done') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-fg/10 px-2.5 py-0.5 text-[11px] font-medium text-muted">
        <Icon name="check" size={11} stroke={2.5} />
        Готово
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full bg-fg/8 px-2.5 py-0.5 text-[11px] font-medium text-muted">
      <span className="h-1.5 w-1.5 rounded-full bg-dim" />
      Ожидание
    </span>
  );
}

function MiniProgress({ title, done, total }: { title: string; done: number; total: number }) {
  const complete = done >= total && total > 0;
  const ratio = total > 0 ? Math.min(1, done / total) : 0;
  return (
    <div className="py-2 sm:px-4 sm:py-0 first:sm:pl-0 last:sm:pr-0">
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="truncate text-muted">{title}</span>
        {complete ? (
          <span className="shrink-0 tabular-nums text-muted">
            <span className="text-accent">✓</span> {num(total)}
          </span>
        ) : (
          <span className="shrink-0 tabular-nums text-fg/90">
            {num(done)} <span className="text-dim">/ {num(total)}</span>
            <span className="ml-1.5 text-[11px] text-muted">{pctLabel(done, total)}</span>
          </span>
        )}
      </div>
      {!complete && (
        <div className="mt-1.5 h-1 w-full overflow-hidden rounded-full bg-fg/10">
          <div
            className="h-full rounded-full bg-accent transition-[width] duration-300"
            style={{ width: `${Math.round(ratio * 1000) / 10}%` }}
          />
        </div>
      )}
    </div>
  );
}

function AudioDiscoveryChips({ d, onPick }: { d: AudioIntelStatusOut; onPick: (tab: TidyTab, fix: string) => void }) {
  const hasAny =
    d.aligned_count > 0 ||
    d.whisper_count > 0 ||
    d.instrumental_count > 0 ||
    d.wrong_lyrics_open > 0 ||
    d.censored_audio_open > 0 ||
    d.truncated_audio_open > 0;
  if (!hasAny) return null;
  return (
    <div className="flex flex-wrap gap-1.5 text-xs">
      {d.aligned_count > 0 && (
        <span className="inline-flex items-center gap-1 rounded-full bg-fg/8 px-2.5 py-1 text-fg/90">
          <Icon name="check" size={11} className="text-accent" />
          Караоке <span className="tabular-nums text-muted">{num(d.aligned_count)}</span>
        </span>
      )}
      {d.whisper_count > 0 && (
        <span className="inline-flex items-center gap-1 rounded-full bg-fg/8 px-2.5 py-1 text-fg/90">
          Распознано <span className="tabular-nums text-muted">{num(d.whisper_count)}</span>
        </span>
      )}
      {d.instrumental_count > 0 && (
        <span className="inline-flex items-center gap-1 rounded-full bg-fg/8 px-2.5 py-1 text-fg/90">
          Без слов <span className="tabular-nums text-muted">{num(d.instrumental_count)}</span>
        </span>
      )}
      {d.wrong_lyrics_open > 0 && (
        <button
          type="button"
          onClick={() => onPick('lyrics', 'wrong_lyrics')}
          className="inline-flex items-center gap-1 rounded-full bg-warn/15 px-2.5 py-1 font-medium text-warn transition hover:bg-warn/25"
        >
          Не тот текст <span className="tabular-nums">{num(d.wrong_lyrics_open)}</span>
        </button>
      )}
      {d.censored_audio_open > 0 && (
        <button
          type="button"
          onClick={() => onPick('tracks', 'censored_audio')}
          className="inline-flex items-center gap-1 rounded-full bg-danger/15 px-2.5 py-1 font-medium text-danger transition hover:bg-danger/25"
        >
          Цензура в аудио <span className="tabular-nums">{num(d.censored_audio_open)}</span>
        </button>
      )}
      {d.truncated_audio_open > 0 && (
        <button
          type="button"
          onClick={() => onPick('tracks', 'truncated_audio')}
          className="inline-flex items-center gap-1 rounded-full bg-warn/15 px-2.5 py-1 font-medium text-warn transition hover:bg-warn/25"
        >
          Обрезанный файл <span className="tabular-nums">{num(d.truncated_audio_open)}</span>
        </button>
      )}
    </div>
  );
}

/** Live GPU audio intelligence card inside «Наведение порядка»: vocal/Whisper progress, moods, BPM/Key,
 * current track being analyzed, GPU yield status (games), and clickable counts of live discoveries. */
export function AudioIntelPanel({ onPick }: { onPick: (tab: TidyTab, fix: string) => void }) {
  const q = useHubQuery({
    queryKey: qk.tidy.audioStatus(),
    queryFn: (s) => api.tidyAudioStatus(s),
    keep: 'audio-status',
  });
  const [collapsed, setCollapsed] = useState<boolean | null>(null);

  useHubEvent('audio_intel', () => q.reload(true));
  useHubEvent('tidy', () => q.reload(true));
  useInterval(() => {
    if (q.data?.enabled && q.data.state !== 'done') q.reload(true);
  }, 15_000);

  const d = q.data;
  if (!d || !d.enabled || d.total_files === 0) return null;

  const isOpen = collapsed !== null ? !collapsed : d.state !== 'done';
  const vocalRatio = Math.min(1, d.vocal_done / d.total_files);
  const eta = etaLabel(d.eta_minutes);

  return (
    <section
      aria-label="Анализ медиатеки на видеокарте"
      className="mt-3 rounded-2xl border border-line/70 bg-surface px-4 py-3"
    >
      <button
        type="button"
        onClick={() => setCollapsed(isOpen)}
        aria-expanded={isOpen}
        className="flex w-full items-center gap-2 text-left"
      >
        <Icon name="sparkle" size={16} className={cx('shrink-0', d.state === 'working' ? 'text-accent' : 'text-muted')} />
        <span className="min-w-0 flex-1 truncate text-[14px] font-semibold">Анализ медиатеки на видеокарте</span>
        {!isOpen && (
          <span className="hidden text-xs tabular-nums text-muted sm:inline">
            {num(d.vocal_done)} / {num(d.total_files)}
          </span>
        )}
        <StateBadge state={d.state} />
        <Icon
          name="chevron"
          size={15}
          className={cx('shrink-0 text-dim transition-transform', isOpen ? 'rotate-90' : 'rotate-0')}
        />
      </button>

      {isOpen && (
        <div className="mt-3 space-y-3">
          {d.state === 'working' && (
            <div className="flex items-center gap-2 rounded-xl bg-accent/10 px-3 py-2 text-xs">
              <Spinner size={12} className="shrink-0 text-accent" />
              <span className="min-w-0 flex-1 truncate">
                {d.current_title ? (
                  <>
                    <span className="text-muted">Разбирает: </span>
                    <span className="font-medium text-fg">
                      {d.current_artist ? `${d.current_artist} — ${d.current_title}` : d.current_title}
                    </span>
                  </>
                ) : (
                  <span className="text-muted">Анализирует вокал и текст на видеокарте…</span>
                )}
              </span>
              {d.rate_per_hour != null && d.rate_per_hour > 0 && (
                <span className="shrink-0 tabular-nums text-accent">~{Math.round(d.rate_per_hour)} тр/ч</span>
              )}
            </div>
          )}

          {d.state === 'paused_gpu' && (
            <div className="flex items-center gap-2 rounded-xl bg-warn/12 px-3 py-2 text-xs text-warn">
              <Icon name="pause" size={13} className="shrink-0" />
              <span>{d.note || 'Видеокарта занята — модели выгружены, анализ продолжится автоматически'}</span>
            </div>
          )}

          {d.state === 'idle' && d.note && (
            <p className="text-xs text-muted">{d.note}</p>
          )}

          <div>
            <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 text-xs">
              <span className="font-medium text-fg">Распознавание вокала и слов</span>
              {d.vocal_done >= d.total_files ? (
                <span className="inline-flex items-center gap-1.5 tabular-nums text-muted">
                  <Icon name="check" size={13} className="text-accent" />
                  Все {num(d.total_files)} разобраны
                </span>
              ) : (
                <span className="tabular-nums text-muted">
                  <span className="font-medium text-fg">{num(d.vocal_done)}</span> из {num(d.total_files)}
                  <span className="ml-1.5 text-dim">· {pctLabel(d.vocal_done, d.total_files)}</span>
                  {eta && d.state !== 'done' && <span className="ml-1.5">· осталось {eta}</span>}
                </span>
              )}
            </div>
            {d.vocal_done < d.total_files && (
              <ProgressBar
                value={vocalRatio}
                className="mt-2"
                label={`Распознавание вокала и слов: ${d.vocal_done} из ${d.total_files}`}
              />
            )}
          </div>

          <AudioDiscoveryChips d={d} onPick={onPick} />

          <div className="grid divide-y divide-line/50 border-t border-line/50 pt-1 sm:grid-cols-2 sm:divide-x sm:divide-y-0 sm:pt-3">
            <MiniProgress title="Настроения и контекст" done={d.moods_done} total={d.total_files} />
            <MiniProgress title="BPM и тональность" done={d.bpm_done} total={d.total_files} />
          </div>

          {d.last_at && (
            <p className="text-[11px] text-dim">
              Последний трек разобран {fmtWhen(d.last_at)} · при запуске игры GPU освобождается автоматически
            </p>
          )}
        </div>
      )}
    </section>
  );
}
