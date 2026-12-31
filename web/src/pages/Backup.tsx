import { useCallback, useEffect, useMemo, useState } from 'react';
import { api } from '../api/client';
import type { BackupCopyOut, BackupRestoreOut } from '../api/types';
import {
  BackupInspectorDrawer,
  CopyVerifyBadge,
  GoogleDriveSetupDrawer,
  SafeRestoreModal,
  StorageBadges,
  backupHealthBadge,
  fmtBackupStamp,
  fmtNbspSize,
  toNbsp,
} from '../components/BackupDialogs';
import { DataTable, type DataColumn } from '../components/DataTable';
import { Icon } from '../components/Icon';
import { ServiceIcon } from '../components/ServiceBadge';
import { Badge, Button, Empty, ErrorState, Notice, PageHeader, ProgressBar, SectionCard, cx } from '../components/ui';
import { SettingsCardsSkeleton, cascadeStyle } from '../components/Skeletons';
import { fmtNum, fmtWhen, parseTime } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { attempt, toast } from '../lib/ui';

export function BackupPage() {
  const res = useHubQuery({ queryKey: qk.system.backup(), queryFn: (s) => api.backup(s), keep: 'backup' });
  const b = res.data;

  const [busyRun, setBusyRun] = useState(false);
  const [verifyingId, setVerifyingId] = useState<string | null>(null);
  const [setupOpen, setSetupOpen] = useState(false);
  const [inspectedId, setInspectedId] = useState<string | null>(null);
  const [restoreTargetId, setRestoreTargetId] = useState<string | null>(null);
  const [restoreOpen, setRestoreOpen] = useState(false);

  useEffect(() => {
    if (!b?.running) return;
    const t = window.setInterval(() => res.reload(true), 3500);
    return () => window.clearInterval(t);
  }, [b?.running, res]);

  const inspectedCopy = useMemo(
    () => (b && inspectedId ? b.copies.find((c) => c.id === inspectedId) ?? null : null),
    [b, inspectedId],
  );

  const runBackup = async () => {
    setBusyRun(true);
    const next = await attempt(() => api.backupRun(), 'Создание резервной копии запущено');
    setBusyRun(false);
    if (next) res.setData(next);
  };

  const runVerify = useCallback(async (copy?: BackupCopyOut | null) => {
    const targetId = copy?.id ?? b?.copies[0]?.id ?? null;
    const preferRemote = copy ? copy.locations.includes('drive') : Boolean(b?.connected);
    setVerifyingId(targetId ?? 'latest');
    try {
      const out = await api.backupVerify(targetId, preferRemote);
      res.setData(out.backup);
      const tracksCount = out.result.tables.tracks;
      const summary =
        tracksCount != null
          ? `Копия ${out.result.day} проверена (pg_restore · ${fmtNum(tracksCount)}\u00A0треков)`
          : `Копия ${out.result.day} успешно проверена`;
      toast(summary, 'success');
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Проверка резервной копии не прошла';
      toast(msg, 'error');
      res.reload(true);
    } finally {
      setVerifyingId(null);
    }
  }, [b, res]);

  const openRestore = useCallback((copy?: BackupCopyOut | null) => {
    setRestoreTargetId(copy?.id ?? inspectedCopy?.id ?? b?.copies[0]?.id ?? null);
    setRestoreOpen(true);
  }, [b, inspectedCopy]);

  const handleRestored = (out: BackupRestoreOut) => {
    res.setData(out.backup);
    const parts = [`Восстановлена копия ${out.snapshot_id} (откат: ${out.pre_restore_id})`];
    if (out.files_restored > 0) parts.push(`файлов: ${out.files_restored}`);
    if (out.tracks_queued > 0) parts.push(`в очереди скачивания: ${out.tracks_queued}`);
    toast(parts.join(' · '), 'success');
    if (out.config_note) toast(out.config_note, 'info');
    if (out.reauth_required) {
      toast('База восстановлена — войдите в аккаунт заново', 'info');
    }
  };

  const columns = useMemo<DataColumn<BackupCopyOut>[]>(
    () => [
      {
        id: 'date',
        header: 'Копия',
        cannotHide: true,
        sortValue: (c) => (c.created_at ? parseTime(c.created_at).getTime() : new Date(`${c.day}T00:00:00`).getTime()),
        render: (c) => (
          <span className="inline-flex min-w-0 items-center gap-2">
            <span className="truncate font-medium tabular-nums whitespace-nowrap">
              {fmtBackupStamp(c.created_at, c.day)}
            </span>
            {c.kind === 'pre_restore' && <Badge tone="warn">pre-restore</Badge>}
          </span>
        ),
      },
      {
        id: 'locations',
        header: 'Хранилище',
        width: '215px',
        hideBelowPx: 540,
        sortValue: (c) => c.locations.join('+'),
        render: (c) => <StorageBadges locations={c.locations} />,
      },
      {
        id: 'verify',
        header: 'Проверка',
        width: '156px',
        cannotHide: true,
        sortValue: (c) => (c.verify_ok === true ? 2 : c.verify_ok === false ? 0 : 1),
        render: (c) => <CopyVerifyBadge copy={c} />,
      },
      {
        id: 'size',
        header: 'Размер',
        width: '112px',
        numeric: true,
        sortValue: (c) => c.size,
        render: (c) => fmtNbspSize(c.size),
      },
      {
        id: 'rows',
        header: 'База',
        width: '190px',
        hideBelowPx: 860,
        numeric: true,
        sortValue: (c) => c.tables.tracks ?? -1,
        render: (c) =>
          c.tables.tracks != null
            ? `${toNbsp(fmtNum(c.tables.tracks))}\u00A0тр. · ${toNbsp(fmtNum(c.tables.albums ?? 0))}\u00A0альб.`
            : '—',
      },
      {
        id: 'sha256',
        header: 'SHA-256',
        width: '150px',
        defaultHidden: true,
        sortValue: (c) => c.sha256 ?? '',
        render: (c) =>
          c.sha256 ? <code className="select-text font-mono text-xs text-muted whitespace-nowrap">{c.sha256.slice(0, 12)}…</code> : '—',
      },
      {
        id: 'actions',
        header: 'Действия',
        width: '132px',
        hideBelowPx: 680,
        hoverActions: true,
        render: (c) => (
          <>
            <button
              type="button"
              disabled={verifyingId !== null}
              onClick={() => void runVerify(c)}
              title="Проверить эту копию (SHA-256 + pg_restore)"
              className="rounded-full bg-raised px-2.5 py-1 text-xs font-medium text-fg hover:bg-hover disabled:opacity-40"
            >
              Проверить
            </button>
            <button
              type="button"
              disabled={verifyingId !== null || Boolean(b?.running)}
              onClick={() => openRestore(c)}
              title="Восстановить из этой копии"
              className="rounded-full bg-raised px-2.5 py-1 text-xs font-medium text-fg hover:bg-hover disabled:opacity-40"
            >
              Откат
            </button>
          </>
        ),
      },
    ],
    [b, openRestore, runVerify, verifyingId],
  );

  const health = b ? backupHealthBadge(b) : null;
  const quotaRatio = b?.drive_used != null && b?.drive_limit ? b.drive_used / b.drive_limit : null;

  return (
    <div className="pb-12">
      <PageHeader
        title="Резервные копии"
        back="/admin?tab=infra"
        right={
          b && (
            <button
              type="button"
              onClick={() => setSetupOpen(true)}
              className="mr-2 inline-flex min-h-9 items-center gap-2 rounded-full border border-line bg-surface px-3 text-xs font-medium text-fg transition-colors hover:bg-raised"
            >
              <ServiceIcon service="googledrive" size={16} />
              <span className="hidden sm:inline">{b.connected ? (b.email ?? 'Google Диск') : 'Google Диск'}</span>
              <span
                aria-hidden="true"
                className={cx(
                  'h-2 w-2 rounded-full',
                  b.connected ? (b.stale ? 'bg-danger' : 'bg-accent') : b.configured ? 'bg-warn' : 'bg-dim',
                )}
              />
            </button>
          )
        }
      />

      <div className="w-full space-y-4 px-4 lg:px-6">
        {!b ? (
          res.error ? <ErrorState text={res.error} onRetry={() => res.reload()} /> : <SettingsCardsSkeleton cards={3} />
        ) : (
          <>
            <div style={cascadeStyle(0)} className="hm-cascade-item">
            <SectionCard bodyClassName="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2.5">
                  {health && <Badge tone={health.tone} size="md">{health.label}</Badge>}
                  <span className="text-[13px] text-muted tabular-nums">
                    {b.last_ok ? `Копия: ${fmtWhen(b.last_ok)}` : 'Копий ещё не было'}
                    {b.last_verified_at && ` · Проверка: ${fmtWhen(b.last_verified_at)}`}
                  </span>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    small
                    variant="primary"
                    icon="upload"
                    busy={busyRun || b.running}
                    disabled={b.running || verifyingId !== null}
                    onClick={() => void runBackup()}
                  >
                    Создать бэкап
                  </Button>
                  <Button
                    small
                    variant="secondary"
                    icon="check"
                    busy={verifyingId !== null}
                    disabled={b.running || b.copies.length === 0}
                    onClick={() => void runVerify(null)}
                  >
                    Проверить копию
                  </Button>
                  <Button
                    small
                    variant="secondary"
                    icon="undo"
                    disabled={b.running || verifyingId !== null || b.copies.length === 0}
                    onClick={() => openRestore(null)}
                  >
                    Восстановить
                  </Button>
                </div>
              </div>

              {(b.error || b.verify_error) && (
                <Notice kind="error">{b.verify_error ?? b.error}</Notice>
              )}

              <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 border-t border-line/60 pt-3 text-xs text-muted">
                <div className="flex flex-wrap items-center gap-x-5 gap-y-1 tabular-nums">
                  <span>
                    <span className="whitespace-nowrap">
                      Копий: <strong className="text-fg">{toNbsp(fmtNum(b.copies.length))}</strong>
                    </span>{' '}
                    (7&#160;дн. + 4&#160;нед. на сервере{b.connected ? ' · последняя проверенная на Диске' : ''})
                  </span>
                  <span className="whitespace-nowrap">
                    Файлы и обложки: <strong className="text-fg">{toNbsp(fmtNum(b.files_count))}</strong>
                    {b.files_size > 0 && ` (${fmtNbspSize(b.files_size)})`}
                  </span>
                </div>

                {b.drive_used != null && (
                  <div className="flex min-w-48 items-center gap-2.5 tabular-nums">
                    <ServiceIcon service="googledrive" size={14} />
                    <span className="whitespace-nowrap">
                      {fmtNbspSize(b.drive_used)}
                      {b.drive_limit != null && ` из ${fmtNbspSize(b.drive_limit)}`}
                    </span>
                    {quotaRatio != null && <ProgressBar value={quotaRatio} label="Занято на Google Диске" className="w-20" />}
                  </div>
                )}
              </div>
            </SectionCard>
            </div>

            {!b.connected && (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line/70 bg-surface/70 px-4 py-2.5 text-[13px]">
                <span className="inline-flex min-w-0 items-center gap-2 text-muted">
                  <ServiceIcon service="googledrive" size={16} />
                  <span>
                    {b.configured
                      ? 'Облачное копирование не подключено — копии пока хранятся только на диске сервера.'
                      : 'Загрузите client_secret.json и подключите Google Диск для облачного хранения 3-2-1.'}
                  </span>
                </span>
                <Button small variant="secondary" onClick={() => setSetupOpen(true)}>
                  {b.configured ? 'Подключить Google Диск' : 'Настроить Google Диск'}
                </Button>
              </div>
            )}

            <DataTable
              caption="Список резервных копий HomeMusic"
              rows={b.copies}
              columns={columns}
              rowKey={(c) => c.id}
              selectedKey={inspectedId}
              onRowClick={(c) => setInspectedId(c.id)}
              emptyState={
                <Empty
                  icon="folder"
                  title="Резервных копий пока нет"
                  text="Нажмите «Создать бэкап» — Хаб снимет дамп PostgreSQL, запишет manifest.json с SHA-256 и проверит разворачивание."
                />
              }
            />

            <p className="select-text flex items-center gap-2 px-1 text-xs text-dim">
              <Icon name="lock" size={14} className="shrink-0 text-muted" />
              <span>
                Файл <code>.env</code> с мастер-ключом <code>HUB_SECRET_KEY</code>, сессии и OAuth-токены никогда не включаются в
                бэкапы — храните копию <code>.env</code> отдельно в менеджере паролей.
              </span>
            </p>

            <BackupInspectorDrawer
              copy={inspectedCopy}
              verifying={verifyingId !== null}
              onClose={() => setInspectedId(null)}
              onVerify={(copy) => void runVerify(copy)}
              onRestore={(copy) => openRestore(copy)}
            />

            <GoogleDriveSetupDrawer
              open={setupOpen}
              backup={b}
              onClose={() => setSetupOpen(false)}
              onUpdated={(next) => res.setData(next)}
            />

            <SafeRestoreModal
              open={restoreOpen}
              copies={b.copies}
              configWritable={b.config_writable}
              initialSnapshotId={restoreTargetId}
              onClose={() => setRestoreOpen(false)}
              onRestored={handleRestored}
            />
          </>
        )}
      </div>
    </div>
  );
}
