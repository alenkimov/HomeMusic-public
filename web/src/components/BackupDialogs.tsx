import { useEffect, useId, useRef, useState, type ChangeEvent } from 'react';
import { api } from '../api/client';
import type { BackupCopyOut, BackupOut, BackupRestoreOut } from '../api/types';
import { fmtNum, fmtSize, parseTime } from '../lib/format';
import { attempt, confirmDialog, toast } from '../lib/ui';
import { InspectorDrawer } from './DataTable';
import { Icon } from './Icon';
import { ServiceBadge, ServiceIcon } from './ServiceBadge';
import { Badge, Button, Checkbox, IconButton, Notice } from './ui';

export const TABLE_LABELS: Record<string, string> = {
  tracks: 'Треки',
  track_files: 'Файлы треков',
  albums: 'Альбомы',
  artists: 'Исполнители',
  playlists: 'Плейлисты',
  playlist_items: 'Позиции в плейлистах',
  play_events: 'События прослушивания',
  lyrics: 'Тексты песен',
  users: 'Пользователи',
};

const ruDateTimeFmt = new Intl.DateTimeFormat('ru-RU', {
  day: '2-digit',
  month: 'short',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
});

const ruDayFmt = new Intl.DateTimeFormat('ru-RU', {
  day: '2-digit',
  month: 'long',
  year: 'numeric',
});

export const toNbsp = (s: string): string => s.replace(/\s+/g, '\u00A0');

export function fmtNbspSize(bytes: number): string {
  return toNbsp(fmtSize(bytes));
}

export function fmtBackupStamp(iso?: string | null, fallbackDay?: string): string {
  if (iso) {
    const d = parseTime(iso);
    if (!Number.isNaN(d.getTime())) {
      return toNbsp(ruDateTimeFmt.format(d).replace(' г.', ''));
    }
  }
  if (fallbackDay) {
    const d = new Date(`${fallbackDay}T00:00:00`);
    if (!Number.isNaN(d.getTime())) {
      return toNbsp(ruDayFmt.format(d).replace(' г.', ''));
    }
  }
  return '—';
}

export function backupHealthBadge(b: BackupOut): { label: string; tone: 'accent' | 'warn' | 'danger' | 'muted' } {
  if (b.running) return { label: 'Создаётся копия…', tone: 'warn' };
  if (b.verify_ok === false || b.error) return { label: 'Ошибка проверки', tone: 'danger' };
  if (b.stale) return { label: 'Устарело >\u00A048ч', tone: 'danger' };
  if (b.verify_ok === true) return { label: 'Проверено · OK', tone: 'accent' };
  if (b.copies.length > 0) return { label: 'Не проверено', tone: 'muted' };
  return { label: 'Нет копий', tone: 'muted' };
}

export function StorageBadges({ locations }: { locations: readonly ('local' | 'drive')[] }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      {locations.includes('local') && (
        <span className="inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-fg/10 px-2 py-0.5 text-[11px] font-medium text-fg">
          <Icon name="folder" size={12} className="text-muted" />
          Сервер
        </span>
      )}
      {locations.includes('drive') && (
        <span className="inline-flex items-center whitespace-nowrap rounded-full bg-fg/10 px-2 py-0.5 text-[11px] font-medium text-fg">
          <ServiceBadge service="googledrive" label="Google Диск" size={13} />
        </span>
      )}
    </span>
  );
}

export function CopyVerifyBadge({ copy }: { copy: BackupCopyOut }) {
  if (copy.verify_ok === true) return <Badge tone="accent" icon="check">Проверено · OK</Badge>;
  if (copy.verify_ok === false) return <Badge tone="danger">Ошибка</Badge>;
  return <Badge tone="muted">Не проверено</Badge>;
}

