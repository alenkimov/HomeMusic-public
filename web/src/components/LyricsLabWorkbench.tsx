import { useEffect, useState } from 'react';
import { api } from '../api/client';
import { Icon } from './Icon';
import { KaraokeCompareColumn, LabTimingLayersBar, fmtClockMs } from './LyricsLabStage';
import { ServiceBadge } from './ServiceBadge';
import { Badge, Button, Cover, Loading, Segmented, Spinner, cx } from './ui';
import { toggle } from '../lib/listen';
import { KIND_LABEL, type LabSearchHit, type LabVerdict, type LyricLabItem, type LyricLabOverview } from '../lib/lyrics';
import { invalidateLyrics } from '../lib/trackLyrics';
import { attempt, confirmDialog, toast } from '../lib/ui';

export type BucketFilter = 'all' | 'locked_synced' | 'timing_conflict' | 'wrong_lyrics' | 'edge_ads' | 'custom';

const BUCKET_CHIPS: readonly [BucketFilter, string][] = [
  ['all', 'Все'],
  ['locked_synced', 'Построчный → Пословный'],
  ['timing_conflict', 'Конфликт таймингов'],
  ['wrong_lyrics', 'Чужой текст'],
  ['edge_ads', 'Реклама на краях'],
  ['custom', 'Вручную'],
];

export function useLabTrackSearch() {
  const [searchQ, setSearchQ] = useState('');
  const [searchHits, setSearchHits] = useState<LabSearchHit[]>([]);
  const [searching, setSearching] = useState(false);

  useEffect(() => {
    const q = searchQ.trim();
    if (q.length < 2) return;
    const ctrl = new AbortController();
    const t = window.setTimeout(() => {
      api.lyricsLabSearchTracks(q, ctrl.signal)
        .then((hits) => {
          if (!ctrl.signal.aborted) {
            setSearchHits(hits);
            setSearching(false);
          }
        })
        .catch((err) => {
          if (!ctrl.signal.aborted) {
            console.debug('lab track search failed', err);
            setSearching(false);
          }
        });
    }, 220);
    return () => {
      ctrl.abort();
      window.clearTimeout(t);
    };
  }, [searchQ]);

  const onSearchChange = (v: string) => {
    setSearchQ(v);
    if (v.trim().length < 2) {
      setSearchHits([]);
      setSearching(false);
    } else {
      setSearching(true);
    }
  };

  const clearSearch = () => {
    setSearchQ('');
    setSearchHits([]);
    setSearching(false);
  };

  return { searchQ, searching, visibleHits: searchQ.trim().length >= 2 ? searchHits : [], onSearchChange, clearSearch };
}

