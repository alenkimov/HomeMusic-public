import type { CandidateCheckOut } from '../api/types';
import { Icon } from './Icon';
import { cx } from './ui';

const pill = 'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium';

/** Cached AI vocal/acoustic evaluation badge shown on candidate rows in `FindFile`. */
export function CandidateAiBadges({ check }: { check?: CandidateCheckOut | null }) {
  if (!check) return null;
  const meta =
    check.verdict === 'clean'
      ? { cls: 'bg-accent/15 text-accent', icon: 'check' as const, label: 'ИИ: без цензуры' }
      : check.verdict === 'censored'
        ? { cls: 'bg-danger/15 text-danger', icon: 'alert' as const, label: 'ИИ: цензура' }
        : check.verdict === 'wrong_audio'
          ? { cls: 'bg-warn/15 text-warn', icon: 'alert' as const, label: 'ИИ: другой звук' }
          : check.verdict === 'wrong_lyrics'
            ? { cls: 'bg-warn/15 text-warn', icon: 'alert' as const, label: 'ИИ: другой текст' }
            : { cls: 'bg-fg/10 text-muted', icon: 'alert' as const, label: 'ИИ: не проверен' };
  return (
    <div className="mt-1 flex flex-wrap items-center gap-1.5" title={check.detail || undefined}>
      <span className={cx(pill, meta.cls)}>
        <Icon name={meta.icon} size={11} />
        {meta.label}
      </span>
      {check.detail && <span className="truncate text-[11px] text-dim">{check.detail}</span>}
    </div>
  );
}