/** Right-side Inspector Drawer (`TL-05`, `BK-08`) showing `manifest.json` details for a clicked snapshot row. */
export function BackupInspectorDrawer({
  copy,
  verifying,
  onClose,
  onVerify,
  onRestore,
}: {
  copy: BackupCopyOut | null;
  verifying: boolean;
  onClose: () => void;
  onVerify: (copy: BackupCopyOut) => void;
  onRestore: (copy: BackupCopyOut) => void;
}) {
  if (!copy) return null;
  const tableEntries = Object.entries(copy.tables);

  return (
    <InspectorDrawer
      open={Boolean(copy)}
      onClose={onClose}
      title={fmtBackupStamp(copy.created_at, copy.day)}
      subtitle={copy.kind === 'pre_restore' ? 'Страховочный снапшот перед восстановлением' : `Резервная копия · ${copy.id}`}
      footer={
        <div className="flex flex-wrap items-center gap-2">
          <Button
            small
            variant="secondary"
            icon="check"
            busy={verifying}
            onClick={() => onVerify(copy)}
            className="flex-1"
          >
            Проверить копию
          </Button>
          <Button
            small
            variant="primary"
            icon="undo"
            disabled={verifying}
            onClick={() => onRestore(copy)}
            className="flex-1"
          >
            Восстановить
          </Button>
        </div>
      }
    >
      <div className="space-y-5 text-sm">
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-raised/70 p-3">
          <StorageBadges locations={copy.locations} />
          <CopyVerifyBadge copy={copy} />
        </div>

        {copy.verify_error && <Notice kind="error">{copy.verify_error}</Notice>}

        <dl className="grid grid-cols-2 gap-3 rounded-xl border border-line/70 p-3 text-[13px]">
          <div>
            <dt className="text-[11px] font-semibold tracking-wider text-dim uppercase">Размер дампа</dt>
            <dd className="mt-0.5 font-semibold tabular-nums whitespace-nowrap">{fmtNbspSize(copy.size)}</dd>
          </div>
          <div>
            <dt className="text-[11px] font-semibold tracking-wider text-dim uppercase">Файлов в манифесте</dt>
            <dd className="mt-0.5 font-semibold tabular-nums whitespace-nowrap">{toNbsp(fmtNum(copy.files_count))}</dd>
          </div>
          <div className="col-span-2">
            <dt className="text-[11px] font-semibold tracking-wider text-dim uppercase">Последняя проверка (pg_restore)</dt>
            <dd className="mt-0.5 tabular-nums whitespace-nowrap text-muted">
              {copy.verified_at ? fmtBackupStamp(copy.verified_at) : 'Ещё не запускалась'}
            </dd>
          </div>
        </dl>

        {copy.sha256 && (
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="text-[11px] font-semibold tracking-wider text-dim uppercase">Контрольная сумма SHA-256</span>
              <button
                type="button"
                onClick={() => void navigator.clipboard?.writeText(copy.sha256 ?? '').then(() => toast('SHA-256 скопирован', 'success'))}
                className="inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
              >
                <Icon name="copy" size={13} />
                Копировать
              </button>
            </div>
            <code className="block break-all rounded-lg bg-raised px-3 py-2 font-mono text-xs text-muted select-all">
              {copy.sha256}
            </code>
          </div>
        )}

        <div className="space-y-2">
          <h2 className="text-[11px] font-semibold tracking-wider text-dim uppercase">Строки ключевых таблиц (manifest.json)</h2>
          {tableEntries.length === 0 ? (
            <p className="rounded-lg bg-raised/60 px-3 py-2.5 text-xs text-muted">
              Счётчики таблиц появятся после проверки или на локальной копии с manifest.json.
            </p>
          ) : (
            <div className="divide-y divide-line/60 rounded-xl border border-line/70">
              {tableEntries.map(([table, count]) => (
                <div key={table} className="flex items-center justify-between px-3 py-2 text-[13px]">
                  <span className="truncate text-muted">{TABLE_LABELS[table] ?? table}</span>
                  <span className="font-semibold tabular-nums whitespace-nowrap">{toNbsp(fmtNum(count))}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </InspectorDrawer>
  );
}

/** Slide-over Setup Drawer (`DS-18`, `BK-05`) for `client_secret.json` vault storage and Device OAuth. */
export function GoogleDriveSetupDrawer({
  open,
  backup,
  onClose,
  onUpdated,
}: {
  open: boolean;
  backup: BackupOut;
  onClose: () => void;
  onUpdated: (next: BackupOut) => void;
}) {
  const [jsonText, setJsonText] = useState('');
  const [busy, setBusy] = useState<'save' | 'clear' | 'connect' | 'off' | null>(null);
  const [localPending, setLocalPending] = useState<BackupOut['pending'] | undefined>(undefined);
  const [pollInterval, setPollInterval] = useState(5);
  const aliveRef = useRef(true);
  const pendingCode = localPending !== undefined ? localPending : (backup.pending ?? null);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!open || !pendingCode) return;
    let cancelled = false;
    const tick = async () => {
      if (cancelled || !aliveRef.current) return;
      try {
        const r = await api.backupPoll();
        if (r.state === 'connected') {
          toast('Google Диск подключён — первая копия запущена', 'success');
          setLocalPending(undefined);
          onUpdated(r.backup);
          return;
        }
        if (r.state === 'failed') {
          toast(r.error ?? 'Не удалось завершить вход в Google Диск', 'error');
          setLocalPending(null);
          onUpdated(r.backup);
          return;
        }
      } catch (err) {
        if (err instanceof Error && err.name === 'AbortError') return;
      }
      window.setTimeout(tick, pollInterval * 1000);
    };
    const timer = window.setTimeout(tick, pollInterval * 1000);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, pendingCode, pollInterval, onUpdated]);

  const onPickFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    const text = await file.text();
    setJsonText(text);
  };

  const saveCreds = async () => {
    setBusy('save');
    const next = await attempt(() => api.backupSaveCredentials(jsonText), 'Ключ OAuth зашифрован и сохранён');
    setBusy(null);
    if (next) {
      setJsonText('');
      onUpdated(next);
    }
  };

  const removeCreds = async () => {
    const ok = await confirmDialog({
      title: 'Удалить client_secret.json из хранилища?',
      body: 'Зашифрованный OAuth-ключ будет удалён из локального сейфа сервера.',
      okLabel: 'Удалить',
      danger: true,
    });
    if (!ok) return;
    setBusy('clear');
    const next = await attempt(() => api.backupDeleteCredentials(), 'OAuth-ключ удалён');
    setBusy(null);
    if (next) onUpdated(next);
  };

  const startConnect = async () => {
    setBusy('connect');
    const r = await attempt(() => api.backupConnect());
    setBusy(null);
    if (r) {
      setPollInterval(r.interval);
      setLocalPending({ user_code: r.user_code, url: r.url });
      window.open(r.url, '_blank', 'noopener');
    }
  };

  const disconnect = async () => {
    const ok = await confirmDialog({
      title: 'Отключить Google Диск?',
      body: 'Токен доступа будет отозван. Уже загруженные копии останутся в папке «HomeMusic backups» на вашем Диске.',
      okLabel: 'Отключить',
      danger: true,
    });
    if (!ok) return;
    setBusy('off');
    const next = await attempt(() => api.backupDisconnect(), 'Google Диск отключён');
    setBusy(null);
    if (next) onUpdated(next);
  };

  const srcLabel =
    backup.credentials_source === 'ui'
      ? 'Из интерфейса · зашифровано'
      : backup.credentials_source === 'env'
        ? 'Из файла .env сервера'
        : 'Не загружен';

  return (
    <InspectorDrawer
      open={open}
      onClose={onClose}
      title={
        <span className="inline-flex items-center gap-2">
          <ServiceIcon service="googledrive" size={18} />
          Настройка Google Диска
        </span>
      }
      subtitle="Доступ только к папке «HomeMusic backups» (drive.file)"
    >
      <div className="space-y-5 text-sm">
        <section className="space-y-3 rounded-xl border border-line/70 p-3.5">
          <div className="flex items-center justify-between gap-2">
            <span className="font-semibold">1. OAuth-клиент (client_secret.json)</span>
            <Badge tone={backup.configured ? 'accent' : 'warn'}>{srcLabel}</Badge>
          </div>
          {backup.masked_client_id && (
            <p className="select-text font-mono text-xs text-muted break-all">Client ID: {backup.masked_client_id}</p>
          )}
          <p className="text-xs leading-relaxed text-muted">
            В Google Cloud Console включите Google Drive API и создайте OAuth Client ID типа «Телевизоры и устройства с
            ограниченным вводом». Загрузите JSON-файл или вставьте его ниже — перезапуск Хаба не нужен.
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <label className="inline-flex min-h-9 cursor-pointer items-center gap-2 rounded-full bg-raised px-3.5 text-sm font-medium text-fg hover:bg-[#2d2d31]">
              <Icon name="upload" size={16} />
              Выбрать JSON-файл
              <input type="file" accept=".json,application/json" onChange={(e) => void onPickFile(e)} className="sr-only" />
            </label>
            {backup.credentials_source === 'ui' && (
              <Button small variant="ghost" busy={busy === 'clear'} onClick={() => void removeCreds()}>
                Удалить из сейфа
              </Button>
            )}
          </div>
          <textarea
            rows={4}
            value={jsonText}
            onChange={(e) => setJsonText(e.target.value)}
            placeholder='{"installed":{"client_id":"…","client_secret":"…"}}'
            className="w-full rounded-xl border border-line bg-bg px-3 py-2 font-mono text-xs text-fg placeholder:text-dim focus:border-accent focus:outline-none"
          />
          {jsonText.trim().length > 0 && (
            <Button small variant="primary" busy={busy === 'save'} onClick={() => void saveCreds()}>
              Зашифровать и сохранить
            </Button>
          )}
        </section>

        <section className="space-y-3 rounded-xl border border-line/70 p-3.5">
          <div className="flex items-center justify-between gap-2">
            <span className="font-semibold">2. Аккаунт Google Диска</span>
            <Badge tone={backup.connected ? 'accent' : 'muted'}>
              {backup.connected ? 'Подключён' : 'Не подключён'}
            </Badge>
          </div>

          {backup.connected ? (
            <div className="space-y-3">
              <p className="text-[13px] text-muted">
                Аккаунт: <strong className="text-fg">{backup.email ?? 'Google'}</strong>
              </p>
              <Button small variant="danger" busy={busy === 'off'} onClick={() => void disconnect()}>
                Отключить аккаунт
              </Button>
            </div>
          ) : pendingCode ? (
            <div className="space-y-3">
              <p className="text-xs text-muted">
                Откройте{' '}
                <a href={pendingCode.url} target="_blank" rel="noopener noreferrer" className="text-accent underline">
                  {pendingCode.url.replace(/^https?:\/\//, '')}
                </a>{' '}
                и введите код подтверждения:
              </p>
              <div className="flex flex-wrap items-center gap-2">
                <span className="select-all rounded-lg bg-raised px-3.5 py-1.5 font-mono text-xl font-bold tracking-widest">
                  {pendingCode.user_code}
                </span>
                <Button
                  small
                  icon="copy"
                  onClick={() => void navigator.clipboard?.writeText(pendingCode.user_code).then(() => toast('Код скопирован', 'success'))}
                >
                  Копировать
                </Button>
              </div>
              <p className="flex items-center gap-2 text-xs text-muted">
                <Icon name="refresh" size={14} className="animate-spin" />
                Ожидаю подтверждения на странице Google…
              </p>
            </div>
          ) : (
            <Button
              small
              variant="primary"
              disabled={!backup.configured}
              busy={busy === 'connect'}
              onClick={() => void startConnect()}
            >
              Подключить Google Диск
            </Button>
          )}
        </section>
      </div>
    </InspectorDrawer>
  );
}

const CONFIRM_WORD = 'ВОССТАНОВИТЬ';

/** 2-step Safe Restore Modal (`BK-06`) built on native `<dialog>` with `autofocus` on Cancel and `DS-19` chip completion. */
export function SafeRestoreModal({
  open,
  copies,
  configWritable,
  initialSnapshotId,
  onClose,
  onRestored,
}: {
  open: boolean;
  copies: readonly BackupCopyOut[];
  configWritable: boolean;
  initialSnapshotId: string | null;
  onClose: () => void;
  onRestored: (res: BackupRestoreOut) => void;
}) {
  if (!open) return null;
  return (
    <SafeRestoreDialogInner
      key={initialSnapshotId ?? copies[0]?.id ?? 'none'}
      copies={copies}
      configWritable={configWritable}
      initialSnapshotId={initialSnapshotId}
      onClose={onClose}
      onRestored={onRestored}
    />
  );
}

function SafeRestoreDialogInner({
  copies,
  configWritable,
  initialSnapshotId,
  onClose,
  onRestored,
}: {
  copies: readonly BackupCopyOut[];
  configWritable: boolean;
  initialSnapshotId: string | null;
  onClose: () => void;
  onRestored: (res: BackupRestoreOut) => void;
}) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [step, setStep] = useState<1 | 2>(1);
  const [snapshotId, setSnapshotId] = useState<string>(() => initialSnapshotId ?? copies[0]?.id ?? '');
  const [restoreDb, setRestoreDb] = useState(true);
  const [restoreFiles, setRestoreFiles] = useState(true);
  const [restoreConfig, setRestoreConfig] = useState(false);
  const [confirmInput, setConfirmInput] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (dlg && !dlg.open) dlg.showModal();
  }, []);

  const chosen = copies.find((c) => c.id === snapshotId) ?? copies[0] ?? null;
  const anyComponent = restoreDb || restoreFiles || restoreConfig;
  const normalizedConfirm = confirmInput.trim().toUpperCase();
  const showSuggestChip =
    normalizedConfirm.length > 0 &&
    normalizedConfirm !== CONFIRM_WORD &&
    CONFIRM_WORD.startsWith(normalizedConfirm);

  const runRestore = async () => {
    if (!chosen || normalizedConfirm !== CONFIRM_WORD) return;
    setBusy(true);
    const res = await attempt(() =>
      api.backupRestore({
        snapshot_id: chosen.id,
        restore_db: restoreDb,
        restore_files: restoreFiles,
        restore_config: restoreConfig,
        confirm: CONFIRM_WORD,
      }),
    );
    setBusy(false);
    if (res) {
      onRestored(res);
      onClose();
    }
  };

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onClose={onClose}
      className="m-auto w-[min(520px,calc(100dvw-24px))] rounded-2xl border border-line bg-surface p-0 text-fg shadow-2xl overscroll-contain backdrop:bg-black/70 backdrop:overscroll-contain"
    >
      <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-3">
        <h1 id={titleId} className="truncate text-base font-bold">
          {step === 1 ? 'Восстановление из резервной копии' : 'Подтвердите восстановление'}
        </h1>
        <IconButton icon="x" label="Закрыть" disabled={busy} onClick={onClose} />
      </div>

      {step === 1 ? (
        <div className="space-y-4 px-4 py-4 text-sm">
          <label className="block space-y-1.5">
            <span className="text-xs font-semibold tracking-wider text-dim uppercase">Выберите копию</span>
            <select
              value={chosen?.id ?? ''}
              onChange={(e) => setSnapshotId(e.target.value)}
              className="min-h-10 w-full rounded-xl border border-line bg-raised px-3 text-sm text-fg focus:border-accent focus:outline-none"
            >
              {copies.map((c) => (
                <option key={c.id} value={c.id}>
                  {fmtBackupStamp(c.created_at, c.day)} · {fmtNbspSize(c.size)}
                  {c.kind === 'pre_restore' ? ' (pre-restore)' : ''}
                </option>
              ))}
            </select>
          </label>

          <div className="space-y-1 rounded-xl border border-line/70 p-2">
            <div className="flex items-center gap-2 pr-2">
              <Checkbox checked={restoreDb} onChange={setRestoreDb} label="База данных PostgreSQL" />
              <div className="min-w-0 flex-1 py-1">
                <p className="font-medium">База данных PostgreSQL</p>
                <p className="text-xs text-muted">История, лайки, плейлисты, теги, пользователи и настройки</p>
              </div>
            </div>
            <div className="flex items-center gap-2 pr-2">
              <Checkbox checked={restoreFiles} onChange={setRestoreFiles} label="Загруженные вручную файлы и обложки" />
              <div className="min-w-0 flex-1 py-1">
                <p className="font-medium">Загруженные вручную файлы и обложки</p>
                <p className="text-xs text-muted">Вернёт авторские аудиофайлы и обложки, которых нет на диске</p>
              </div>
            </div>
            <div className="flex items-center gap-2 pr-2">
              <Checkbox checked={restoreConfig} onChange={setRestoreConfig} label="Конфигурация config.yaml" />
              <div className="min-w-0 flex-1 py-1">
                <p className="font-medium">Настройки config.yaml</p>
                <p className="text-xs text-muted">
                  {configWritable
                    ? 'Заменит текущий config.yaml копией из бэкапа'
                    : 'В Docker config.yaml открыт только для чтения — файл сохранится рядом с дампами'}
                </p>
              </div>
            </div>
          </div>

          <Notice kind="info">
            Перед заменой живой базы Хаб проверит SHA-256 и развернёт дамп в проверочной БД, а затем автоматически создаст
            локальный страховочный снапшот <code>pre-restore</code> для отката.
          </Notice>

          <div className="flex items-center justify-end gap-2 pt-1">
            <Button small variant="ghost" onClick={onClose} autoFocus>Отмена</Button>
            <Button small variant="primary" disabled={!chosen || !anyComponent} onClick={() => setStep(2)}>
              Далее →
            </Button>
          </div>
        </div>
      ) : (
        <div className="space-y-4 px-4 py-4 text-sm">
          <Notice kind="warn">
            Вы восстанавливаете копию от <strong>{fmtBackupStamp(chosen?.created_at, chosen?.day)}</strong>.
            {restoreDb && ' Текущая база будет заменена, а сессии на других устройствах завершатся.'}
          </Notice>

          <div className="space-y-2">
            <label htmlFor="restore-confirm-input" className="block text-xs text-muted">
              Введите слово <strong className="text-fg">{CONFIRM_WORD}</strong> для запуска:
            </label>
            <input
              id="restore-confirm-input"
              type="text"
              value={confirmInput}
              disabled={busy}
              onChange={(e) => setConfirmInput(e.target.value)}
              onKeyDown={(e) => {
                if ((e.key === 'Tab' || e.key === 'Enter') && showSuggestChip) {
                  e.preventDefault();
                  setConfirmInput(CONFIRM_WORD);
                }
              }}
              placeholder={CONFIRM_WORD}
              autoComplete="off"
              className="min-h-10 w-full rounded-xl border border-line bg-bg px-3 font-mono text-sm tracking-wider text-fg uppercase focus:border-accent focus:outline-none"
            />
            {showSuggestChip && (
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setConfirmInput(CONFIRM_WORD)}
                  className="inline-flex items-center gap-1.5 rounded-full border border-accent/40 bg-accent/15 px-3 py-1 font-mono text-xs font-semibold text-accent"
                >
                  {CONFIRM_WORD}
                  <span className="text-[11px] opacity-75">Tab ⇥</span>
                </button>
              </div>
            )}
          </div>

          <div className="flex items-center justify-between gap-2 pt-1">
            <Button small variant="ghost" disabled={busy} onClick={() => setStep(1)}>← Назад</Button>
            <div className="flex items-center gap-2">
              <Button small variant="secondary" disabled={busy} onClick={onClose} autoFocus>Отмена</Button>
              <Button
                small
                variant="danger-solid"
                busy={busy}
                disabled={normalizedConfirm !== CONFIRM_WORD}
                onClick={() => void runRestore()}
              >
                Восстановить сервер
              </Button>
            </div>
          </div>
        </div>
      )}
    </dialog>
  );
}