export function useLyricsLabActions({
  setData,
  onAddedCustom,
}: {
  setData: (next: LyricLabOverview) => void;
  onAddedCustom: (trackId: number) => void;
}) {
  const [busyAction, setBusyAction] = useState<string | null>(null);

  const runAction = async <T,>(key: string, fn: () => Promise<T>, onOk?: (v: T) => void) => {
    setBusyAction(key);
    const v = await attempt(fn);
    setBusyAction(null);
    if (v) onOk?.(v);
  };

  const startStand = async (reset = false) => {
    if (reset && !(await confirmDialog({
      title: 'Пересобрать стенд из 40 треков?',
      body: 'Текущая подборка по 4 корзинам будет собрана заново. Треки, добавленные вручную через поиск, останутся.',
      okLabel: 'Пересобрать',
    }))) return;
    await runAction(reset ? 'reset' : 'run', () => api.lyricsLabRun({ per_bucket: 10, reset }), (r) => {
      setData(r);
      toast('Стенд запущен — треки проверяются в фоне', 'success');
    });
  };

  const addCustomTrack = (hit: LabSearchHit) => runAction(`add:${hit.track_id}`, () => api.lyricsLabAddTrack(hit.track_id), (r) => {
    setData(r);
    onAddedCustom(hit.track_id);
    toast(`Добавлен на стенд: ${hit.artist} — ${hit.title}`, 'success');
  });

  const markVerdict = (item: LyricLabItem, next: 'good' | 'keep_old' | 'both_bad') => {
    const isKeepOld = next === 'keep_old' && (item.verdict === 'keep_old' || item.verdict === 'bad');
    const target: LabVerdict | null = item.verdict === next || isKeepOld ? null : next;
    void runAction(`verdict:${item.track_id}`, () => api.lyricsLabVerdict(item.track_id, target), setData);
  };

  const pickTiming = (item: LyricLabItem, timingId: number) => runAction(`timing:${item.track_id}`, () => api.lyricsLabPickTiming(item.track_id, timingId), (r) => {
    setData(r);
    toast('Слой караоке переключён в «Стало» для прослушивания', 'success');
  });

  const applyOne = (item: LyricLabItem) => runAction(`apply:${item.track_id}`, () => api.lyricsLabApply(item.track_id), (r) => {
    invalidateLyrics();
    setData(r);
    toast('Эталон применён к треку', 'success');
  });

  const applyBatch = async (includeUnreviewed: boolean) => {
    if (includeUnreviewed && !(await confirmDialog({
      title: 'Применить все готовые треки стенда?',
      body: 'Обновятся все готовые треки на стенде, кроме отмеченных «Было лучше» и «Оба мимо».',
      okLabel: 'Применить все',
    }))) return;
    await runAction(includeUnreviewed ? 'batch-all' : 'batch-good', () => api.lyricsLabApplyBatch(includeUnreviewed), (r) => {
      invalidateLyrics();
      setData(r);
      toast('Проверенные тексты применены в медиатеку', 'success');
    });
  };

  const toggleAutoV2 = async (enabled: boolean) => {
    if (enabled && !(await confirmDialog({
      title: 'Включить автоэталон v2 для всей медиатеки?',
      body: 'Новые треки будут сразу проходить через судью текстов и очистку рекламы, фоновый GPU-анализ разблокирует обновление построчных треков до пословного караоке MMS_FA, а у обычных слушателей в плеере останется лаконичное окно «Свой текст».',
      okLabel: 'Включить для всех',
    }))) return;
    await runAction('auto-v2', () => api.lyricsLabAutoV2(enabled), (r) => {
      invalidateLyrics();
      setData(r);
      toast(enabled ? 'Автоэталон v2 включён — фоновое обновление караоке запущено' : 'Автоэталон v2 переведён обратно в теневой режим', 'success');
    });
  };

  return { busyAction, startStand, addCustomTrack, markVerdict, pickTiming, applyOne, applyBatch, toggleAutoV2 };
}

