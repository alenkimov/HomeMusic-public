import type { CandidateCheckOut } from '../api/types';
import { Icon } from './Icon';
import { cx } from './ui';

export type LyricsVerdict = 'match' | 'partial' | 'mismatch' | 'instrumental';

export interface VocalLyricsBadgeFields {
  lyrics_verdict?: LyricsVerdict | null;
  lyrics_match?: number | null;
  vocal_ratio?: number | null;
}

export type CandidateCheckWithLyrics = CandidateCheckOut & VocalLyricsBadgeFields;

const pill = 'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium';

/** Semantic badge describing whether a candidate file's sung vocals match the track's lyrics. */
export function LyricsVerdictPill({ verdict, match }: { verdict: LyricsVerdict; match?: number | null }) {
  const pct = match != null ? Math.round(match * 100) : null;
  const meta =
    verdict === 'match'
      ? { cls: 'bg-accent/15 text-accent', icon: 'check' as const, label: pct != null ? `Поёт этот текст · ${pct}%` : 'Поёт этот текст' }
      : verdict === 'partial'
        ? { cls: 'bg-warn/15 text-warn', icon: 'alert' as const, label: pct != null ? `Похожий текст · ${pct}%` : 'Похожий текст' }
        : verdict === 'mismatch'
          ? { cls: 'bg-danger/15 text-danger', icon: 'alert' as const, label: pct != null ? `Не тот текст · ${pct}%` : 'Не тот текст' }
          : { cls: 'bg-danger/15 text-danger', icon: 'alert' as const, label: 'Без вокала (минус)' };
  return (
    <span className={cx(pill, meta.cls)}>
      <Icon name={meta.icon} size={11} />
      {meta.label}
    </span>
  );
}

/** Cached AI vocal/acoustic evaluation badge shown on candidate rows in `FindFile`. */
export function CandidateAiBadges({ check, hideLyrics = false }: { check?: CandidateCheckWithLyrics | null; hideLyrics?: boolean }) {
  if (!check) return null;
  const isLyricsOnlyVerdict =
    check.verdict === 'lyrics_match' ||
    check.verdict === 'lyrics_partial' ||
    check.verdict === 'wrong_lyrics' ||
    check.verdict === 'instrumental';
  const showLyricsPill = check.lyrics_verdict != null && !hideLyrics;
  const meta =
    check.verdict === 'clean'
      ? { cls: 'bg-accent/15 text-accent', icon: 'check' as const, label: 'ИИ: без цензуры' }
      : check.verdict === 'censored'
        ? { cls: 'bg-danger/15 text-danger', icon: 'alert' as const, label: 'ИИ: цензура' }
        : check.verdict === 'wrong_audio'
          ? { cls: 'bg-warn/15 text-warn', icon: 'alert' as const, label: 'ИИ: другой звук' }
          : !isLyricsOnlyVerdict
            ? { cls: 'bg-fg/10 text-muted', icon: 'alert' as const, label: 'ИИ: не проверен' }
            : check.lyrics_verdict == null && check.verdict === 'wrong_lyrics'
              ? { cls: 'bg-danger/15 text-danger', icon: 'alert' as const, label: 'Не тот текст' }
              : null;
  if (!meta && !showLyricsPill) return null;
  const showDetail = Boolean(check.detail) && !(isLyricsOnlyVerdict && showLyricsPill);
  return (
    <div className="mt-1 flex flex-wrap items-center gap-1.5" title={check.detail || undefined}>
      {meta && (
        <span className={cx(pill, meta.cls)}>
          <Icon name={meta.icon} size={11} />
          {meta.label}
        </span>
      )}
      {showLyricsPill && check.lyrics_verdict && (
        <LyricsVerdictPill verdict={check.lyrics_verdict} match={check.lyrics_match} />
      )}
      {showDetail && <span className="truncate text-[11px] text-dim">{check.detail}</span>}
    </div>
  );
}
