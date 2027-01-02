import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type { MeOut, QrLoginStartOut, TelegramLoginStartOut } from '../api/types';
import { BrandIcon } from '../components/BrandIcon';
import { Icon } from '../components/Icon';
import { AppLogoTile } from '../components/AppLogo';
import { Button, Field, Notice, PasswordInput, buttonClass } from '../components/ui';
import { useInterval } from '../lib/hooks';
import { cancelIosWebAuth, isNativeIos, startIosWebAuth, supportsIosWebAuth } from '../lib/nativeIos';
import { humanizePasskeyError, isPasskeySupported, loginWithPasskey, startConditionalPasskeyLogin } from '../lib/passkeys';
import { encodeQrMatrix } from '../lib/qrCode';
import { matchPath, navigate, useRoute, type Route } from '../lib/router';

type Mode = 'login' | 'register' | 'email' | 'reset';

const PLAIN_INPUT = { autoCapitalize: 'none', autoCorrect: 'off', spellCheck: false } as const;

function inviteCodeFromRoute(route: Route): string {
  const match = matchPath('/invite/:code', route.path);
  return (match?.code ?? route.query.get('invite') ?? '').trim().toUpperCase();
}

function isIosSafariAuthSheet(): boolean {
  if (typeof window === 'undefined') return false;
  return new URLSearchParams(window.location.search).get('ios_auth') === '1';
}

const SUBTITLE: Record<Mode, string> = {
  login: 'Вход в медиатеку',
  register: 'Новый аккаунт по коду приглашения',
  email: 'Новый аккаунт по почте',
  reset: 'Восстановление пароля',
};

function QrCodeSvg({ value, fallback, size = 196 }: { value: string; fallback?: string; size?: number }) {
  let matrix: boolean[][];
  try {
    matrix = encodeQrMatrix(value);
  } catch {
    matrix = encodeQrMatrix(fallback ?? value.slice(0, 240));
  }
  const quiet = 4;
  const dim = matrix.length + quiet * 2;
  const paths: string[] = [];
  for (let r = 0; r < matrix.length; r++) {
    for (let c = 0; c < matrix.length; c++) {
      if (matrix[r][c]) paths.push(`M${c + quiet},${r + quiet}h1v1h-1z`);
    }
  }
  return (
    <svg
      width={size}
      height={size}
      viewBox={`0 0 ${dim} ${dim}`}
      role="img"
      aria-label="QR-код для входа"
      shapeRendering="crispEdges"
      className="rounded-xl bg-white p-1"
    >
      <rect width={dim} height={dim} fill="#ffffff" />
      <path d={paths.join('')} fill="#000000" />
    </svg>
  );
}

