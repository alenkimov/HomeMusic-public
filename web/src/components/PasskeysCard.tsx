import { useEffect, useState } from 'react';
import { api, errorMessage } from '../api/client';
import type { PasskeyOut } from '../api/types';
import { isNativeIos, startIosWebAuth, supportsIosWebAuth } from '../lib/nativeIos';
import { isPasskeySupported, registerPasskey, syncAcceptedPasskeys } from '../lib/passkeys';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { confirmDialog } from '../lib/ui';
import { Icon } from './Icon';
import { Button, IconButton, Notice, SectionCard, Spinner } from './ui';

function formatDay(iso: string | null | undefined): string {
  if (!iso) return 'не использовался';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short', year: 'numeric' });
}

export function PasskeysCard() {
  const nativeIos = isNativeIos();
  const canPasskey = nativeIos || isPasskeySupported();
  const query = useHubQuery({
    queryKey: qk.system.passkeys(),
    queryFn: (s) => api.passkeys(s),
    enabled: canPasskey,
  });
  const [adding, setAdding] = useState(false);
  const [justAdded, setJustAdded] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftName, setDraftName] = useState('');
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (query.data && !nativeIos) {
      void syncAcceptedPasskeys(query.data);
    }
  }, [query.data, nativeIos]);

  useEffect(() => {
    if (!justAdded) return;
    const t = window.setTimeout(() => setJustAdded(false), 2000);
    return () => window.clearTimeout(t);
  }, [justAdded]);

  if (!canPasskey) return null;

  const list = query.data?.credentials ?? [];

  const handleAdd = async () => {
    setAdding(true);
    setError(undefined);
    try {
      if (nativeIos) {
        if (!supportsIosWebAuth()) {
          setError('Обновите приложение HomeMusic (.ipa) до свежей сборки, чтобы подключить Face ID');
          return;
        }
        const handoff = await api.iosAuthHandoff();
        const res = await startIosWebAuth(`/?ios_passkey_setup=1&code=${encodeURIComponent(handoff.code)}`);
        if (res.kind === 'passkeyAdded') {
          query.reload();
          setJustAdded(true);
        } else if (res.kind === 'failed' && res.value) {
          setError(res.value);
        }
      } else {
        const created = await registerPasskey();
        if (created) {
          query.reload();
          setJustAdded(true);
        }
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setAdding(false);
    }
  };

  const handleRename = async (pk: PasskeyOut) => {
    const trimmed = draftName.trim();
    if (!trimmed || trimmed === pk.name) {
      setEditingId(null);
      return;
    }
    setBusyId(pk.id);
    setError(undefined);
    try {
      await api.renamePasskey(pk.id, trimmed);
      query.reload();
      setEditingId(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (pk: PasskeyOut) => {
    const ok = await confirmDialog({
      title: `Удалить ключ «${pk.name}»?`,
      body: 'Вход по этому ключу перестанет работать, но логин и пароль останутся.',
      okLabel: 'Удалить',
      danger: true,
    });
    if (!ok) return;
    setBusyId(pk.id);
    setError(undefined);
    try {
      await api.deletePasskey(pk.id);
      const fresh = await api.passkeys();
      if (!nativeIos) void syncAcceptedPasskeys(fresh);
      query.setData(fresh);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <SectionCard
      title="Вход и ключи доступа (Passkey)"
      right={
        <Button
          small
          variant="secondary"
          icon={justAdded ? 'check' : 'key'}
          busy={adding}
          onClick={() => void handleAdd()}
        >
          {justAdded ? 'Добавлено' : nativeIos ? 'Подключить Face ID' : 'Добавить Passkey'}
        </Button>
      }
      bodyClassName="space-y-2.5"
    >
      {error && <Notice kind="error">{error}</Notice>}
      {query.loading ? (
        <div className="flex items-center gap-2 py-1 text-sm text-muted">
          <Spinner size={16} />
          <span>Проверяем ключи…</span>
        </div>
      ) : list.length === 0 ? (
        <p className="text-[13px] text-muted">
          Подключите Face ID, Touch ID или Windows Hello, чтобы входить в одно касание без ввода логина и пароля.
        </p>
      ) : (
        <ul className="-my-1 divide-y divide-line/50">
          {list.map((pk) => {
            const editing = editingId === pk.id;
            const rowBusy = busyId === pk.id;
            return (
              <li key={pk.id} className="flex items-center gap-3 py-2.5 text-[15px]">
                <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-fg/[0.05] text-accent">
                  <Icon name="key" size={17} />
                </span>
                {editing ? (
                  <form
                    className="flex min-w-0 flex-1 flex-wrap items-center gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void handleRename(pk);
                    }}
                  >
                    <input
                      aria-label="Новое название ключа"
                      className="input h-10 min-w-44 flex-1 py-1 text-sm"
                      value={draftName}
                      maxLength={128}
                      autoFocus
                      onChange={(e) => setDraftName(e.target.value)}
                    />
                    <div className="flex items-center gap-1.5">
                      <Button small type="submit" variant="primary" busy={rowBusy}>
                        Сохранить
                      </Button>
                      <Button small variant="ghost" onClick={() => setEditingId(null)}>
                        Отмена
                      </Button>
                    </div>
                  </form>
                ) : (
                  <>
                    <div className="min-w-0 flex-1">
                      <div className="truncate font-medium">{pk.name}</div>
                      <div className="truncate text-xs text-muted tabular-nums">
                        Добавлен {formatDay(pk.created_at)}
                        {pk.last_used_at ? ` · вход ${formatDay(pk.last_used_at)}` : ''}
                      </div>
                    </div>
                    <IconButton
                      icon="edit"
                      size={17}
                      label={`Переименовать «${pk.name}»`}
                      disabled={rowBusy}
                      onClick={() => {
                        setEditingId(pk.id);
                        setDraftName(pk.name);
                      }}
                      className="text-muted"
                    />
                    <IconButton
                      icon="trash"
                      size={17}
                      label={`Удалить «${pk.name}»`}
                      busy={rowBusy}
                      onClick={() => void handleDelete(pk)}
                      className="text-muted hover:text-danger"
                    />
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </SectionCard>
  );
}

/** Focused sheet shown inside iOS `ASWebAuthenticationSession` (`/?ios_passkey_setup=1&code=...`) so iPhone saves
 * the Passkey directly into iCloud Keychain with Face ID and returns to the native HomeMusic app. */
export function IosPasskeySetupScreen({ code }: { code: string | null }) {
  const [ready, setReady] = useState(!code);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (!code) return;
    let cancelled = false;
    api
      .iosAuthExchange(code)
      .then(() => {
        if (!cancelled) setReady(true);
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err));
      });
    return () => {
      cancelled = true;
    };
  }, [code]);

  const connect = async () => {
    setBusy(true);
    setError(undefined);
    try {
      const created = await registerPasskey();
      if (created) {
        window.location.replace('homemusic://passkey-added');
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="pt-safe flex min-h-dvh flex-col justify-center bg-bg px-6 pb-safe">
      <div className="mx-auto w-full max-w-sm space-y-5 py-8 text-center">
        <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-accent/15 text-accent">
          <Icon name="key" size={28} />
        </div>
        <div className="space-y-1.5">
          <h1 className="text-xl font-bold tracking-tight">Вход по Face ID</h1>
          <p className="text-sm text-muted">
            Ключ сохранится в Связке ключей iCloud — входить в HomeMusic на iPhone и других устройствах можно будет без пароля.
          </p>
        </div>
        {error && <Notice kind="error">{error}</Notice>}
        {!ready && !error ? (
          <div className="flex justify-center py-4">
            <Spinner className="text-accent" />
          </div>
        ) : (
          <Button variant="primary" icon="key" block busy={busy} disabled={!ready} onClick={() => void connect()}>
            Подключить Face ID
          </Button>
        )}
      </div>
    </div>
  );
}
