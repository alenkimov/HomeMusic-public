import type { ReactNode } from 'react';
import type { GeneratorStats, ListeningOut } from '../../api/insights';
import { BarsByDay, type DayBar } from '../../components/charts/BarsByDay';
import { Heatmap } from '../../components/charts/Heatmap';
import { SOURCE_GROUPS, seriesColor, sourceGroup } from '../../components/charts/palette';
import { ShareBar } from '../../components/charts/ShareBar';
import { ServiceText } from '../../components/ServiceBadge';
import { Notice } from '../../components/ui';
import { fmtDay, fmtNum, fmtPct, fmtStamp, fmtWhen, plural, seedKindLabel, sourceLabel, waveOriginLabel } from '../../lib/format';
import { trackLink } from '../../lib/insights';
import { navigate } from '../../lib/router';
import { Line, ScrollTable, ShowAll, trackName } from './common';

/** Shares of a code → count map, colored by rank. */
export function codeShares(map: Record<string, number>, label: (code: string) => string) {
  const entries = Object.entries(map).sort((a, b) => b[1] - a[1]);
  return entries.map(([code, value], i) => ({ id: code, label: label(code), value, color: seriesColor(i, entries.length) }));
}

/** «Своя 5 · по треку 4» */
const codeLine = (map: Record<string, number>, label: (code: string) => string) =>
  Object.entries(map).sort((a, b) => b[1] - a[1]).map(([k, v]) => `${label(k)} ${v}`).join(' · ') || '—';

function Card({ title, right, children }: { title: string; right?: ReactNode; children: ReactNode }) {
  return (
    <section className="min-w-0 rounded-2xl bg-surface p-4">
      <div className="flex items-center pb-3">
        <h2 className="flex-1 text-sm font-bold">{title}</h2>
        {right}
      </div>
      {children}
    </section>
  );
}

