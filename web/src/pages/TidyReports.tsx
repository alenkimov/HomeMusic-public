import { useState } from 'react';
import { api } from '../api/client';
import type { PendingUploadOut, ReportContextIn, ReportOut, ReportReason } from '../api/types';
import { listenTrack } from '../components/catalog';
import { Button, ChoicePills, Cover, Empty, ErrorState, SkeletonRows, Badge, cx } from '../components/ui';
import { fmtDuration, fmtWhen } from '../lib/format';
import { openFindFile } from '../lib/findFile';
import { listen } from '../lib/listen';
import { hasPerm } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, navigate } from '../lib/router';
import { useSession } from '../lib/session';
import { attempt, confirmDialog } from '../lib/ui';

const REASON_LABEL: Partial<Record<ReportReason, string>> = {
  lyrics_desync: 'Рассинхрон караоке',
};

function fmtCtxTime(ms: number | null | undefined): string | null {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return null;
  return fmtDuration(ms / 1000) || '0:00';
}

function formatReportContext(ctx: ReportContextIn): string {
  const lineT = fmtCtxTime(ctx.line_ms);
  const audioT = fmtCtxTime(ctx.audio_ms);
  const parts: string[] = [];
  if (ctx.scope === 'line') {
    parts.push(ctx.line_index != null ? `Строка #${ctx.line_index + 1}` : 'Строка');
    if (lineT && audioT) parts.push(`метка ${lineT} / звук ${audioT}`);
    else if (lineT) parts.push(`метка ${lineT}`);
    else if (audioT) parts.push(`звук ${audioT}`);
  } else {
    parts.push('Весь текст');
    if (audioT) parts.push(`звук ${audioT}`);
  }
  if (ctx.source) parts.push(`источник ${ctx.source}`);
  return parts.join(' · ');
}

