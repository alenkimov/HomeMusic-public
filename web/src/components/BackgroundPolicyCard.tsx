import { useState } from 'react';
import {
  getBackgroundPolicy,
  saveBackgroundPolicy,
  type BackgroundPolicyOut,
} from '../lib/backgroundPolicy';
import { Badge, cx } from './ui';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { attempt, toast } from '../lib/ui';

const HOURS = Array.from({ length: 24 }, (_, h) => h);

function fmtHour(h: number): string {
  return `${String(h).padStart(2, '0')}:00`;
}

/** Admin server setting: gentle 24/7 background pacing vs scheduled quiet hours window. */
export function BackgroundPolicyCard() {
  const res = useHubQuery({
    queryKey: qk.system.backgroundPolicy(),
    queryFn: (signal) => getBackgroundPolicy(signal),
  });
  const [saving, setSaving] = useState(false);
  const v = res.data;
  if (!v) return null;

  const update = async (next: Pick<BackgroundPolicyOut, 'mode' | 'start_hour' | 'end_hour'>) => {
    setSaving(true);
    const saved = await attempt(() => saveBackgroundPolicy(next));
    setSaving(false);
    if (saved) {
      res.setData(saved);
      toast(
        saved.mode === 'scheduled'
          ? `Фон по расписанию: ${fmtHour(saved.start_hour)}–${fmtHour(saved.end_hour)}`
          : 'Включён мягкий режим 24/7',
        'success',
      );
    }
  };

  return (
    <section>
      <h2 className="px-2 pb-1 text-[17px] font-semibold tracking-tight">Фоновая работа сервера</h2>
      <div className="card space-y-3 p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-sm font-semibold text-fg">Режим тяжёлых задач (GPU, анализы, докачка)</div>
          <Badge tone={v.active_now ? 'accent' : 'muted'}>
            {v.active_now ? 'Активен сейчас' : `Тихий режим до ${fmtHour(v.start_hour)}`}
          </Badge>
        </div>

        <div className="grid grid-cols-2 gap-1.5 rounded-xl bg-fg/5 p-1" role="radiogroup" aria-label="Режим фоновой работы">
          <button
            type="button"
            role="radio"
            aria-checked={v.mode === 'gentle_24_7'}
            disabled={saving}
            onClick={() => void update({ mode: 'gentle_24_7', start_hour: v.start_hour, end_hour: v.end_hour })}
            className={cx(
              'rounded-lg px-3 py-2 text-xs font-semibold transition-colors',
              v.mode === 'gentle_24_7' ? 'bg-accent text-bg' : 'text-muted hover:text-fg',
            )}
          >
            24/7 с мягкими паузами
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={v.mode === 'scheduled'}
            disabled={saving}
            onClick={() => void update({ mode: 'scheduled', start_hour: v.start_hour, end_hour: v.end_hour })}
            className={cx(
              'rounded-lg px-3 py-2 text-xs font-semibold transition-colors',
              v.mode === 'scheduled' ? 'bg-accent text-bg' : 'text-muted hover:text-fg',
            )}
          >
            По расписанию
          </button>
        </div>

        {v.mode === 'scheduled' && (
          <div className="flex flex-wrap items-center gap-2.5 text-sm">
            <span className="text-muted">Окно работы:</span>
            <label className="inline-flex items-center gap-1.5">
              <span className="text-xs text-muted">с</span>
              <select
                className="input !w-auto !py-1.5 text-sm"
                aria-label="Час начала фоновых задач"
                disabled={saving}
                value={v.start_hour}
                onChange={(e) =>
                  void update({ mode: 'scheduled', start_hour: Number(e.target.value), end_hour: v.end_hour })
                }
              >
                {HOURS.map((h) => (
                  <option key={h} value={h}>{fmtHour(h)}</option>
                ))}
              </select>
            </label>
            <label className="inline-flex items-center gap-1.5">
              <span className="text-xs text-muted">до</span>
              <select
                className="input !w-auto !py-1.5 text-sm"
                aria-label="Час окончания фоновых задач"
                disabled={saving}
                value={v.end_hour}
                onChange={(e) =>
                  void update({ mode: 'scheduled', start_hour: v.start_hour, end_hour: Number(e.target.value) })
                }
              >
                {HOURS.map((h) => (
                  <option key={h} value={h}>{fmtHour(h)}</option>
                ))}
              </select>
            </label>
            <span className="text-xs text-dim">({v.timezone})</span>
          </div>
        )}

        <p className="text-xs text-dim">
          {v.mode === 'scheduled'
            ? 'Вне выбранного окна GPU и тяжёлый фон спят (минимум нагрева и шума). Ручные действия, поиск и перевод по кнопке в плеере работают мгновенно в любое время.'
            : 'Фоновые анализы, перевод текстов и догрузка серых треков идут постепенно с паузами и притормаживаются, пока вы слушаете музыку или играете.'}
        </p>
      </div>
    </section>
  );
}