export function LabSummaryCards({
  data,
  isRunning,
  busyAction,
  onToggleAutoV2,
}: {
  data: LyricLabOverview;
  isRunning: boolean;
  busyAction: string | null;
  onToggleAutoV2: (enabled: boolean) => void;
}) {
  const wordPct = data.stats.total_filed > 0 ? Math.round((data.stats.word_count / data.stats.total_filed) * 100) : 0;
  const totalLab = data.items.length;
  const donePct = totalLab > 0 ? Math.round((data.ready_count / totalLab) * 100) : 0;

  return (
    <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
      <div className="card p-3.5">
        <div className="text-xs text-muted">Пословное караоке в медиатеке</div>
        <div className="mt-1 text-xl font-bold tabular-nums">
          {data.stats.word_count.toLocaleString('ru-RU')}{' '}
          <span className="text-sm font-normal text-muted">
            из {data.stats.total_filed.toLocaleString('ru-RU')} ({wordPct}%)
          </span>
        </div>
        <div className="mt-1 text-xs tabular-nums text-dim">
          по строкам {data.stats.synced_count.toLocaleString('ru-RU')} · без тайминга {data.stats.plain_count.toLocaleString('ru-RU')}
        </div>
      </div>

      <div className="card p-3.5">
        <div className="text-xs text-muted">Готовы к доразметке MMS_FA</div>
        <div className="mt-1 text-xl font-bold tabular-nums text-accent">
          {data.stats.locked_synced_count.toLocaleString('ru-RU')} <span className="text-sm font-normal text-muted">треков</span>
        </div>
        <div className="mt-1 text-xs text-dim">Текст уже подтверждён голосом, ждут пословных меток</div>
      </div>

      <div className="card p-3.5">
        <div className="text-xs text-muted">Вердикты на стенде</div>
        <div className="mt-1 flex flex-wrap items-baseline gap-1.5 text-xl font-bold tabular-nums">
          <span>
            {data.ready_count} <span className="text-sm font-normal text-muted">из {totalLab}</span>
          </span>
          <Badge tone="accent">Точно: {data.good_count}</Badge>
          {(data.keep_old_count ?? 0) > 0 && <Badge tone="warn">Было лучше: {data.keep_old_count}</Badge>}
          {(data.both_bad_count ?? 0) > 0 && <Badge tone="warn">Оба мимо: {data.both_bad_count}</Badge>}
        </div>
        <div className="mt-1 text-xs text-dim">
          {isRunning ? `В очереди: ${data.queued_count} (${donePct}%)` : 'Фоновая очередь свободна'}
        </div>
      </div>

      <div className="card flex flex-col justify-between gap-2 p-3.5">
        <div className="flex items-start justify-between gap-2">
          <div>
            <div className="text-xs text-muted">Режим для всех слушателей</div>
            <div className="mt-0.5 text-sm font-semibold">
              {data.auto_v2 ? 'Автоэталон v2 включён' : 'Теневой стенд (безопасно)'}
            </div>
          </div>
          <Badge tone={data.auto_v2 ? 'accent' : 'muted'}>{data.auto_v2 ? 'Активен' : 'Тест'}</Badge>
        </div>
        <Button
          small
          variant={data.auto_v2 ? 'secondary' : 'primary'}
          busy={busyAction === 'auto-v2'}
          disabled={busyAction !== null}
          onClick={() => onToggleAutoV2(!data.auto_v2)}
        >
          {data.auto_v2 ? 'Вернуть в теневой режим' : 'Включить для всей базы'}
        </Button>
      </div>
    </div>
  );
}

