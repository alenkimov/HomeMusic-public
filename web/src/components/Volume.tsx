import { useEffect, useRef, type CSSProperties } from 'react';
import { Icon } from './Icon';

export function Volume({ value, change }: { value: number; change: (v: number) => void }) {
  const control = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const node = control.current;
    if (!node) return;
    const wheel = (event: WheelEvent) => {
      if (event.ctrlKey || !event.deltaY) return;
      event.preventDefault();
      change(Math.min(1, Math.max(0, node.valueAsNumber / 100 - Math.sign(event.deltaY) * 0.05)));
    };
    node.addEventListener('wheel', wheel, { passive: false });
    return () => node.removeEventListener('wheel', wheel);
  }, [change]);
  const pct = Math.round(value * 100);
  return (
    <label className="flex min-h-11 items-center gap-3 px-6 text-muted">
      <Icon name="volume" size={18} />
      <input ref={control} type="range" min={0} max={100} value={pct} aria-label="Громкость" aria-valuetext={pct + '%'}
        className="hm-range min-w-0 flex-1" style={{ '--p': pct + '%' } as CSSProperties}
        onChange={(e) => change(e.currentTarget.valueAsNumber / 100)} />
      <span className="w-9 text-right text-xs tabular-nums">{pct}%</span>
    </label>
  );
}
