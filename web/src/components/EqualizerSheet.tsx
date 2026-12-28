import { useMemo, useState } from 'react';
import {
  EQ_BAND_LABELS,
  EQ_MAX_DB,
  EQ_MIN_DB,
  closeEqualizer,
  deleteCustomEqPreset,
  resetEqFlat,
  saveCustomEqPreset,
  selectEqPreset,
  setEqBand,
  setEqEnabled,
  setEqPreamp,
  setPerOutputEq,
  useEqualizer,
} from '../lib/equalizer';
import { IOS } from '../lib/listenState';
import { Icon } from './Icon';
import { Button, Sheet, cx } from './ui';

function fmtDb(v: number): string {
  if (Math.abs(v) < 0.05) return '0';
  return `${v > 0 ? '+' : '−'}${Math.abs(v).toFixed(v % 1 === 0 ? 0 : 1)}`;
}

export function EqualizerSheet() {
  const eq = useEqualizer();
  const [saving, setSaving] = useState(false);
  const [presetName, setPresetName] = useState('');

  const curvePath = useMemo(() => {
    const w = 1000;
    const h = 160;
    const mid = h / 2;
    const span = h / 2 - 12;
    const pts = eq.gains.map((db, i) => {
      const x = ((i + 0.5) / eq.gains.length) * w;
      const y = mid - (db / EQ_MAX_DB) * span;
      return { x, y };
    });
    if (!pts.length) return '';
    let d = `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[i];
      const p1 = pts[i + 1];
      const cxMid = (p0.x + p1.x) / 2;
      d += ` C ${cxMid.toFixed(1)} ${p0.y.toFixed(1)}, ${cxMid.toFixed(1)} ${p1.y.toFixed(1)}, ${p1.x.toFixed(1)} ${p1.y.toFixed(1)}`;
    }
    return d;
  }, [eq.gains]);

  const isFlat = eq.preamp === 0 && eq.gains.every((g) => g === 0);

  const handleSavePreset = () => {
    if (!presetName.trim()) return;
    saveCustomEqPreset(presetName);
    setPresetName('');
    setSaving(false);
  };

  return (
    <Sheet open onClose={closeEqualizer} title="Эквалайзер" wide>
      <div className="space-y-4">
        {IOS && (
          <div className="rounded-xl bg-fg/[0.06] px-3 py-2 text-xs text-muted">
            В браузере на iOS системная обработка Web Audio для потоков ограничена — настройки сохранятся для ПК и Android.
          </div>
        )}

        {/* Top bar: On/Off + Reset */}
        <div className="flex items-center justify-between gap-3">
          <button
            type="button"
            role="switch"
            aria-checked={eq.enabled}
            onClick={() => setEqEnabled(!eq.enabled)}
            className="flex items-center gap-3 rounded-lg py-1 text-left"
          >
            <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', eq.enabled ? 'bg-accent' : 'bg-fg/20')}>
              <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', eq.enabled ? 'left-[18px]' : 'left-0.5')} />
            </span>
            <span className="text-[15px] font-medium">
              {eq.enabled ? 'Включён' : 'Выключен'}
            </span>
          </button>

          <button
            type="button"
            disabled={isFlat}
            onClick={resetEqFlat}
            className={cx(
              'rounded-lg px-2.5 py-1 text-xs font-medium transition-colors',
              isFlat ? 'cursor-default text-muted/40' : 'text-muted hover:bg-fg/[0.07] hover:text-fg',
            )}
          >
            Сбросить
          </button>
        </div>

        {/* Presets */}
        <div className="flex flex-wrap items-center gap-1.5">
          {eq.presets.map((p) => {
            const active = eq.presetId === p.id;
            return (
              <div
                key={p.id}
                className={cx(
                  'inline-flex items-center rounded-full text-xs font-medium transition-colors',
                  active ? 'bg-accent text-bg' : 'bg-fg/[0.08] text-fg/85 hover:bg-fg/[0.14]',
                )}
              >
                <button
                  type="button"
                  onClick={() => selectEqPreset(p.id)}
                  className={cx('px-3 py-1.5', !p.builtin && 'pr-1.5')}
                >
                  {p.name}
                </button>
                {!p.builtin && (
                  <button
                    type="button"
                    aria-label={`Удалить пресет «${p.name}»`}
                    onClick={() => deleteCustomEqPreset(p.id)}
                    className={cx(
                      'mr-1.5 grid size-4 place-items-center rounded-full transition-colors',
                      active ? 'hover:bg-bg/20' : 'text-muted hover:bg-fg/15 hover:text-fg',
                    )}
                  >
                    <Icon name="x" size={11} />
                  </button>
                )}
              </div>
            );
          })}
          {!saving ? (
            <button
              type="button"
              onClick={() => setSaving(true)}
              className="inline-flex items-center gap-1 rounded-full bg-fg/[0.06] px-2.5 py-1.5 text-xs font-medium text-muted transition-colors hover:bg-fg/[0.12] hover:text-fg"
            >
              <Icon name="plus" size={12} />
              Сохранить
            </button>
          ) : (
            <form
              className="flex items-center gap-1.5"
              onSubmit={(e) => {
                e.preventDefault();
                handleSavePreset();
              }}
            >
              <input
                type="text"
                value={presetName}
                onChange={(e) => setPresetName(e.target.value)}
                placeholder="Название пресета"
                maxLength={32}
                autoFocus
                className="h-7 w-36 rounded-full bg-fg/[0.09] px-2.5 text-xs text-fg outline-none placeholder:text-muted focus:ring-1 focus:ring-accent"
              />
              <Button type="submit" small variant="primary" disabled={!presetName.trim()}>
                Ок
              </Button>
              <Button type="button" small variant="ghost" onClick={() => { setSaving(false); setPresetName(''); }}>
                Отмена
              </Button>
            </form>
          )}
        </div>

        {/* 10-band graphic sliders */}
        <div
          className={cx(
            'relative rounded-2xl bg-fg/[0.04] px-2 pb-3 pt-4 transition-opacity',
            !eq.enabled && 'opacity-55',
          )}
        >
          {/* Subtle frequency response curve */}
          <svg
            viewBox="0 0 1000 160"
            preserveAspectRatio="none"
            aria-hidden="true"
            className="pointer-events-none absolute inset-x-2 top-8 h-[160px] w-[calc(100%-1rem)]"
          >
            <line x1="0" y1="80" x2="1000" y2="80" stroke="currentColor" strokeOpacity="0.1" strokeDasharray="4 4" />
            <path
              d={curvePath}
              fill="none"
              stroke="var(--color-accent)"
              strokeWidth="2.5"
              strokeOpacity={eq.enabled ? 0.55 : 0.25}
              strokeLinecap="round"
            />
          </svg>

          <div className="relative grid grid-cols-10 gap-0.5 sm:gap-1">
            {EQ_BAND_LABELS.map((label, i) => {
              const db = eq.gains[i] ?? 0;
              const pct = ((db - EQ_MIN_DB) / (EQ_MAX_DB - EQ_MIN_DB)) * 100;
              const fillBottom = Math.min(50, pct);
              const fillHeight = Math.abs(pct - 50);
              return (
                <div key={label} className="flex flex-col items-center gap-1.5">
                  <span className="h-4 text-[10px] tabular-nums text-muted">
                    {fmtDb(db)}
                  </span>
                  <div className="relative flex h-[160px] w-7 items-center justify-center">
                    {/* Visual rail */}
                    <div className="pointer-events-none relative h-full w-1 rounded-full bg-fg/15">
                      <div
                        className={cx('absolute inset-x-0 rounded-full', eq.enabled ? 'bg-accent' : 'bg-fg/40')}
                        style={{ bottom: `${fillBottom}%`, height: `${fillHeight}%` }}
                      />
                      <div
                        className={cx(
                          'absolute left-1/2 size-3 -translate-x-1/2 translate-y-1/2 rounded-full shadow-sm transition-transform',
                          eq.enabled ? 'bg-fg' : 'bg-muted',
                        )}
                        style={{ bottom: `${pct}%` }}
                      />
                    </div>
                    {/* Accessible vertical range input */}
                    <input
                      type="range"
                      aria-label={`${label} Гц`}
                      min={EQ_MIN_DB}
                      max={EQ_MAX_DB}
                      step={0.5}
                      value={db}
                      onChange={(e) => setEqBand(i, Number(e.target.value))}
                      className="absolute h-7 w-[160px] -rotate-90 cursor-pointer opacity-0"
                    />
                  </div>
                  <span className="text-[10px] font-medium tabular-nums text-muted">
                    {label}
                  </span>
                </div>
              );
            })}
          </div>
        </div>

        {/* Preamp */}
        <div className="flex items-center gap-3 px-1">
          <span className="w-24 shrink-0 text-xs text-muted">Предусиление</span>
          <input
            type="range"
            aria-label="Предусиление"
            min={-12}
            max={6}
            step={0.5}
            value={eq.preamp}
            onChange={(e) => setEqPreamp(Number(e.target.value))}
            className="h-1.5 flex-1 cursor-pointer accent-[var(--color-accent)]"
          />
          <span className="w-12 shrink-0 text-right text-xs tabular-nums text-muted">
            {fmtDb(eq.preamp)} дБ
          </span>
        </div>

        {/* Per-output device profile */}
        <button
          type="button"
          role="switch"
          aria-checked={eq.perOutput}
          onClick={() => setPerOutputEq(!eq.perOutput)}
          className="flex w-full items-center gap-3 rounded-xl bg-fg/[0.04] px-3 py-2.5 text-left transition-colors hover:bg-fg/[0.07]"
        >
          <span className="grid size-6 shrink-0 place-items-center text-muted">
            <Icon name="headphones" size={16} />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm">Отдельный пресет для этого аудиовыхода</span>
            <span className="block truncate text-xs text-muted">Текущий выход: {eq.outputLabel}</span>
          </span>
          <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', eq.perOutput ? 'bg-accent' : 'bg-fg/20')}>
            <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', eq.perOutput ? 'left-[18px]' : 'left-0.5')} />
          </span>
        </button>
      </div>
    </Sheet>
  );
}