export function ProfileListeningExtras({ d, userId, canManage }: { d: ListeningOut; userId: number; canManage: boolean }) {
  const t = d.totals;
  const mix = d.recommendations.mix;
  const wave = d.recommendations.wave;
  const q = d.quality;

  const bars: DayBar[] = d.by_day.map((day) => {
    const values: Record<string, number> = {};
    for (const [src, n] of Object.entries(day.by_source)) values[sourceGroup(src)] = (values[sourceGroup(src)] ?? 0) + n;
    return { date: day.date, values };
  });
  const sources = d.by_source.toSorted((a, b) => b.heard - a.heard);

  return (
    <>
      {(bars.length > 0 || sources.length > 0) && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {bars.length > 0 && (
            <Card title="По дням">
              <BarsByDay days={bars} series={SOURCE_GROUPS.map((g) => ({ id: g.id, label: g.label, color: g.color }))} />
            </Card>
          )}
          {sources.length > 0 && (
            <Card title="Откуда слушали">
              <ShareBar parts={sources.map((s, i) => ({ id: s.source, label: <ServiceText text={sourceLabel(s.source)} />, value: s.heard, color: seriesColor(i, sources.length) }))} />
              <div className="mt-3">
                <ScrollTable
                  rows={sources}
                  rowKey={(r) => r.source}
                  cols={[
                    { label: 'Источник', cell: (r) => <ServiceText text={sourceLabel(r.source)} /> },
                    { label: 'Запуски', cell: (r) => fmtNum(r.launches), align: 'right' },
                    { label: 'Прослуш.', cell: (r) => fmtNum(r.heard), align: 'right' },
                    { label: 'Дослуш.', cell: (r) => fmtPct(r.finished, r.starts), align: 'right' },
                    { label: 'Ранн. проп.', cell: (r) => fmtPct(r.early_skips, r.starts), align: 'right' },
                  ]}
                />
              </div>
            </Card>
          )}
        </div>
      )}

      {d.heatmap.length > 0 && (
        <Card title="Часы по дням недели">
          <Heatmap rows={d.heatmap} />
        </Card>
      )}

      {d.discoveries.length > 0 && (
        <Card title="Открытия" right={<span className="text-xs text-muted">услышано впервые</span>}>
          <ShowAll
            items={d.discoveries}
            render={(x, i) => (
              <Line
                key={x.key ?? i}
                title={trackName(x)}
                sub={<>{fmtDay(x.first_heard_at)} · <ServiceText text={sourceLabel(x.source)} /></>}
                onClick={canManage && x.key ? () => navigate(trackLink(userId, x.key!)) : undefined}
              />
            )}
          />
        </Card>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card title="Реакции за период">
          <ul className="divide-y divide-line/50">
            <Line title="♥ поставлено" value={fmtNum(t.likes)} />
            <Line title="♥ снято" value={fmtNum(t.unlikes)} />
            <Line title="👎 трекам" value={fmtNum(t.dislikes_track)} />
            <Line title="👎 исполнителям" value={fmtNum(t.dislikes_artist)} />
            <Line title="Скачано" value={fmtNum(t.downloads)} />
          </ul>
        </Card>
        <Card title="Клиенты и устройства">
          <ShowAll
            items={d.clients}
            render={(c) => (
              <Line
                key={c.client}
                title={c.client}
                sub={`${c.devices} ${plural(c.devices, ['устройство', 'устройства', 'устройств'])} · последний раз ${fmtWhen(c.last_at) || '—'}`}
                value={`${fmtNum(c.heard)} / ${fmtNum(c.starts)}`}
              />
            )}
          />
          {d.clients.length > 0 && <p className="mt-1 text-xs text-muted">справа — прослушано / начато</p>}
        </Card>
      </div>

      {canManage && (
        <details className="group rounded-2xl bg-surface p-4">
          <summary className="cursor-pointer select-none text-sm font-bold text-fg">Подробности рекомендаций, генераторов и событий</summary>
          <div className="mt-4 space-y-5">
            <section>
              <h3 className="pb-2 text-sm font-bold">Рекомендации</h3>
              <div className="space-y-3 text-sm">
                <div>
                  <div className="font-semibold">Микс дня</div>
                  <p className="text-muted">
                    собрано {fmtNum(mix.built)}, запускал {fmtNum(mix.launched_mixes)} {plural(mix.launched_mixes, ['микс', 'микса', 'миксов'])}, {fmtNum(mix.launches)}{' '}
                    {plural(mix.launches, ['запуск', 'запуска', 'запусков'])}, {fmtNum(mix.heard)} прослушано, прижилось {fmtNum(mix.adopted)}
                  </p>
                  <p className="text-xs text-muted">
                    знакомое: начато {fmtNum(mix.familiar.started)}, прослушано {fmtNum(mix.familiar.heard)} · новое: начато {fmtNum(mix.new.started)}, прослушано{' '}
                    {fmtNum(mix.new.heard)} · ♥ {mix.likes} · 👎 {mix.dislikes}
                  </p>
                </div>
                <div>
                  <div className="font-semibold">Моя волна</div>
                  <p className="text-muted">
                    {fmtNum(wave.launches)} {plural(wave.launches, ['запуск', 'запуска', 'запусков'])}
                    {wave.restarts ? ` (+${wave.restarts} ${plural(wave.restarts, ['перезапуск', 'перезапуска', 'перезапусков'])})` : ''}: {codeLine(wave.by_origin, waveOriginLabel)}
                  </p>
                  <p className="text-xs text-muted">
                    сиды: {codeLine(wave.by_seed_kind, seedKindLabel)} · прослушано {fmtNum(wave.heard)} · прижилось {fmtNum(wave.adopted)} · ♥ {wave.likes} · 👎 {wave.dislikes}
                  </p>
                </div>
              </div>
            </section>

            <section>
              <h3 className="pb-2 text-sm font-bold">Генераторы (микс и волна)</h3>
              <ScrollTable<GeneratorStats & { list: string }>
                rows={[...mix.by_generator.map((g) => ({ ...g, list: 'Микс' })), ...wave.by_generator.map((g) => ({ ...g, list: 'Волна' }))]}
                rowKey={(r) => `${r.list}:${r.generator}`}
                cols={[
                  { label: 'Генератор', cell: (r) => r.title || r.generator },
                  { label: 'Где', cell: (r) => r.list },
                  { label: 'Предложено', cell: (r) => fmtNum(r.offered), align: 'right' },
                  { label: 'Начато', cell: (r) => fmtNum(r.started), align: 'right' },
                  { label: 'Прослуш.', cell: (r) => fmtNum(r.heard), align: 'right' },
                  { label: 'Ранн. проп.', cell: (r) => fmtNum(r.early_skips), align: 'right' },
                  { label: '♥', cell: (r) => fmtNum(r.liked), align: 'right' },
                ]}
              />
            </section>

            <section>
              <h3 className="pb-2 text-sm font-bold">Качество данных</h3>
              <div className="space-y-2">
                {q.inferred_launches > 0 && (
                  <Notice>
                    {q.inferred_launches} {plural(q.inferred_launches, ['запуск определён', 'запуска определены', 'запусков определены'])} приблизительно (старые события без id запуска).
                  </Notice>
                )}
                {!!q.inferred_playlist_mixes && <Notice>{q.inferred_playlist_mixes} запусков плейлиста отнесены к миксу приблизительно (по составу песен).</Notice>}
                {q.reconstructed_waves > 0 && (
                  <Notice>
                    {q.reconstructed_waves} {plural(q.reconstructed_waves, ['сессия волны восстановлена', 'сессии волны восстановлены', 'сессий волны восстановлены'])} по событиям — с чего запускали,
                    неизвестно.
                  </Notice>
                )}
                <ul className="divide-y divide-line/50 text-sm">
                  <Line title="События без контекста" value={fmtNum(q.events_without_context)} />
                  <Line title="События без id попытки (старые клиенты)" value={fmtNum(q.events_without_playback)} />
                  <Line title={<ServiceText text="Из истории Navidrome" />} value={fmtNum(q.scrobbles)} />
                  <Line title="Старые «дослушал» без замера" value={fmtNum(q.legacy_finishes)} />
                  <Line title="Первое событие" value={fmtStamp(q.first_event_at)} />
                </ul>
              </div>
            </section>
          </div>
        </details>
      )}
    </>
  );
}
