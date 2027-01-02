import { useState, type FormEvent } from 'react';
import { api } from '../api/client';
import type { ReportReason } from '../api/types';
import { closeReportTrack, useReportTrack } from '../lib/reportTrack';
import { attempt } from '../lib/ui';
import { Button, Sheet, cx } from './ui';

const REASONS: { value: ReportReason; title: string; sub: string }[] = [
  { value: 'bad_file', title: 'Битый звук / не тот файл', sub: 'шум, обрыв, другая песня или плохое качество' },
  { value: 'censored', title: 'Цензура в аудио', sub: 'запиканные слова или вырезанные фрагменты' },
  { value: 'wrong_lyrics', title: 'Ошибка в тексте', sub: 'не тот текст, сбитые тайминги или перевод' },
  { value: 'lyrics_desync', title: 'Рассинхрон караоке', sub: 'слова спешат или отстают от голоса' },
  { value: 'wrong_meta', title: 'Неверные теги / дубликат', sub: 'неправильный исполнитель, обложка или дубль' },
  { value: 'other', title: 'Другое', sub: 'опишите проблему в комментарии' },
];

export function ReportModal() {
  const target = useReportTrack();
  const [reason, setReason] = useState<ReportReason>(target?.defaultReason ?? 'bad_file');
  const [comment, setComment] = useState('');
  const [busy, setBusy] = useState(false);

  if (!target) return null;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const ok = await attempt(
      () => api.createReport({ track_id: target.track_id, reason, comment: comment.trim() || null }),
      'Жалоба отправлена модераторам',
    );
    setBusy(false);
    if (ok) {
      setComment('');
      closeReportTrack();
    }
  };

  return (
    <Sheet open onClose={closeReportTrack} title="Сообщить о проблеме">
      <form onSubmit={submit} className="space-y-4 pb-2">
        <div className="rounded-xl bg-raised px-3.5 py-2.5">
          <div className="truncate text-sm font-semibold">{target.title}</div>
          {target.artist && <div className="truncate text-xs text-muted">{target.artist}</div>}
        </div>

        <div className="space-y-1.5" role="radiogroup" aria-label="Причина жалобы">
          {REASONS.map((r) => {
            const active = reason === r.value;
            return (
              <button
                key={r.value}
                type="button"
                role="radio"
                aria-checked={active}
                onClick={() => setReason(r.value)}
                className={cx(
                  'flex w-full items-start gap-3 rounded-xl px-3.5 py-2.5 text-left transition',
                  active ? 'bg-accent/15 ring-1 ring-accent/60' : 'bg-raised/60 hover:bg-raised',
                )}
              >
                <span
                  className={cx(
                    'mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border',
                    active ? 'border-accent bg-accent' : 'border-muted/50',
                  )}
                >
                  {active && <span className="h-1.5 w-1.5 rounded-full bg-on-accent" />}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-medium">{r.title}</span>
                  <span className="block text-xs text-muted">{r.sub}</span>
                </span>
              </button>
            );
          })}
        </div>

        <div>
          <label className="label" htmlFor="hm-report-comment">
            Комментарий (необязательно)
          </label>
          <textarea
            id="hm-report-comment"
            className="input min-h-[76px] resize-none py-2.5"
            placeholder="Например: на 1:20 запикан припев…"
            maxLength={300}
            value={comment}
            onChange={(e) => setComment(e.target.value)}
          />
          <div className="mt-1 text-right text-[11px] text-dim">{comment.length}/300</div>
        </div>

        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={closeReportTrack}>
            Отмена
          </Button>
          <Button type="submit" variant="primary" busy={busy}>
            Отправить
          </Button>
        </div>
      </form>
    </Sheet>
  );
}
