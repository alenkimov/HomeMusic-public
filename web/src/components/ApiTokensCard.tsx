import { useEffect, useId, useState, type FormEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type { ApiTokenCreatedOut, ApiTokenOut } from '../api/types';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { copyText } from '../lib/share';
import { confirmDialog, toast, toastError } from '../lib/ui';
import { Badge, Button, Field, Notice, SectionCard, Spinner } from './ui';

export function formatTokenDate(iso: string | null | undefined): string {
  if (!iso) return 'не использовался';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short', year: 'numeric' });
}

function TokenRevealBanner({
  revealed,
  copied,
  onCopy,
  onHide,
}: {
  revealed: ApiTokenCreatedOut;
  copied: boolean;
  onCopy: () => void;
  onHide: () => void;
}) {
  return (
    <div className="space-y-3 rounded-xl border border-accent/40 bg-accent/10 p-3.5" role="status" aria-live="polite">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm font-semibold text-fg">Ключ «{revealed.name}» выпущен</div>
        <Badge tone="muted" icon="key">Только чтение аудио</Badge>
      </div>
      <p className="text-xs text-muted">
        Ключ показывается только один раз — сохраните его сейчас, потом увидеть или восстановить секрет не получится.
      </p>
      <div className="select-all break-all rounded-lg border border-line/70 bg-bg px-3 py-2.5 font-mono text-xs text-fg">
        {revealed.token}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="primary" small icon={copied ? 'check' : 'copy'} className="min-h-11" onClick={onCopy}>
          {copied ? 'Скопировано' : 'Скопировать ключ'}
        </Button>
        <Button type="button" variant="ghost" small className="min-h-11" onClick={onHide}>
          Я сохранил, скрыть
        </Button>
      </div>
    </div>
  );
}

function ApiTokenList({
  tokens,
  loading,
  busyId,
  onRevoke,
}: {
  tokens: ApiTokenOut[];
  loading: boolean;
  busyId: number | null;
  onRevoke: (tok: ApiTokenOut) => void;
}) {
  if (loading && tokens.length === 0) {
    return (
      <div className="flex items-center gap-2 py-2 text-sm text-muted">
        <Spinner size={16} />
        <span>Загружаем ключи…</span>
      </div>
    );
  }
  if (tokens.length === 0) {
    return <p className="text-xs text-muted">Активных ключей пока нет.</p>;
  }
  return (
    <ul className="divide-y divide-line/50 border-t border-line/50">
      {tokens.map((tok) => (
        <li key={tok.id} className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-3 last:pb-0">
          <div className="min-w-0 flex-1 space-y-0.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="truncate text-sm font-semibold text-fg">{tok.name}</span>
              <code className="rounded bg-raised px-1.5 py-0.5 font-mono text-[11px] text-muted tabular-nums">
                {tok.token_prefix}…
              </code>
            </div>
            <div className="text-xs text-muted tabular-nums">
              Выпущен {formatTokenDate(tok.created_at)}
              {' · '}
              {tok.last_used_at ? `использовался ${formatTokenDate(tok.last_used_at)}` : 'не использовался'}
              {tok.expires_at ? ` · до ${formatTokenDate(tok.expires_at)}` : ''}
            </div>
          </div>
          <Button
            type="button"
            variant="danger"
            small
            className="min-h-11 shrink-0"
            busy={busyId === tok.id}
            onClick={() => onRevoke(tok)}
          >
            Отозвать
          </Button>
        </li>
      ))}
    </ul>
  );
}

export function ApiTokensCard() {
  const nameId = useId();
  const query = useHubQuery({
    queryKey: qk.system.apiTokens(),
    queryFn: (s) => api.apiTokens(s),
  });
  const [name, setName] = useState('');
  const [formOpen, setFormOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [revealed, setRevealed] = useState<ApiTokenCreatedOut | null>(null);
  const [copied, setCopied] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (!copied) return;
    const t = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(t);
  }, [copied]);

  const list = query.data ?? [];
  const showForm = formOpen || list.length > 0 || Boolean(revealed);

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return;
    setCreating(true);
    setError(undefined);
    try {
      const created = await api.createApiToken({ name: trimmed, scopes: ['ext:audio'] });
      setRevealed(created);
      setCopied(false);
      setName('');
      query.reload();
      toast('Ключ доступа выпущен', 'success');
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setCreating(false);
    }
  };

  const handleCopy = async () => {
    if (!revealed) return;
    const ok = await copyText(revealed.token);
    if (ok) {
      setCopied(true);
      toast('Ключ скопирован', 'success');
    } else {
      toastError('Не удалось скопировать ключ автоматически — выделите и скопируйте его вручную');
    }
  };

  const handleRevoke = async (tok: ApiTokenOut) => {
    const ok = await confirmDialog({
      title: `Отозвать ключ «${tok.name}»?`,
      body: 'Приложения и боты с этим ключом сразу потеряют доступ к аудио и поиску.',
      okLabel: 'Отозвать',
      danger: true,
    });
    if (!ok) return;
    setBusyId(tok.id);
    setError(undefined);
    try {
      await api.revokeApiToken(tok.id);
      if (revealed?.id === tok.id) {
        setRevealed(null);
      }
      query.reload();
      toast('Ключ отозван', 'success');
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <SectionCard
      title="Ключи доступа для приложений и ботов"
      right={
        !showForm && !query.loading ? (
          <Button small variant="secondary" icon="key" onClick={() => setFormOpen(true)}>
            Выпустить ключ
          </Button>
        ) : undefined
      }
      bodyClassName="space-y-4"
    >
      <p className="text-sm text-muted">
        Отдельный ключ для Telegram-бота или скрипта вместо пароля — даёт доступ только к аудио и поиску.
      </p>

      {showForm && (
        <form onSubmit={handleCreate} className="flex flex-col gap-2.5 sm:flex-row sm:items-end">
          <Field label="Название ключа" htmlFor={nameId} className="min-w-0 flex-1">
            <input
              id={nameId}
              name="token_name"
              type="text"
              maxLength={80}
              placeholder="Например, Telegram-бот"
              className="input min-h-11"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
            />
          </Field>
          <Button type="submit" variant="secondary" small icon="key" className="min-h-10 shrink-0" busy={creating}>
            Выпустить ключ
          </Button>
        </form>
      )}

      {error && <Notice kind="error">{error}</Notice>}

      {revealed && (
        <TokenRevealBanner
          revealed={revealed}
          copied={copied}
          onCopy={() => void handleCopy()}
          onHide={() => setRevealed(null)}
        />
      )}

      {(showForm || query.loading) && (
        <ApiTokenList
          tokens={list}
          loading={query.loading}
          busyId={busyId}
          onRevoke={(tok) => void handleRevoke(tok)}
        />
      )}
    </SectionCard>
  );
}
