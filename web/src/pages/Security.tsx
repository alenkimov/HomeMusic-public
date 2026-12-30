import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type { SecurityStatusOut } from '../api/types';
import { ApiTokensCard } from '../components/ApiTokensCard';
import { BrandIcon } from '../components/BrandIcon';
import { Icon } from '../components/Icon';
import { PasskeysCard } from '../components/PasskeysCard';
import { Badge, Button, ErrorState, Field, Notice, PageHeader, SkeletonRows, buttonClass } from '../components/ui';
import { useInterval } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { invalidateTelegramLink, queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { useSession } from '../lib/session';
import { openTelegramSetup, useTelegramSetup } from '../lib/telegram';
import { attempt, confirmDialog, toast } from '../lib/ui';

const PLAIN_INPUT = { autoCapitalize: 'none', autoCorrect: 'off', spellCheck: false } as const;

function useResendCountdown() {
  const [resendAt, setResendAt] = useState(0);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (resendAt <= now) return;
    const t = window.setTimeout(() => setNow(Date.now()), 1000);
    return () => window.clearTimeout(t);
  }, [resendAt, now]);
  const arm = useCallback((seconds: number) => {
    const t = Date.now();
    setNow(t);
    setResendAt(t + seconds * 1000);
  }, []);
  return { wait: Math.max(0, Math.ceil((resendAt - now) / 1000)), arm };
}

function PasswordInput({
  id,
  name,
  value,
  onChange,
  autoComplete,
  minLength,
  placeholder,
  enterKeyHint,
}: {
  id: string;
  name: string;
  value: string;
  onChange: (value: string) => void;
  autoComplete: 'current-password' | 'new-password';
  minLength?: number;
  placeholder?: string;
  enterKeyHint?: 'next' | 'done';
}) {
  const [shown, setShown] = useState(false);
  return (
    <div className="relative">
      <input
        id={id}
        name={name}
        className="input min-h-12 pr-12"
        type={shown ? 'text' : 'password'}
        autoComplete={autoComplete}
        minLength={minLength}
        placeholder={placeholder}
        enterKeyHint={enterKeyHint}
        {...(shown ? PLAIN_INPUT : {})}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        required
      />
      <button
        type="button"
        aria-label={shown ? 'Скрыть пароль' : 'Показать пароль'}
        aria-pressed={shown}
        onClick={() => setShown((v) => !v)}
        className="absolute inset-y-0 right-1 grid w-11 place-items-center rounded-lg text-muted transition-colors hover:text-fg"
      >
        <Icon name={shown ? 'eyeOff' : 'eye'} size={18} />
      </button>
    </div>
  );
}