export function LabStandToolbar({
  data,
  isRunning,
  busyAction,
  bucket,
  searchQ,
  searching,
  visibleHits,
  onBucketChange,
  onSearchChange,
  onStartStand,
  onApplyBatch,
  onAddCustomTrack,
}: {
  data: LyricLabOverview;
  isRunning: boolean;
  busyAction: string | null;
  bucket: BucketFilter;
  searchQ: string;
  searching: boolean;
  visibleHits: LabSearchHit[];
  onBucketChange: (b: BucketFilter) => void;
  onSearchChange: (q: string) => void;
  onStartStand: (reset: boolean) => void;
  onApplyBatch: (includeUnreviewed: boolean) => void;
  onAddCustomTrack: (hit: LabSearchHit) => void;
}) {
  const totalLab = data.items.length;
  const donePct = totalLab > 0 ? Math.round((data.ready_count / totalLab) * 100) : 0;

  return (
    <div className="card space-y-3 p-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <Button small variant={totalLab === 0 ? 'primary' : 'secondary'} icon="sparkle" busy={busyAction === 'run'} disabled={busyAction !== null} onClick={() => onStartStand(false)}>
            {totalLab === 0 ? 'Собрать 40 треков по корзинам' : 'Дособрать 40 треков'}
          </Button>
          {totalLab > 0 && (
            <Button small icon="refresh" busy={busyAction === 'reset'} disabled={busyAction !== null} onClick={() => onStartStand(true)}>
              Пересобрать
            </Button>
          )}
          {data.good_count > 0 && (
            <Button small variant="primary" icon="check" busy={busyAction === 'batch-good'} disabled={busyAction !== null} onClick={() => onApplyBatch(false)}>
              Применить «Точно» ({data.good_count})
            </Button>
          )}
          {data.ready_count > 0 && (
            <Button small busy={busyAction === 'batch-all'} disabled={busyAction !== null} onClick={() => onApplyBatch(true)}>
              Применить все готовые ({data.ready_count - data.bad_count})
            </Button>
          )}
        </div>

        <div className="relative min-w-[260px] flex-1 sm:max-w-sm">
          <input
            type="search"
            className="input w-full pr-8 text-sm"
            placeholder="Проверить любой трек медиатеки…"
            aria-label="Поиск трека для добавления на стенд"
            value={searchQ}
            onChange={(e) => onSearchChange(e.target.value)}
          />
          {searching && (
            <span className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 text-muted">
              <Spinner size={15} />
            </span>
          )}
          {visibleHits.length > 0 && (
            <ul className="absolute left-0 right-0 top-full z-30 mt-1 max-h-72 overflow-y-auto rounded-2xl border border-line bg-surface p-1 shadow-xl">
              {visibleHits.map((hit) => (
                <li key={hit.track_id}>
                  <button
                    type="button"
                    disabled={busyAction !== null}
                    onClick={() => onAddCustomTrack(hit)}
                    className="flex min-h-11 w-full items-center justify-between gap-2 rounded-xl px-3 py-2 text-left text-sm hover:bg-fg/10"
                  >
                    <span className="min-w-0 flex-1 truncate">
                      <span className="font-semibold">{hit.title}</span>
                      <span className="text-muted"> — {hit.artist}</span>
                    </span>
                    <span className="shrink-0 text-xs text-muted">{hit.in_lab ? 'обновить' : KIND_LABEL[hit.kind]}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {isRunning && (
        <div className="space-y-1.5 rounded-xl bg-accent/10 px-3 py-2 text-xs">
          <div className="flex items-center justify-between gap-2">
            <span className="flex items-center gap-2 font-medium text-fg">
              <Spinner size={14} /> Идёт теневая сверка сервисов и пословная разметка MMS_FA на видеокарте…
            </span>
            <span className="tabular-nums text-accent">{data.ready_count} / {totalLab}</span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-fg/10">
            <div className="h-full rounded-full bg-accent transition-[width] duration-300" style={{ width: `${donePct}%` }} />
          </div>
        </div>
      )}

      <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Корзины проблем">
        {BUCKET_CHIPS.map(([id, label]) => {
          const count = id === 'all' ? data.items.length : data.items.filter((x: LyricLabItem) => x.bucket === id).length;
          if (id === 'custom' && count === 0) return null;
          const on = bucket === id;
          return (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={on}
              onClick={() => onBucketChange(id)}
              className={cx(
                'inline-flex min-h-9 items-center gap-1.5 rounded-full px-3.5 text-xs font-medium transition-colors',
                on ? 'bg-fg text-bg' : 'bg-fg/[0.07] text-muted hover:bg-fg/12 hover:text-fg',
              )}
            >
              <span>{label}</span>
              <span className={cx('tabular-nums', on ? 'text-bg/75' : 'text-dim')}>{count}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

export function LabTrackQueue({
  items,
  activeTrackId,
  playingTrackRef,
  isPlaying,
  onSelect,
}: {
  items: LyricLabItem[];
  activeTrackId: number | null;
  playingTrackRef: string | null | undefined;
  isPlaying: boolean;
  onSelect: (trackId: number) => void;
}) {
  return (
    <aside className="card max-h-[76dvh] overflow-y-auto p-2" aria-label="Треки на стенде">
      <ul className="space-y-1">
        {items.map((it) => {
          const selected = activeTrackId === it.track_id;
          const playingThis = playingTrackRef === it.card.ref && isPlaying;
          return (
            <li key={it.track_id}>
              <button
                type="button"
                onClick={() => onSelect(it.track_id)}
                className={cx(
                  'flex w-full items-center gap-2.5 rounded-xl p-2 text-left transition-colors',
                  selected ? 'bg-accent/15 ring-1 ring-accent/45' : 'hover:bg-fg/[0.06]',
                )}
              >
                <Cover src={it.card.cover_small_url ?? it.card.cover_url} size={44} className="shrink-0 rounded-lg" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    {playingThis && <Icon name="volume" size={14} className="shrink-0 text-accent" />}
                    <span className="truncate text-sm font-semibold">{it.card.title}</span>
                  </div>
                  <div className="truncate text-xs text-muted">{it.card.artist}</div>
                  <div className="mt-1 flex flex-wrap items-center gap-1 text-[11px]">
                    <span className="rounded bg-fg/10 px-1.5 py-0.5 text-muted">{it.bucket_title}</span>
                    {it.status === 'ready' ? (
                      <span className="tabular-nums text-accent">{KIND_LABEL[it.before_kind]} → {KIND_LABEL[it.after_kind]}</span>
                    ) : it.status === 'error' ? (
                      <span className="text-danger">ошибка</span>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-muted"><Spinner size={11} /> проверяю…</span>
                    )}
                  </div>
                </div>
                <div className="flex shrink-0 flex-col items-end gap-1 text-xs">
                  {it.applied && <span className="rounded-full bg-accent/20 px-2 py-0.5 text-[10px] font-semibold text-accent">В базе</span>}
                  {it.verdict === 'good' && <span className="text-accent" title="Стало точно">✓</span>}
                  {(it.verdict === 'keep_old' || it.verdict === 'bad') && <span className="text-warn" title="Было лучше">←</span>}
                  {it.verdict === 'both_bad' && <span className="text-danger" title="Оба мимо">✕</span>}
                </div>
              </button>
            </li>
          );
        })}
      </ul>
    </aside>
  );
}

export function LabTrackInspector({
  item,
  activeIsCurrent,
  activeIsPlaying,
  liveMs,
  desktop,
  mobileSide,
  busyAction,
  onMobileSideChange,
  onSelectNext,
  onPlayAtPreview,
  onSeekRelative,
  onMarkVerdict,
  onPickTiming,
  onApplyOne,
}: {
  item: LyricLabItem;
  activeIsCurrent: boolean;
  activeIsPlaying: boolean;
  liveMs: number;
  desktop: boolean;
  mobileSide: 'after' | 'before';
  busyAction: string | null;
  onMobileSideChange: (side: 'after' | 'before') => void;
  onSelectNext: (dir: -1 | 1) => void;
  onPlayAtPreview: (it: LyricLabItem, atMs?: number) => void;
  onSeekRelative: (deltaS: number) => void;
  onMarkVerdict: (it: LyricLabItem, next: 'good' | 'keep_old' | 'both_bad') => void;
  onPickTiming: (it: LyricLabItem, timingId: number) => void;
  onApplyOne: (it: LyricLabItem) => void;
}) {
  return (
    <section className="space-y-3">
      <div className="card space-y-3 p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            <Cover src={item.card.cover_url} size={56} className="shrink-0 rounded-xl" />
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="truncate text-lg font-bold">{item.card.title}</h2>
                <Badge tone="muted">{item.bucket_title}</Badge>
                {item.applied && <Badge tone="accent">Уже применено в плеере</Badge>}
              </div>
              <div className="truncate text-sm text-muted">
                {item.card.artist}
                {item.card.album_title ? ` · ${item.card.album_title}` : ''}
              </div>
              {item.summary && <div className="mt-1 text-xs font-medium text-accent">{item.summary}</div>}
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <Button small variant="ghost" onClick={() => onSelectNext(-1)} aria-label="Предыдущий трек стенда">← Пред.</Button>
            <Button small variant="ghost" onClick={() => onSelectNext(1)} aria-label="Следующий трек стенда">След. →</Button>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2.5 border-t border-line/60 pt-3">
          <div className="flex flex-wrap items-center gap-2">
            <Button small variant="primary" icon="play" onClick={() => onPlayAtPreview(item)}>
              Слушать с куплета ({fmtClockMs(item.preview_ms)})
            </Button>
            {activeIsCurrent && (
              <>
                <Button small icon={activeIsPlaying ? 'pause' : 'play'} onClick={() => toggle()}>
                  {activeIsPlaying ? 'Пауза' : 'Играть'}
                </Button>
                <Button small variant="ghost" onClick={() => onSeekRelative(-5)}>−5 с</Button>
                <Button small variant="ghost" onClick={() => onSeekRelative(10)}>+10 с</Button>
                <span className="px-1 text-xs font-semibold tabular-nums text-accent">{fmtClockMs(liveMs)}</span>
              </>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button small variant={item.verdict === 'good' ? 'primary' : 'secondary'} icon="check" busy={busyAction === `verdict:${item.track_id}`} disabled={busyAction !== null || item.status !== 'ready'} onClick={() => onMarkVerdict(item, 'good')}>
              Стало точно
            </Button>
            <Button small variant={item.verdict === 'keep_old' || item.verdict === 'bad' ? 'danger' : 'secondary'} busy={busyAction === `verdict:${item.track_id}`} disabled={busyAction !== null || item.status !== 'ready'} onClick={() => onMarkVerdict(item, 'keep_old')} title="Старый вариант в плеере попадал лучше — не трогать его">
              ← Было лучше
            </Button>
            <Button small variant={item.verdict === 'both_bad' ? 'danger' : 'secondary'} icon="x" busy={busyAction === `verdict:${item.track_id}`} disabled={busyAction !== null || item.status !== 'ready'} onClick={() => onMarkVerdict(item, 'both_bad')} title="И старый, и новый тайминг рассинхронены">
              Оба мимо
            </Button>
            <Button small variant="outline" busy={busyAction === `apply:${item.track_id}`} disabled={busyAction !== null || item.status !== 'ready' || item.applied} onClick={() => onApplyOne(item)}>
              {item.applied ? 'Применено' : 'Применить к треку'}
            </Button>
          </div>
        </div>

        {item.after_text_sources.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted">
            <span>Слова подтвердили:</span>
            {item.after_text_sources.map((src) => (
              <span key={src} className="rounded-full bg-fg/[0.07] px-2.5 py-0.5 text-fg"><ServiceBadge service={src} /></span>
            ))}
            <span className="text-dim">·</span>
            <span>Тайминг: <strong className="text-fg">{item.after_timing_title}</strong></span>
          </div>
        )}

        <LabTimingLayersBar timings={item.timings ?? []} busy={busyAction !== null} onPick={(tid) => onPickTiming(item, tid)} />

        {item.stripped_ads.length > 0 && (
          <div className="rounded-xl border border-danger/30 bg-danger/10 px-3 py-2 text-xs">
            <div className="font-semibold text-danger">Срезанный рекламный мусор и водяные знаки ({item.stripped_ads.length}):</div>
            <ul className="mt-1 space-y-0.5 text-fg/75">
              {item.stripped_ads.map((ad, idx) => (
                <li key={idx} className="line-through decoration-danger/80">{ad}</li>
              ))}
            </ul>
          </div>
        )}
      </div>

      {!desktop && (
        <Segmented
          label="Режим сравнения"
          value={mobileSide}
          onChange={onMobileSideChange}
          options={[
            { value: 'after', label: `Стало (${KIND_LABEL[item.after_kind]})` },
            { value: 'before', label: `Было (${KIND_LABEL[item.before_kind]})` },
          ]}
        />
      )}

      {item.status !== 'ready' ? (
        <div className="card py-16">
          <Loading text="Собираю источники, сверяю с голосом и строю пословное караоке…" />
        </div>
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {(desktop || mobileSide === 'before') && (
            <KaraokeCompareColumn
              title="Было в плеере" accent={false} kind={item.before_kind} sourceTitle={item.before_source_title}
              vocalMatch={item.before_vocal_match} driftIqrMs={item.before_drift_iqr_ms} offsetMs={item.before_offset_ms}
              lines={item.before_lines ?? null} plain={item.before_plain ?? null}
              liveMs={activeIsCurrent ? liveMs : item.preview_ms} followLive={activeIsCurrent}
              onSeekLine={(lineMs) => onPlayAtPreview(item, lineMs)}
            />
          )}
          {(desktop || mobileSide === 'after') && (
            <KaraokeCompareColumn
              title="Стало (Эталон v2)" accent kind={item.after_kind} sourceTitle={item.after_timing_title}
              vocalMatch={item.after_vocal_match} driftIqrMs={item.after_drift_iqr_ms} offsetMs={item.after_offset_ms}
              lines={item.after_lines ?? null} plain={item.after_plain ?? null}
              liveMs={activeIsCurrent ? liveMs : item.preview_ms} followLive={activeIsCurrent}
              onSeekLine={(lineMs) => onPlayAtPreview(item, lineMs)}
            />
          )}
        </div>
      )}
    </section>
  );
}
