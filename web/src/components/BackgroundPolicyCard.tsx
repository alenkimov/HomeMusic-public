import { useState } from 'react';
import {
  getBackgroundPolicy,
  saveBackgroundPolicy,
  type BackgroundPolicyOut,
} from '../lib/backgroundPolicy';
import { Badge, ChoicePills, SectionCard } from './ui';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { attempt, toast } from '../lib/ui';

const HOURS = Array.from({ length: 24 }, (_, h) => h);

const SCHEDULE_PRESETS = [
  { label: 'Ночью 01:00–08:00', start_hour: 1, end_hour: 8 },
  { label: 'Днём 10:00–18:00', start_hour: 10, end_hour: 18 },
] as const;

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
    <SectionCard title="Фоновая нагрузка и видеокарта" bodyClassName="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm font-semibold text-fg">Режим тяжёлых задач (GPU, анализы, докачка)</div>
        <Badge tone={v.active_now ? 'accent' : 'muted'}>
          {v.active_now ? 'Активен сейчас' : `Тихий режим до ${fmtHour(v.start_hour)}`}
        </Badge>
      </div>

      <ChoicePills<'gentle_24_7' | 'scheduled'>
        wrap
        role="radiogroup"
        label="Режим фоновой работы"
        value={v.mode}
        onChange={(mode) => {
          if (!saving && mode !== v.mode) {
            void update({ mode, start_hour: v.start_hour, end_hour: v.end_hour });
          }
        }}
        options={[
          { value: 'gentle_24_7', label: '24/7 с мягкими паузами', disabled: saving },
          { value: 'scheduled', label: 'По расписанию', disabled: saving },
        ]}
      />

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
          <div className="flex flex-wrap items-center gap-1.5">
            {SCHEDULE_PRESETS.map((preset) => {
              const active = v.start_hour === preset.start_hour && v.end_hour === preset.end_hour;
              return (
                <button
                  key={preset.label}
                  type="button"
                  aria-pressed={active}
                  disabled={saving}
                  onClick={() => {
                    if (!saving && !active) {
                      void update({ mode: 'scheduled', start_hour: preset.start_hour, end_hour: preset.end_hour });
                    }
                  }}
                  className={
                    active
                      ? 'inline-flex min-h-8 items-center rounded-lg bg-accent/16 px-2.5 text-xs font-semibold text-accent ring-1 ring-inset ring-accent/45 transition active:scale-[0.98] disabled:pointer-events-none disabled:opacity-45 pointer-coarse:min-h-11'
                      : 'inline-flex min-h-8 items-center rounded-lg bg-raised/90 px-2.5 text-xs text-muted ring-1 ring-inset ring-line/60 transition hover:bg-hover hover:text-fg active:scale-[0.98] disabled:pointer-events-none disabled:opacity-45 pointer-coarse:min-h-11'
                  }
                >
                  {preset.label}
                </button>
              );
            })}
          </div>
          <span className="text-xs text-dim">({v.timezone})</span>
        </div>
      )}

      <p className="text-xs text-dim">
        {v.mode === 'scheduled'
          ? 'Вне выбранного окна GPU и тяжёлый фон спят (минимум нагрева и шума). Ручные действия, поиск и перевод по кнопке в плеере работают мгновенно в любое время.'
          : 'Фоновые анализы, перевод текстов и догрузка серых треков идут постепенно с паузами и притормаживаются, пока вы слушаете музыку или играете.'}
      </p>
    </SectionCard>
  );
}