function TelegramLinkingPanel({
  botUsername,
  startUrl,
  popupBlocked,
  onLinked,
  onCancel,
  onError,
}: {
  botUsername: string | null;
  startUrl: string | null;
  popupBlocked: boolean;
  onLinked: () => void;
  onCancel: () => void;
  onError: (msg: string) => void;
}) {
  const [checkBusy, setCheckBusy] = useState(false);
  const [notFound, setNotFound] = useState(false);
  const openLinkRef = useRef<HTMLAnchorElement | null>(null);
  const checkCtl = useRef<AbortController | null>(null);

  useEffect(() => () => checkCtl.current?.abort(), []);

  useEffect(() => {
    if (popupBlocked) openLinkRef.current?.focus();
  }, [popupBlocked]);

  const checkLinked = useCallback(
    async (manual = false) => {
      if (checkCtl.current) return;
      const ctl = new AbortController();
      checkCtl.current = ctl;
      if (manual) setCheckBusy(true);
      try {
        const res = await api.telegramCheck(ctl.signal);
        if (ctl.signal.aborted) return;
        if (res.ready) onLinked();
        else if (manual) setNotFound(true);
      } catch (err) {
        if (manual && !ctl.signal.aborted) onError(errorMessage(err));
      } finally {
        if (checkCtl.current === ctl) checkCtl.current = null;
        if (manual) setCheckBusy(false);
      }
    },
    [onLinked, onError],
  );

  useInterval(() => void checkLinked(false), 2500);

  useEffect(() => {
    const onResume = () => {
      if (document.visibilityState === 'visible') void checkLinked(false);
    };
    document.addEventListener('visibilitychange', onResume);
    window.addEventListener('focus', onResume);
    return () => {
      document.removeEventListener('visibilitychange', onResume);
      window.removeEventListener('focus', onResume);
    };
  }, [checkLinked]);

  return (
    <div className="space-y-3 rounded-xl bg-raised/70 p-3">
      <p className="text-sm text-fg">
        Откройте {botUsername ? `@${botUsername}` : 'бота'} в Telegram и нажмите <span className="font-semibold">Start</span>, затем вернитесь сюда.
      </p>
      {notFound && <Notice kind="warn">Бот пока не получил подтверждение. Нажмите Start в чате или проверьте ещё раз.</Notice>}
      <div className="flex flex-wrap gap-2">
        {startUrl && (
          <a ref={openLinkRef} href={startUrl} target="_blank" rel="noopener noreferrer" className={buttonClass('primary', true, 'min-h-11')}>
            <Icon name="external" size={16} />
            Открыть Telegram
          </a>
        )}
        <Button type="button" variant="secondary" small className="min-h-11" busy={checkBusy} onClick={() => void checkLinked(true)}>
          Проверить
        </Button>
        <Button type="button" variant="ghost" small className="min-h-11" onClick={onCancel}>
          Отмена
        </Button>
      </div>
    </div>
  );
}

function TelegramSecuritySection({
  sec,
  onReload,
  onRefreshSession,
}: {
  sec: SecurityStatusOut;
  onReload: () => void;
  onRefreshSession: () => Promise<void>;
}) {
  const [linking, setLinking] = useState<{ startUrl: string | null; botUsername: string | null; popupBlocked: boolean } | null>(null);
  const [linkBusy, setLinkBusy] = useState(false);
  const [unlinkBusy, setUnlinkBusy] = useState(false);
  const [error, setError] = useState<string>();

  const finishLink = useCallback(() => {
    setLinking(null);
    invalidateTelegramLink();
    onReload();
    void onRefreshSession();
    toast('Telegram привязан', 'success', undefined, true);
  }, [onReload, onRefreshSession]);

  const startLink = async () => {
    setLinkBusy(true);
    setError(undefined);
    try {
      const res = await api.telegramLink();
      if (res.ready) return finishLink();
      const opened = res.start_url ? window.open(res.start_url, '_blank', 'noopener,noreferrer') : null;
      setLinking({
        startUrl: res.start_url,
        botUsername: res.bot_username ?? sec.telegram_bot_username,
        popupBlocked: !opened,
      });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLinkBusy(false);
    }
  };

  const disconnect = async () => {
    const ok = await confirmDialog({
      title: 'Отвязать Telegram?',
      body: 'Вход через Telegram, сброс пароля через бота и отправка треков в личку перестанут работать.',
      okLabel: 'Отвязать',
      danger: true,
    });
    if (!ok) return;
    setUnlinkBusy(true);
    const out = await attempt(() => api.telegramDisconnect(), 'Telegram отвязан');
    setUnlinkBusy(false);
    if (out) {
      setLinking(null);
      invalidateTelegramLink();
      onReload();
      await onRefreshSession();
    }
  };

  return (
    <section aria-labelledby="sec-tg-heading">
      <h2 id="sec-tg-heading" className="px-2 pb-1.5 text-[17px] font-semibold tracking-tight">
        Telegram — вход в 1 касание и восстановление
      </h2>
      <div className="card space-y-3 border border-line/60 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2.5">
            <BrandIcon service="telegram" size={22} />
            <div className="min-w-0">
              <div className="truncate text-sm font-semibold text-fg">
                {sec.telegram_linked
                  ? sec.telegram_name || (sec.telegram_bot_username ? `@${sec.telegram_bot_username}` : 'Подключён')
                  : sec.telegram_configured
                    ? 'Telegram не привязан'
                    : 'Бот Telegram не настроен'}
              </div>
              {sec.telegram_linked && sec.telegram_bot_username && (
                <div className="select-text truncate text-xs text-muted">@{sec.telegram_bot_username}</div>
              )}
            </div>
          </div>
          {sec.telegram_linked ? (
            <Badge tone="accent" icon="check">Привязан</Badge>
          ) : sec.telegram_configured ? (
            <Badge tone="muted">Не привязан</Badge>
          ) : null}
        </div>
        {error && <Notice kind="error">{error}</Notice>}
        {sec.telegram_linked ? (
          <>
            <p className="text-sm text-muted">Можно входить в аккаунт в 1 касание, сбрасывать пароль и отправлять треки в чаты.</p>
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="secondary" small icon="send" onClick={() => openTelegramSetup()}>Настроить отправку треков</Button>
              <Button type="button" variant="danger" small busy={unlinkBusy} onClick={() => void disconnect()}>Отвязать</Button>
            </div>
          </>
        ) : !sec.telegram_configured ? (
          <p className="text-sm text-muted">Бот Telegram пока не настроен администратором сервера.</p>
        ) : linking ? (
          <TelegramLinkingPanel
            botUsername={linking.botUsername}
            startUrl={linking.startUrl}
            popupBlocked={linking.popupBlocked}
            onLinked={finishLink}
            onCancel={() => setLinking(null)}
            onError={setError}
          />
        ) : (
          <>
            <p className="text-sm text-muted">Привяжите Telegram, чтобы входить в аккаунт в 1 касание и восстанавливать пароль без почты.</p>
            <Button type="button" variant="primary" className="min-h-11" busy={linkBusy} onClick={() => void startLink()}>
              <BrandIcon service="telegram" size={18} />
              Привязать Telegram
            </Button>
          </>
        )}
      </div>
    </section>
  );
}