function fmtBytes(bytes: number | null): string | null {
  if (!bytes || bytes <= 0) return null;
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`;
  return `${Math.round(bytes / 1024)} КБ`;
}

export function TidyReportsTab({ onChange }: { onChange: () => void }) {
  const { me } = useSession();
  const canReplace = hasPerm(me, 'manage_files');
  const [status, setStatus] = useState<'open' | 'all'>('open');
  const [busyId, setBusyId] = useState<number | null>(null);
  const res = useHubQuery({
    queryKey: qk.tidy.reports(status),
    queryFn: (s) => api.reports(status, s),
  });

  const decide = async (r: ReportOut, action: 'resolve' | 'dismiss') => {
    setBusyId(r.id);
    const ok = await attempt(
      () => (action === 'resolve' ? api.resolveReport(r.id) : api.dismissReport(r.id)),
      action === 'resolve' ? 'Жалоба отмечена решённой' : 'Жалоба отклонена',
    );
    setBusyId(null);
    if (ok) {
      res.reload(true);
      onChange();
    }
  };

  return (
    <div className="space-y-3 px-4 pt-3 lg:px-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted">
          Жалобы слушателей на битые файлы, цензуру, тексты и теги.
        </p>
        <ChoicePills<'open' | 'all'>
          label="Статус жалоб"
          value={status}
          onChange={setStatus}
          options={[
            { value: 'open', label: 'Открытые' },
            { value: 'all', label: 'Все' },
          ]}
        />
      </div>

      {res.loading ? (
        <SkeletonRows n={3} />
      ) : res.error ? (
        <ErrorState text={res.error} onRetry={() => res.reload()} />
      ) : !res.data?.length ? (
        <Empty icon="check" title={status === 'open' ? 'Открытых жалоб нет' : 'Жалоб пока нет'} />
      ) : (
        <ul className="space-y-2.5">
          {res.data.map((r) => {
            const song = r.track;
            const busy = busyId === r.id;
            const fileLabel = [r.codec?.toUpperCase(), r.bitrate_kbps ? `${Math.round(r.bitrate_kbps)} кбит/с` : null, r.source].filter(Boolean).join(' · ');
            return (
              <li key={r.id} className={cx('rounded-2xl border border-line/70 bg-surface p-3.5', r.status !== 'open' && 'opacity-70')}>
                <div className="flex items-start gap-3">
                  <button
                    type="button"
                    disabled={!song}
                    onClick={() => { if (song) { const t = listenTrack(song); listen(t, [t], 'Жалобы'); } }}
                    className="shrink-0 transition hover:opacity-90 disabled:opacity-50"
                    title="Послушать трек"
                  >
                    <Cover src={song?.cover_url ?? null} size={48} icon="note" />
                  </button>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={r.status === 'open' ? 'warn' : r.status === 'resolved' ? 'accent' : 'muted'}>
                        {REASON_LABEL[r.reason] ?? r.reason_label}
                      </Badge>
                      {r.status !== 'open' && (
                        <Badge tone="muted">{r.status === 'resolved' ? 'Решено' : 'Отклонено'}</Badge>
                      )}
                      {fileLabel && <span className="text-[11px] text-dim">{fileLabel}</span>}
                    </div>
                    <div className="mt-1 truncate text-sm font-semibold">
                      {song ? `${song.title} — ${song.artist}` : `Трек #${r.track_id}`}
                    </div>
                    {r.context && (
                      <div className="mt-1.5 inline-flex max-w-full flex-wrap items-center gap-1.5 rounded-lg bg-raised px-2.5 py-1 text-xs tabular-nums text-fg/85">
                        <span>{formatReportContext(r.context)}</span>
                      </div>
                    )}
                    {r.comment && (
                      <p className="mt-1 select-text rounded-lg bg-raised px-2.5 py-1.5 text-xs text-fg/90">{r.comment}</p>
                    )}
                    <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-muted">
                      <span>
                        От:{' '}
                        <Link to={`/user/${r.reporter_id}`} className="font-medium text-fg hover:text-accent hover:underline">
                          {r.reporter_name}
                        </Link>
                      </span>
                      <span>· {fmtWhen(r.created_at)}</span>
                      {r.resolved_by_name && <span>· {r.resolved_by_name}</span>}
                    </div>
                  </div>
                </div>

                <div className="mt-3 flex flex-wrap items-center gap-2">
                  {song && (
                    <Button small variant="ghost" icon="play" onClick={() => { const t = listenTrack(song); listen(t, [t], 'Жалобы'); }}>
                      Послушать
                    </Button>
                  )}
                  {canReplace && song && (
                    <Button
                      small
                      variant="outline"
                      icon="search"
                      onClick={() => openFindFile({
                        library_track_id: r.track_id,
                        title: song.title,
                        artist: song.artist,
                        has_file: true,
                      })}
                    >
                      Заменить файл
                    </Button>
                  )}
                  {(r.reason === 'lyrics_desync' || r.context) && (
                    <Button small variant="outline" icon="lyrics" onClick={() => navigate('/lyrics-lab')}>
                      На стенд
                    </Button>
                  )}
                  <Button small variant="ghost" icon="history" onClick={() => navigate(`/file/${r.track_id}`)}>
                    История
                  </Button>
                  {r.status === 'open' && (
                    <div className="ml-auto flex items-center gap-2">
                      <Button small variant="ghost" disabled={busy} onClick={() => void decide(r, 'dismiss')}>
                        Отклонить
                      </Button>
                      <Button small variant="primary" busy={busy} onClick={() => void decide(r, 'resolve')}>
                        Решено
                      </Button>
                    </div>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function TidyUploadsTab({ onChange }: { onChange: () => void }) {
  const [busyId, setBusyId] = useState<number | null>(null);
  const res = useHubQuery({
    queryKey: qk.tidy.uploads(),
    queryFn: (s) => api.tidyUploads(s),
  });

  const run = async (u: PendingUploadOut, kind: 'approve' | 'personal' | 'reject') => {
    if (kind === 'reject') {
      const ok = await confirmDialog({
        title: 'Удалить загруженный файл?',
        body: `«${u.track.title} — ${u.track.artist}» отправится в корзину.`,
        okLabel: 'Удалить',
        danger: true,
      });
      if (!ok) return;
    }
    setBusyId(u.track_id);
    const done = await attempt(
      () => (
        kind === 'approve' ? api.approveUpload(u.track_id)
          : kind === 'personal' ? api.keepUploadPersonal(u.track_id)
            : api.rejectUpload(u.track_id)
      ),
      kind === 'approve' ? 'Трек опубликован в общую библиотеку'
        : kind === 'personal' ? 'Трек оставлен личным'
          : 'Файл перемещён в корзину',
    );
    setBusyId(null);
    if (done) {
      res.reload(true);
      onChange();
    }
  };

  return (
    <div className="space-y-3 px-4 pt-3 lg:px-6">
      <p className="text-xs text-muted">
        Нераспознанные файлы, загруженные обычными пользователями. Сейчас они видны только автору загрузки; после одобрения появятся в общем поиске.
      </p>

      {res.loading ? (
        <SkeletonRows n={3} />
      ) : res.error ? (
        <ErrorState text={res.error} onRetry={() => res.reload()} />
      ) : !res.data?.length ? (
        <Empty icon="check" title="Нет загрузок на проверке" />
      ) : (
        <ul className="space-y-2.5">
          {res.data.map((u) => {
            const busy = busyId === u.track_id;
            const meta = [u.codec?.toUpperCase(), u.bitrate_kbps ? `${u.bitrate_kbps} кбит/с` : null, fmtBytes(u.size_bytes)].filter(Boolean).join(' · ');
            return (
              <li key={u.track_id} className="rounded-2xl border border-line/70 bg-surface p-3.5">
                <div className="flex items-start gap-3">
                  <button
                    type="button"
                    onClick={() => { const t = listenTrack(u.track); listen(t, [t], 'Проверка загрузок'); }}
                    className="shrink-0 transition hover:opacity-90"
                    title="Послушать"
                  >
                    <Cover src={u.track.cover_url ?? null} size={48} icon="note" />
                  </button>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm font-semibold">{u.track.title}</div>
                    <div className="truncate text-xs text-muted">{u.track.artist}</div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-dim">
                      {u.uploader_id != null && u.uploader_name && (
                        <span>
                          Загрузил:{' '}
                          <Link to={`/user/${u.uploader_id}`} className="font-medium text-fg hover:text-accent hover:underline">
                            {u.uploader_name}
                          </Link>
                        </span>
                      )}
                      {meta && <span>· {meta}</span>}
                      <span>· {fmtWhen(u.created_at)}</span>
                    </div>
                  </div>
                </div>
                <div className="mt-3 flex flex-wrap items-center gap-2">
                  <Button small variant="ghost" icon="play" onClick={() => { const t = listenTrack(u.track); listen(t, [t], 'Проверка загрузок'); }}>
                    Послушать
                  </Button>
                  <div className="ml-auto flex flex-wrap items-center gap-2">
                    <Button small variant="danger" disabled={busy} onClick={() => void run(u, 'reject')}>
                      Удалить
                    </Button>
                    <Button small variant="ghost" disabled={busy} onClick={() => void run(u, 'personal')}>
                      Оставить личным
                    </Button>
                    <Button small variant="primary" busy={busy} onClick={() => void run(u, 'approve')}>
                      В общую библиотеку
                    </Button>
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