function QrLoginBlock({
  disabled,
  onCancelConditional,
  onApproved,
  onError,
}: {
  disabled: boolean;
  onCancelConditional: () => void;
  onApproved: (me: MeOut) => Promise<void>;
  onError: (msg: string | undefined) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<QrLoginStartOut | null>(null);
  const [expiresAt, setExpiresAt] = useState(0);
  const pollCtl = useRef<AbortController | null>(null);
  const refreshingRef = useRef(false);

  useEffect(() => () => pollCtl.current?.abort(), []);

  const startQr = useCallback(async () => {
    if (refreshingRef.current) return;
    refreshingRef.current = true;
    onCancelConditional();
    setBusy(true);
    onError(undefined);
    try {
      const out = await api.qrLoginStart();
      setPending(out);
      setExpiresAt(Date.now() + out.expires_in * 1000);
    } catch (err) {
      onError(errorMessage(err));
    } finally {
      refreshingRef.current = false;
      setBusy(false);
    }
  }, [onCancelConditional, onError]);

  const pollOnce = useCallback(async () => {
    if (!pending || pollCtl.current) return;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    if (expiresAt > 0 && Date.now() >= expiresAt) {
      void startQr();
      return;
    }
    const ctl = new AbortController();
    pollCtl.current = ctl;
    let approved = false;
    try {
      const res = await api.qrLoginPoll(pending.poll_token, ctl.signal);
      if (ctl.signal.aborted) return;
      if (res.status === 'approved') {
        setPending(null);
        approved = true;
      } else if (res.status === 'rejected') {
        setPending(null);
        onError('Вход по QR-коду отклонён на другом устройстве');
      } else if (res.status === 'expired') {
        void startQr();
      }
    } catch (err) {
      if (!ctl.signal.aborted) console.debug('qr login poll failed', err);
    } finally {
      if (pollCtl.current === ctl) pollCtl.current = null;
    }
    if (approved) {
      try {
        await onApproved(await api.me());
      } catch (err) {
        onError(errorMessage(err));
      }
    }
  }, [pending, expiresAt, startQr, onApproved, onError]);

  useInterval(() => void pollOnce(), pending ? 2000 : null);

  useEffect(() => {
    if (!pending) return;
    const onResume = () => {
      if (document.visibilityState === 'visible') void pollOnce();
    };
    document.addEventListener('visibilitychange', onResume);
    window.addEventListener('focus', onResume);
    return () => {
      document.removeEventListener('visibilitychange', onResume);
      window.removeEventListener('focus', onResume);
    };
  }, [pending, pollOnce]);

  if (pending) {
    return (
      <div className="space-y-3 rounded-2xl border border-line/70 bg-surface p-4 text-sm">
        <div className="flex justify-center">
          <QrCodeSvg value={pending.qr_url} fallback={pending.qr_code} />
        </div>
        <ol className="space-y-1.5 text-xs text-muted">
          <li>1. Откройте HomeMusic на телефоне</li>
          <li>2. Перейдите в Настройки → Безопасность → Подключить устройство (или наведите камеру телефона)</li>
          <li>3. Подтвердите вход</li>
        </ol>
        <div className="flex gap-2">
          <Button type="button" variant="secondary" small icon="refresh" className="min-h-11 flex-1" busy={busy} onClick={() => void startQr()}>
            Обновить код
          </Button>
          <Button
            type="button"
            variant="ghost"
            small
            className="min-h-11"
            onClick={() => {
              pollCtl.current?.abort();
              pollCtl.current = null;
              setPending(null);
            }}
          >
            Отмена
          </Button>
        </div>
      </div>
    );
  }

  return (
    <Button type="button" variant="secondary" block busy={busy} disabled={disabled} onClick={() => void startQr()}>
      <svg width={18} height={18} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <rect x="3" y="3" width="7" height="7" rx="1" />
        <rect x="14" y="3" width="7" height="7" rx="1" />
        <rect x="3" y="14" width="7" height="7" rx="1" />
        <path d="M14 14h3v3h-3zM18 18h3v3h-3zM14 20h1M20 14v1" />
      </svg>
      Войти по QR-коду
    </Button>
  );
}

function TelegramLoginBlock({
  disabled,
  onCancelConditional,
  onApproved,
  onError,
}: {
  disabled: boolean;
  onCancelConditional: () => void;
  onApproved: (me: MeOut) => Promise<void>;
  onError: (msg: string | undefined) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<TelegramLoginStartOut | null>(null);
  const [popupBlocked, setPopupBlocked] = useState(false);
  const openLinkRef = useRef<HTMLAnchorElement | null>(null);
  const pollCtl = useRef<AbortController | null>(null);

  useEffect(() => () => pollCtl.current?.abort(), []);

  useEffect(() => {
    if (pending && popupBlocked) openLinkRef.current?.focus();
  }, [pending, popupBlocked]);

  const pollOnce = useCallback(async () => {
    if (!pending || pollCtl.current) return;
    const ctl = new AbortController();
    pollCtl.current = ctl;
    let approvedUser: MeOut | undefined;
    try {
      const res = await api.telegramLoginPoll({ poll_token: pending.poll_token }, ctl.signal);
      if (ctl.signal.aborted) return;
      if (res.status === 'approved' && res.user) {
        setPending(null);
        approvedUser = res.user;
      } else if (res.status === 'rejected') {
        setPending(null);
        onError('Вход отклонён в Telegram');
      } else if (res.status === 'expired') {
        setPending(null);
        onError('Время ожидания истекло — нажмите «Войти через Telegram» ещё раз');
      }
    } catch (err) {
      if (!ctl.signal.aborted) console.debug('telegram login poll failed', err);
    } finally {
      if (pollCtl.current === ctl) pollCtl.current = null;
    }
    if (approvedUser) {
      try {
        await onApproved(approvedUser);
      } catch (err) {
        onError(errorMessage(err));
      }
    }
  }, [pending, onApproved, onError]);

  useInterval(() => void pollOnce(), pending ? 2000 : null);

  useEffect(() => {
    if (!pending) return;
    const onResume = () => {
      if (document.visibilityState === 'visible') void pollOnce();
    };
    document.addEventListener('visibilitychange', onResume);
    window.addEventListener('focus', onResume);
    return () => {
      document.removeEventListener('visibilitychange', onResume);
      window.removeEventListener('focus', onResume);
    };
  }, [pending, pollOnce]);

  const start = async () => {
    onCancelConditional();
    setBusy(true);
    onError(undefined);
    try {
      const out = await api.telegramLoginStart();
      const opened = window.open(out.start_url, '_blank', 'noopener,noreferrer');
      setPopupBlocked(!opened);
      setPending(out);
    } catch (err) {
      onError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  if (pending) {
    return (
      <div className="space-y-3 rounded-2xl border border-line/70 bg-surface p-3.5 text-sm">
        <div className="flex items-start gap-2.5">
          <BrandIcon service="telegram" size={20} className="mt-0.5 shrink-0" />
          <p className="text-fg">
            Подтвердите вход в чате с <span className="font-semibold">@{pending.bot_username}</span> в Telegram и вернитесь сюда.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <a
            ref={openLinkRef}
            href={pending.start_url}
            target="_blank"
            rel="noopener noreferrer"
            className={buttonClass('primary', true, 'min-h-11 flex-1')}
          >
            <Icon name="external" size={16} />
            {popupBlocked ? `Открыть @${pending.bot_username}` : 'Открыть Telegram ещё раз'}
          </a>
          <Button
            type="button"
            variant="ghost"
            small
            className="min-h-11"
            onClick={() => {
              pollCtl.current?.abort();
              pollCtl.current = null;
              setPending(null);
            }}
          >
            Отмена
          </Button>
        </div>
      </div>
    );
  }

  return (
    <Button type="button" variant="secondary" block busy={busy} disabled={disabled} onClick={() => void start()}>
      <BrandIcon service="telegram" size={18} />
      Войти через Telegram
    </Button>
  );
}

function PasswordResetForm({
  initialIdentifier,
  onSuccess,
}: {
  initialIdentifier: string;
  onSuccess: (me: MeOut) => Promise<void>;
}) {
  const [identifier, setIdentifier] = useState(initialIdentifier);
  const [sent, setSent] = useState(false);
  const [channel, setChannel] = useState<'email' | 'telegram'>('email');
  const [availableChannels, setAvailableChannels] = useState<('email' | 'telegram')[]>([]);
  const [maskedTarget, setMaskedTarget] = useState<string | null>(null);
  const [code, setCode] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [resendAt, setResendAt] = useState(0);
  const [now, setNow] = useState(() => Date.now());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (resendAt <= now) return;
    const t = window.setTimeout(() => setNow(Date.now()), 1000);
    return () => window.clearTimeout(t);
  }, [resendAt, now]);

  const sendCode = async (requested: 'auto' | 'email' | 'telegram') => {
    const id = identifier.trim();
    if (!id) return;
    setBusy(true);
    setError(undefined);
    try {
      const out = await api.passwordForgot({ identifier: id, channel: requested });
      if (out.sent_to === 'none') {
        setError('Не удалось найти аккаунт или у него не привязаны почта и Telegram. Обратитесь к администратору.');
        return;
      }
      setChannel(out.sent_to);
      setAvailableChannels(out.available_channels);
      setMaskedTarget(out.masked_target);
      setSent(true);
      setCode('');
      setResendAt(Date.now() + out.resend_in * 1000);
      setNow(Date.now());
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!sent) {
      await sendCode('auto');
      return;
    }
    if (!code.trim() || !newPassword) return;
    setBusy(true);
    setError(undefined);
    try {
      await onSuccess(await api.passwordReset({ identifier: identifier.trim(), channel, code: code.trim(), new_password: newPassword }));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const wait = Math.max(0, Math.ceil((resendAt - now) / 1000));
  const otherChannel = availableChannels.find((c) => c !== channel);

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      <Field label="Имя или почта" htmlFor="reset-identifier">
        <input
          id="reset-identifier"
          name="username"
          className="input"
          autoComplete="username"
          enterKeyHint="next"
          readOnly={sent}
          {...PLAIN_INPUT}
          value={identifier}
          onChange={(e) => setIdentifier(e.target.value)}
          required
        />
      </Field>
      {sent && (
        <PasswordResetFields
          channel={channel}
          maskedTarget={maskedTarget}
          code={code}
          onCodeChange={setCode}
          newPassword={newPassword}
          onNewPasswordChange={setNewPassword}
          busy={busy}
          wait={wait}
          otherChannel={otherChannel}
          onResend={() => void sendCode(channel)}
          onSwitchChannel={otherChannel ? () => void sendCode(otherChannel) : undefined}
          onResetAccount={() => {
            setSent(false);
            setCode('');
            setError(undefined);
          }}
        />
      )}
      {error && <Notice kind="error">{error}</Notice>}
      <Button type="submit" variant="primary" block busy={busy}>
        {sent ? 'Сохранить пароль и войти' : 'Получить код'}
      </Button>
    </form>
  );
}

function PasswordResetFields({
  channel,
  maskedTarget,
  code,
  onCodeChange,
  newPassword,
  onNewPasswordChange,
  busy,
  wait,
  otherChannel,
  onResend,
  onSwitchChannel,
  onResetAccount,
}: {
  channel: 'email' | 'telegram';
  maskedTarget: string | null;
  code: string;
  onCodeChange: (v: string) => void;
  newPassword: string;
  onNewPasswordChange: (v: string) => void;
  busy: boolean;
  wait: number;
  otherChannel: 'email' | 'telegram' | undefined;
  onResend: () => void;
  onSwitchChannel?: () => void;
  onResetAccount: () => void;
}) {
  return (
    <>
      <p className="text-sm text-muted">
        Код отправлен {channel === 'telegram' ? 'в Telegram' : 'на почту'}
        {maskedTarget ? <> (<span className="font-semibold text-fg">{maskedTarget}</span>)</> : null}.
      </p>
      <Field label="Код подтверждения" htmlFor="reset-otp">
        <input
          id="reset-otp"
          name="otp"
          className="input font-mono tracking-[0.4em]"
          placeholder="000000"
          inputMode="numeric"
          autoComplete="one-time-code"
          maxLength={12}
          {...PLAIN_INPUT}
          value={code}
          onChange={(e) => onCodeChange(e.target.value)}
          required
        />
      </Field>
      <Field label="Новый пароль" htmlFor="reset-new-password">
        <PasswordInput
          id="reset-new-password"
          name="new_password"
          autoComplete="new-password"
          minLength={6}
          placeholder="Не короче 6 символов"
          enterKeyHint="done"
          value={newPassword}
          onChange={onNewPasswordChange}
        />
      </Field>
      <div className="flex flex-wrap gap-x-4">
        <button type="button" className="min-h-11 text-sm font-semibold text-accent disabled:text-dim" disabled={busy || wait > 0} onClick={onResend}>
          {wait > 0 ? `Отправить ещё раз через ${wait} с` : 'Отправить ещё раз'}
        </button>
        {onSwitchChannel && otherChannel && (
          <button type="button" className="min-h-11 text-sm font-semibold text-accent" disabled={busy} onClick={onSwitchChannel}>
            {otherChannel === 'email' ? 'Отправить код на почту' : 'Отправить код в Telegram'}
          </button>
        )}
        <button type="button" className="min-h-11 text-sm font-semibold text-accent" onClick={onResetAccount}>
          Другой аккаунт
        </button>
      </div>
    </>
  );
}

export function LoginPage({ onLogin }: { onLogin: (me: MeOut) => void }) {
  const route = useRoute();
  const nativeIos = isNativeIos();
  const iosWebAuth = nativeIos && supportsIosWebAuth();
  const iosAuthSheet = isIosSafariAuthSheet();
  const passkeyAvailable = !nativeIos && isPasskeySupported();
  const routeInvite = inviteCodeFromRoute(route);
  const [appliedInvite, setAppliedInvite] = useState(routeInvite);
  const [mode, setMode] = useState<Mode>(() => (routeInvite ? 'register' : 'login'));
  const [emailSignup, setEmailSignup] = useState(false);
  const [telegramLogin, setTelegramLogin] = useState(false);
  const [code, setCode] = useState(() => routeInvite);
  const [email, setEmail] = useState('');
  const [sentTo, setSentTo] = useState<string>();
  const [resendAt, setResendAt] = useState(0);
  const [now, setNow] = useState(() => Date.now());
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [password2, setPassword2] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [passkeyBusy, setPasskeyBusy] = useState(false);
  const [error, setError] = useState<string>();
  const conditionalAbort = useRef<AbortController | null>(null);

  if (routeInvite !== appliedInvite) {
    setAppliedInvite(routeInvite);
    if (routeInvite) {
      setMode('register');
      setCode(routeInvite);
      setError(undefined);
    }
  }

  const finishLogin = useCallback(
    async (me: MeOut) => {
      if (iosAuthSheet) {
        const handoff = await api.iosAuthHandoff();
        window.location.replace(handoff.redirect_url);
        return;
      }
      onLogin(me);
    },
    [iosAuthSheet, onLogin],
  );

  useEffect(() => {
    const ctl = new AbortController();
    api.authOptions(ctl.signal).then(
      (o) => {
        setEmailSignup(!!o.email_signup);
        setTelegramLogin(!!o.telegram_login);
      },
      (err) => console.debug('auth options unavailable', err),
    );
    return () => ctl.abort();
  }, []);

  useEffect(() => {
    if (mode !== 'login' || !passkeyAvailable) return;
    const ctl = new AbortController();
    conditionalAbort.current = ctl;
    startConditionalPasskeyLogin(ctl.signal)
      .then((me) => {
        if (me && !ctl.signal.aborted) return finishLogin(me);
        return undefined;
      })
      .catch((err) => {
        if (!ctl.signal.aborted) setError(humanizePasskeyError(err));
      });
    return () => {
      ctl.abort();
      if (conditionalAbort.current === ctl) conditionalAbort.current = null;
    };
  }, [mode, passkeyAvailable, finishLogin]);

  useEffect(() => {
    if (resendAt <= now) return;
    const t = window.setTimeout(() => setNow(Date.now()), 1000);
    return () => window.clearTimeout(t);
  }, [resendAt, now]);

  const switchTo = (m: Mode) => {
    setMode(m);
    setError(undefined);
    setCode('');
    setPassword('');
    setPassword2('');
    setShowPassword(false);
    if (routeInvite) navigate('/', { replace: true });
  };

  const handlePasskeyButton = async () => {
    conditionalAbort.current?.abort();
    conditionalAbort.current = null;
    setPasskeyBusy(true);
    setError(undefined);
    try {
      if (nativeIos) {
        const res = await startIosWebAuth('/?ios_auth=1');
        if (res.kind === 'code' && res.value) {
          const me = await api.iosAuthExchange(res.value);
          onLogin(me);
        } else if (res.kind === 'failed' && res.value) {
          setError(res.value);
        }
      } else {
        const me = await loginWithPasskey();
        if (me) await finishLogin(me);
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setPasskeyBusy(false);
    }
  };

  const sendLetter = async () => {
    setBusy(true);
    setError(undefined);
    try {
      const out = await api.emailCode({ email: email.trim() });
      setSentTo(email.trim());
      setCode('');
      setResendAt(Date.now() + out.resend_in * 1000);
      setNow(Date.now());
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const awaitingLetter = mode === 'email' && sentTo === undefined;
  const newAccount = mode !== 'login';
  const mismatch = newAccount && password2 !== '' && password !== password2;

  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (awaitingLetter) {
      if (!email.trim()) return;
      return void sendLetter();
    }
    const form = e.currentTarget;
    const formUser = (new FormData(form).get('username') as string | null)?.trim() ?? username.trim();
    const formPass = (new FormData(form).get('password') as string | null) ?? password;
    if (!formUser || !formPass) return;
    if (newAccount && (!code.trim() || formPass !== password2)) return;

    conditionalAbort.current?.abort();
    if (nativeIos) cancelIosWebAuth();
    setPasskeyBusy(false);
    setBusy(true);
    setError(undefined);
    try {
      const body = { username: formUser, password: formPass };
      const me =
        mode === 'login'
          ? await api.login(body)
          : mode === 'register'
            ? await api.register({ ...body, code: code.trim() })
            : await api.emailRegister({ ...body, code: code.trim(), email: sentTo ?? email.trim() });
      await finishLogin(me);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const wait = Math.max(0, Math.ceil((resendAt - now) / 1000));
  const passwordId = mode === 'login' ? 'current-password' : 'new-password';

  return (
    <div className="pt-safe flex min-h-dvh flex-col justify-center bg-bg px-6 pb-safe">
      <div className="mx-auto w-full max-w-sm py-8">
        <div className="mb-7 grid grid-cols-[auto_1fr] items-center gap-x-4 gap-y-1">
          <AppLogoTile size={56} className="row-span-2" />
          <h1 className="text-2xl font-bold tracking-tight">HomeMusic</h1>
          <p className="text-sm text-muted">{SUBTITLE[mode]}</p>
        </div>

        {mode === 'login' && (
          <div className="mb-5 space-y-3">
            {(iosWebAuth || passkeyAvailable) && (
              <Button
                type="button"
                variant={iosWebAuth ? 'primary' : 'secondary'}
                icon="key"
                block
                busy={passkeyBusy}
                disabled={busy}
                onClick={() => void handlePasskeyButton()}
              >
                {iosWebAuth ? 'Войти с Face ID или паролем iPhone' : 'Войти по ключу доступа (Passkey)'}
              </Button>
            )}
            {passkeyBusy && iosWebAuth && (
              <button
                type="button"
                onClick={() => {
                  cancelIosWebAuth();
                  setPasskeyBusy(false);
                }}
                className="block w-full text-center text-xs font-medium text-muted hover:text-fg"
              >
                Отменить вход через iOS
              </button>
            )}
            {telegramLogin && (
              <TelegramLoginBlock
                disabled={busy || passkeyBusy}
                onCancelConditional={() => {
                  conditionalAbort.current?.abort();
                  conditionalAbort.current = null;
                }}
                onApproved={finishLogin}
                onError={setError}
              />
            )}
            <QrLoginBlock
              disabled={busy || passkeyBusy}
              onCancelConditional={() => {
                conditionalAbort.current?.abort();
                conditionalAbort.current = null;
              }}
              onApproved={finishLogin}
              onError={setError}
            />
            <div className="flex items-center gap-3 text-xs text-dim">
              <span className="h-px flex-1 bg-line" />
              <span>или логин и пароль</span>
              <span className="h-px flex-1 bg-line" />
            </div>
          </div>
        )}
        {mode === 'login' && nativeIos && !iosWebAuth && (
          <p className="mb-4 rounded-xl bg-surface px-3.5 py-2.5 text-xs text-muted">
            Для входа с Face ID обновите приложение HomeMusic (.ipa) до свежей сборки.
          </p>
        )}

        {mode === 'reset' ? (
          <PasswordResetForm initialIdentifier={username} onSuccess={finishLogin} />
        ) : (
        <form onSubmit={submit} className="space-y-4">
          {mode === 'register' && (
            <Field label="Код приглашения" htmlFor="invite-code">
              <input
                id="invite-code"
                name="invite_code"
                className="input font-mono uppercase tracking-widest"
                placeholder="ABCD-EFGH"
                autoComplete="one-time-code"
                {...PLAIN_INPUT}
                value={code}
                onChange={(e) => setCode(e.target.value)}
                required
              />
            </Field>
          )}
          {mode === 'email' && (
            <Field label="Почта" htmlFor="signup-email">
              <input
                id="signup-email"
                name="email"
                className="input"
                type="email"
                inputMode="email"
                autoComplete="email"
                placeholder="name@example.com"
                {...PLAIN_INPUT}
                value={email}
                readOnly={sentTo !== undefined}
                onChange={(e) => setEmail(e.target.value)}
                required
              />
            </Field>
          )}
          {mode === 'email' && sentTo !== undefined && (
            <>
              <p className="text-sm text-muted">
                Письмо с кодом отправлено на <span className="font-semibold text-fg">{sentTo}</span>. Если его нет, загляните
                в «Спам».
              </p>
              <Field label="Код из письма" htmlFor="email-otp">
                <input
                  id="email-otp"
                  name="otp"
                  className="input font-mono tracking-[0.4em]"
                  placeholder="000000"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  maxLength={12}
                  {...PLAIN_INPUT}
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  required
                />
              </Field>
              <div className="flex flex-wrap gap-x-4">
                <button
                  type="button"
                  className="min-h-11 text-sm font-semibold text-accent disabled:text-dim"
                  disabled={busy || wait > 0}
                  onClick={sendLetter}
                >
                  {wait > 0 ? `Отправить ещё раз через ${wait} с` : 'Отправить ещё раз'}
                </button>
                <button
                  type="button"
                  className="min-h-11 text-sm font-semibold text-accent"
                  onClick={() => {
                    setSentTo(undefined);
                    setError(undefined);
                  }}
                >
                  Другая почта
                </button>
              </div>
            </>
          )}
          {!awaitingLetter && (
            <>
              <Field label={mode === 'login' ? 'Имя или почта' : 'Имя'} htmlFor="username">
                <input
                  id="username"
                  name="username"
                  className="input"
                  autoComplete={mode === 'login' && passkeyAvailable ? 'username webauthn' : 'username'}
                  enterKeyHint="next"
                  {...PLAIN_INPUT}
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  required
                />
              </Field>
              <Field label="Пароль" htmlFor={passwordId}>
                <PasswordInput
                  id={passwordId}
                  name="password"
                  autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                  enterKeyHint={newAccount ? 'next' : 'done'}
                  value={password}
                  onChange={setPassword}
                  shown={showPassword}
                  onShownChange={setShowPassword}
                />
                {mode === 'login' && (emailSignup || telegramLogin) && (
                  <div className="mt-1 flex justify-end">
                    <button type="button" className="min-h-11 text-sm font-semibold text-accent" onClick={() => switchTo('reset')}>
                      Забыли пароль?
                    </button>
                  </div>
                )}
              </Field>
              {newAccount && (
                <Field label="Пароль ещё раз" htmlFor="new-password-confirm">
                  <input
                    id="new-password-confirm"
                    name="password_confirm"
                    className="input"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete="new-password"
                    enterKeyHint="done"
                    {...(showPassword ? PLAIN_INPUT : {})}
                    value={password2}
                    onChange={(e) => setPassword2(e.target.value)}
                    required
                  />
                </Field>
              )}
            </>
          )}
          {mismatch && <Notice kind="error">Пароли не совпадают</Notice>}
          {error && <Notice kind="error">{error}</Notice>}
          <Button type="submit" variant={mode === 'login' && iosWebAuth ? 'secondary' : 'primary'} block busy={busy}>
            {mode === 'login' ? 'Войти' : awaitingLetter ? 'Получить код' : 'Создать аккаунт'}
          </Button>
        </form>
        )}
        <div className="mt-6 flex flex-col items-center">
          {mode === 'login' ? (
            <>
              {emailSignup && (
                <button type="button" className="min-h-11 text-sm font-semibold text-accent" onClick={() => switchTo('email')}>
                  Зарегистрироваться по почте
                </button>
              )}
              <button type="button" className="min-h-11 text-sm font-semibold text-accent" onClick={() => switchTo('register')}>
                У меня есть код приглашения
              </button>
            </>
          ) : (
            <button type="button" className="min-h-11 text-sm font-semibold text-accent" onClick={() => switchTo('login')}>
              {mode === 'reset' ? 'Вернуться ко входу' : 'У меня уже есть аккаунт'}
            </button>
          )}
        </div>
        <p className="mt-2 text-center text-xs text-dim">
          {mode === 'login'
            ? emailSignup
              ? 'Аккаунт создаётся по почте или по приглашению администратора. Те же имя и пароль подходят для плеера.'
              : 'Код приглашения выдаёт администратор. С этим же аккаунтом можно войти в плеер.'
            : mode === 'reset'
              ? 'Код придёт в привязанный Telegram или на почту. Если ничего не привязано, пароль может сбросить администратор.'
              : awaitingLetter
                ? 'Пришлём на почту код из 6 цифр: он подтвердит, что адрес ваш.'
                : 'Имя — латиницей или по-русски, без пробелов; пароль — не короче 6 символов.'}
        </p>
      </div>
    </div>
  );
}