function EmailBindForm({
  hasEmail,
  onDone,
  onCancel,
  onError,
}: {
  hasEmail: boolean;
  onDone: (next: SecurityStatusOut) => Promise<void>;
  onCancel: () => void;
  onError: (msg: string | undefined) => void;
}) {
  const formId = useId();
  const [email, setEmail] = useState('');
  const [currentPassword, setCurrentPassword] = useState('');
  const [pendingEmail, setPendingEmail] = useState<string | null>(null);
  const [otp, setOtp] = useState('');
  const [busy, setBusy] = useState(false);
  const { wait, arm } = useResendCountdown();

  const sendCode = async (e?: FormEvent) => {
    e?.preventDefault();
    const trimmed = (pendingEmail ?? email).trim();
    if (!trimmed || (hasEmail && !currentPassword)) return;
    setBusy(true);
    onError(undefined);
    try {
      const out = await api.emailBindCode({ email: trimmed, ...(hasEmail ? { current_password: currentPassword } : {}) });
      setPendingEmail(trimmed);
      setOtp('');
      arm(out.resend_in);
    } catch (err) {
      onError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const verifyCode = async (e: FormEvent) => {
    e.preventDefault();
    if (!pendingEmail || !otp.trim()) return;
    setBusy(true);
    onError(undefined);
    try {
      await onDone(await api.emailBindVerify({ email: pendingEmail, code: otp.trim() }));
    } catch (err) {
      onError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  if (!pendingEmail) {
    return (
      <form onSubmit={sendCode} aria-labelledby="sec-email-heading" className="space-y-3 border-t border-line/50 pt-3">
        <Field label={hasEmail ? 'Новая почта' : 'Почта'} htmlFor={`${formId}-email`}>
          <input
            id={`${formId}-email`}
            name="email"
            type="email"
            inputMode="email"
            autoComplete="email"
            placeholder="name@example.com"
            className="input min-h-12"
            {...PLAIN_INPUT}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
          />
        </Field>
        {hasEmail && (
          <Field label="Текущий пароль" htmlFor={`${formId}-bind-pass`}>
            <PasswordInput id={`${formId}-bind-pass`} name="current_password" autoComplete="current-password" value={currentPassword} onChange={setCurrentPassword} enterKeyHint="done" />
          </Field>
        )}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary" small className="min-h-11" busy={busy}>Получить код</Button>
          <Button type="button" variant="ghost" small className="min-h-11" onClick={onCancel}>Отмена</Button>
        </div>
      </form>
    );
  }

  return (
    <form onSubmit={verifyCode} aria-labelledby="sec-email-heading" className="space-y-3 border-t border-line/50 pt-3">
      <p className="text-sm text-muted">
        Код отправлен на <span className="select-text font-semibold text-fg">{pendingEmail}</span>. Если письма нет, проверьте папку «Спам».
      </p>
      <Field label="Код из письма" htmlFor={`${formId}-otp`}>
        <input
          id={`${formId}-otp`}
          name="otp"
          type="text"
          inputMode="numeric"
          autoComplete="one-time-code"
          maxLength={12}
          placeholder="000000"
          className="input min-h-12 font-mono tracking-[0.35em]"
          {...PLAIN_INPUT}
          value={otp}
          onChange={(e) => setOtp(e.target.value)}
          required
        />
      </Field>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" variant="primary" small className="min-h-11" busy={busy}>Подтвердить почту</Button>
        <button type="button" disabled={busy || wait > 0} onClick={() => void sendCode()} className="min-h-11 px-2 text-sm font-semibold text-accent disabled:text-dim">
          {wait > 0 ? `Отправить ещё раз через ${wait} с` : 'Отправить ещё раз'}
        </button>
        <Button type="button" variant="ghost" small className="min-h-11" onClick={onCancel}>Отмена</Button>
      </div>
    </form>
  );
}

function EmailUnbindForm({
  onDone,
  onCancel,
  onError,
}: {
  onDone: (next: SecurityStatusOut) => Promise<void>;
  onCancel: () => void;
  onError: (msg: string | undefined) => void;
}) {
  const formId = useId();
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!password) return;
    setBusy(true);
    onError(undefined);
    try {
      await onDone(await api.emailUnbind({ current_password: password }));
    } catch (err) {
      onError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} aria-labelledby="sec-email-heading" className="space-y-3 border-t border-line/50 pt-3">
      <Field label="Текущий пароль для отвязки почты" htmlFor={`${formId}-unbind-pass`}>
        <PasswordInput id={`${formId}-unbind-pass`} name="current_password" autoComplete="current-password" value={password} onChange={setPassword} enterKeyHint="done" />
      </Field>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="danger" small className="min-h-11" busy={busy}>Подтвердить отвязку</Button>
        <Button type="button" variant="ghost" small className="min-h-11" onClick={onCancel}>Отмена</Button>
      </div>
    </form>
  );
}

function EmailSecuritySection({
  sec,
  onUpdated,
  onRefreshSession,
}: {
  sec: SecurityStatusOut;
  onUpdated: (next: SecurityStatusOut) => void;
  onRefreshSession: () => Promise<void>;
}) {
  const [mode, setMode] = useState<'idle' | 'bind' | 'unbind'>('idle');
  const [error, setError] = useState<string>();

  return (
    <section aria-labelledby="sec-email-heading">
      <h2 id="sec-email-heading" className="px-2 pb-1.5 text-[17px] font-semibold tracking-tight">
        Почта для входа и восстановления
      </h2>
      <div className="card space-y-3 border border-line/60 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-xs text-muted">Текущий адрес</div>
            <div className="select-text text-sm font-semibold text-fg">{sec.email ?? 'Не привязана'}</div>
          </div>
          {sec.email ? <Badge tone="accent" icon="check">Привязана</Badge> : <Badge tone="muted">Нет</Badge>}
        </div>
        {!sec.email_configured && (
          <p className="text-sm text-muted">
            Отправка писем на этом сервере пока не настроена администратором. Для восстановления пароля используйте привязку Telegram.
          </p>
        )}
        {error && <Notice kind="error">{error}</Notice>}
        {mode === 'idle' && (sec.email_configured || sec.email) && (
          <div className="flex flex-wrap gap-2">
            {sec.email_configured && (
              <Button type="button" variant={sec.email ? 'secondary' : 'primary'} small className="min-h-11" onClick={() => { setMode('bind'); setError(undefined); }}>
                {sec.email ? 'Изменить почту' : 'Привязать почту'}
              </Button>
            )}
            {sec.email && (
              <Button type="button" variant="danger" small className="min-h-11" onClick={() => { setMode('unbind'); setError(undefined); }}>
                Отвязать почту
              </Button>
            )}
          </div>
        )}
        {mode === 'bind' && sec.email_configured && (
          <EmailBindForm
            hasEmail={Boolean(sec.email)}
            onError={setError}
            onCancel={() => { setMode('idle'); setError(undefined); }}
            onDone={async (next) => {
              onUpdated(next);
              setMode('idle');
              await onRefreshSession();
              toast('Почта сохранена', 'success');
            }}
          />
        )}
        {mode === 'unbind' && (
          <EmailUnbindForm
            onError={setError}
            onCancel={() => { setMode('idle'); setError(undefined); }}
            onDone={async (next) => {
              onUpdated(next);
              setMode('idle');
              await onRefreshSession();
              toast('Почта отвязана', 'success');
            }}
          />
        )}
      </div>
    </section>
  );
}

type ForgotOut = Awaited<ReturnType<typeof api.passwordForgot>>;

function PasswordRecoveryFallback({
  username,
  initial,
  onCancel,
  onSuccess,
}: {
  username: string;
  initial: ForgotOut & { sent_to: 'email' | 'telegram' };
  onCancel: () => void;
  onSuccess: () => Promise<void>;
}) {
  const formId = useId();
  const [channel, setChannel] = useState<'email' | 'telegram'>(initial.sent_to);
  const [availableChannels, setAvailableChannels] = useState<('email' | 'telegram')[]>(initial.available_channels);
  const [maskedTarget, setMaskedTarget] = useState<string | null>(initial.masked_target);
  const [code, setCode] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const { wait, arm } = useResendCountdown();

  useEffect(() => {
    arm(initial.resend_in);
  }, [arm, initial.resend_in]);

  const sendRecoveryCode = useCallback(
    async (requested: 'auto' | 'email' | 'telegram') => {
      setBusy(true);
      setError(undefined);
      try {
        const out = await api.passwordForgot({ identifier: username, channel: requested });
        if (out.sent_to === 'none') {
          setError('Не удалось отправить код восстановления. Проверьте привязку Telegram или почты.');
          return;
        }
        setChannel(out.sent_to);
        setAvailableChannels(out.available_channels);
        setMaskedTarget(out.masked_target);
        setCode('');
        arm(out.resend_in);
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [username, arm],
  );

  const submitReset = async (e: FormEvent) => {
    e.preventDefault();
    if (!code.trim() || newPassword.length < 6) return;
    setBusy(true);
    setError(undefined);
    try {
      await api.passwordReset({ identifier: username, channel, code: code.trim(), new_password: newPassword });
      await onSuccess();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const otherChannel = availableChannels.find((c) => c !== channel);

  return (
    <form onSubmit={submitReset} aria-labelledby="sec-password-heading" className="space-y-3">
      <p className="text-sm text-muted">
        Код отправлен {channel === 'telegram' ? 'в Telegram' : 'на почту'}
        {maskedTarget ? <> (<span className="select-text font-semibold text-fg">{maskedTarget}</span>)</> : null}.
      </p>
      {error && <Notice kind="error">{error}</Notice>}
      <Field label="Код подтверждения" htmlFor={`${formId}-code`}>
        <input
          id={`${formId}-code`}
          name="otp"
          type="text"
          inputMode="numeric"
          autoComplete="one-time-code"
          maxLength={12}
          placeholder="000000"
          className="input min-h-12 font-mono tracking-[0.35em]"
          {...PLAIN_INPUT}
          value={code}
          onChange={(e) => setCode(e.target.value)}
          required
        />
      </Field>
      <Field label="Новый пароль" htmlFor={`${formId}-new-password`}>
        <PasswordInput id={`${formId}-new-password`} name="new_password" autoComplete="new-password" minLength={6} placeholder="Не короче 6 символов" value={newPassword} onChange={setNewPassword} enterKeyHint="done" />
      </Field>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <button type="button" disabled={busy || wait > 0} onClick={() => void sendRecoveryCode(channel)} className="min-h-11 text-sm font-semibold text-accent disabled:text-dim">
          {wait > 0 ? `Отправить ещё раз через ${wait} с` : 'Отправить ещё раз'}
        </button>
        {otherChannel && (
          <button type="button" disabled={busy} onClick={() => void sendRecoveryCode(otherChannel)} className="min-h-11 text-sm font-semibold text-accent">
            {otherChannel === 'email' ? 'Отправить код на почту' : 'Отправить код в Telegram'}
          </button>
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="primary" className="min-h-11" busy={busy}>Установить новый пароль</Button>
        <Button type="button" variant="ghost" className="min-h-11" onClick={onCancel}>Вспомнил текущий пароль</Button>
      </div>
    </form>
  );
}

function PasswordSecuritySection({
  username,
  sec,
  onUpdated,
  onReload,
  onRefreshSession,
}: {
  username: string;
  sec: SecurityStatusOut;
  onUpdated: (next: SecurityStatusOut) => void;
  onReload: () => void;
  onRefreshSession: () => Promise<void>;
}) {
  const formId = useId();
  const [recoveryInit, setRecoveryInit] = useState<(ForgotOut & { sent_to: 'email' | 'telegram' }) | null>(null);
  const [forgotBusy, setForgotBusy] = useState(false);
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [revokeOthers, setRevokeOthers] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const canRecover = sec.telegram_linked || Boolean(sec.email && sec.email_configured);

  const startForgot = async () => {
    setForgotBusy(true);
    setError(undefined);
    try {
      const out = await api.passwordForgot({ identifier: username, channel: 'auto' });
      if (out.sent_to === 'none') {
        setError('Не удалось отправить код восстановления. Проверьте привязку Telegram или почты.');
        return;
      }
      setRecoveryInit({ ...out, sent_to: out.sent_to });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setForgotBusy(false);
    }
  };

  const submitChange = async (e: FormEvent) => {
    e.preventDefault();
    if (!currentPassword || newPassword.length < 6) return;
    setBusy(true);
    setError(undefined);
    try {
      const next = await api.passwordChange({ current_password: currentPassword, new_password: newPassword, revoke_others: revokeOthers });
      onUpdated(next);
      setCurrentPassword('');
      setNewPassword('');
      toast('Пароль обновлён', 'success');
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="sec-password-heading">
      <h2 id="sec-password-heading" className="px-2 pb-1.5 text-[17px] font-semibold tracking-tight">
        Пароль аккаунта (HomeMusic и внешние Subsonic-плееры)
      </h2>
      <div className="card space-y-3 border border-line/60 p-4">
        {recoveryInit ? (
          <PasswordRecoveryFallback
            username={username}
            initial={recoveryInit}
            onCancel={() => setRecoveryInit(null)}
            onSuccess={async () => {
              setRecoveryInit(null);
              onReload();
              await onRefreshSession();
              toast('Новый пароль установлен', 'success');
            }}
          />
        ) : (
          <form onSubmit={submitChange} aria-labelledby="sec-password-heading" className="space-y-3.5">
            <div>
              <Field label="Текущий пароль" htmlFor={`${formId}-current`}>
                <PasswordInput id={`${formId}-current`} name="current_password" autoComplete="current-password" value={currentPassword} onChange={setCurrentPassword} enterKeyHint="next" />
              </Field>
              {canRecover && (
                <div className="mt-1 flex justify-end">
                  <button type="button" disabled={forgotBusy} onClick={() => void startForgot()} className="min-h-11 px-1 text-sm font-semibold text-accent hover:underline disabled:text-dim">
                    {forgotBusy ? 'Отправляю код…' : 'Не помню текущий пароль'}
                  </button>
                </div>
              )}
            </div>
            <Field label="Новый пароль" htmlFor={`${formId}-new`}>
              <PasswordInput id={`${formId}-new`} name="new_password" autoComplete="new-password" minLength={6} placeholder="Не короче 6 символов" value={newPassword} onChange={setNewPassword} enterKeyHint="done" />
            </Field>
            <label className="flex min-h-11 cursor-pointer items-center gap-3 rounded-xl px-1 text-sm text-fg">
              <input type="checkbox" name="revoke_others" checked={revokeOthers} onChange={(e) => setRevokeOthers(e.target.checked)} className="size-5 shrink-0 accent-accent" />
              <span>Выйти на остальных устройствах</span>
            </label>
            {error && <Notice kind="error">{error}</Notice>}
            <Button type="submit" variant="primary" className="min-h-11" busy={busy}>Обновить пароль</Button>
          </form>
        )}
      </div>
    </section>
  );
}

function SessionsSecuritySection({ sec, onUpdated }: { sec: SecurityStatusOut; onUpdated: (next: SecurityStatusOut) => void }) {
  const [busy, setBusy] = useState(false);

  const revokeOthers = async () => {
    const ok = await confirmDialog({
      title: 'Выйти на всех других устройствах?',
      body: 'Все остальные браузеры и приложения потребуют повторного входа, текущее устройство останется в сети.',
      okLabel: 'Выйти везде, кроме этого',
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    const next = await attempt(() => api.revokeOtherSessions(), 'Остальные сессии завершены');
    setBusy(false);
    if (next) onUpdated(next);
  };

  return (
    <section aria-labelledby="sec-sessions-heading">
      <h2 id="sec-sessions-heading" className="px-2 pb-1.5 text-[17px] font-semibold tracking-tight">Активные сессии</h2>
      <div className="card space-y-3 border border-line/60 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-sm text-fg">
            Активных сессий: <span className="font-semibold tabular-nums">{sec.sessions_count}</span>
          </div>
          {sec.sessions_count > 1 && (
            <Button type="button" variant="danger" small className="min-h-11" busy={busy} onClick={() => void revokeOthers()}>
              Выйти на всех других устройствах
            </Button>
          )}
        </div>
        <p className="text-xs text-muted">
          {sec.sessions_count <= 1
            ? 'Сейчас открыта только текущая сессия на этом устройстве.'
            : 'Если вы входили на чужом устройстве или потеряли телефон, завершите все остальные сессии.'}
        </p>
      </div>
    </section>
  );
}

export function SecurityPage() {
  const { me, refresh } = useSession();
  const tgModalOpen = useTelegramSetup().open;
  const wasTgModalOpen = useRef(tgModalOpen);
  const query = useHubQuery({ queryKey: qk.system.security(), queryFn: (s) => api.authSecurity(s) });

  useEffect(() => {
    if (wasTgModalOpen.current && !tgModalOpen) query.reload();
    wasTgModalOpen.current = tgModalOpen;
  }, [tgModalOpen, query]);

  const sec = query.data;
  const applyUpdated = (next: SecurityStatusOut) => {
    queryClient.setQueryData(qk.system.security(), next);
    query.setData(next);
  };

  return (
    <div className="mx-auto max-w-2xl pb-6">
      <PageHeader title="Безопасность" back="/more?section=settings" />
      <div className="space-y-6 px-3 sm:px-5">
        {query.loading && !sec ? (
          <SkeletonRows n={5} />
        ) : query.error || !sec ? (
          <ErrorState text={query.error ?? 'Не удалось загрузить настройки безопасности'} onRetry={() => query.reload()} />
        ) : (
          <>
            {!sec.email && !sec.telegram_linked && (
              <Notice kind="warn">Привяжите Telegram или почту, чтобы вы всегда могли восстановить доступ, если забудете пароль.</Notice>
            )}
            <TelegramSecuritySection sec={sec} onReload={() => query.reload()} onRefreshSession={refresh} />
            <EmailSecuritySection sec={sec} onUpdated={applyUpdated} onRefreshSession={refresh} />
            <PasswordSecuritySection username={me.username} sec={sec} onUpdated={applyUpdated} onReload={() => query.reload()} onRefreshSession={refresh} />
            <PasskeysCard />
            <ApiTokensCard />
            <SessionsSecuritySection sec={sec} onUpdated={applyUpdated} />
          </>
        )}
      </div>
    </div>
  );
}
