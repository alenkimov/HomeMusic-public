import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type { MeOut } from '../api/types';
import { Icon } from '../components/Icon';
import { AppLogoTile } from '../components/AppLogo';
import { Button, Field, Notice } from '../components/ui';
import { cancelIosWebAuth, isNativeIos, startIosWebAuth, supportsIosWebAuth } from '../lib/nativeIos';
import { humanizePasskeyError, isPasskeySupported, loginWithPasskey, startConditionalPasskeyLogin } from '../lib/passkeys';
import { matchPath, navigate, useRoute, type Route } from '../lib/router';

type Mode = 'login' | 'register' | 'email';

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
};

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
      (o) => setEmailSignup(!!o.email_signup),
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

  const plain = { autoCapitalize: 'none', autoCorrect: 'off', spellCheck: false } as const;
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

        {mode === 'login' && (iosWebAuth || passkeyAvailable) && (
          <div className="mb-5 space-y-3">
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

        <form onSubmit={submit} className="space-y-4">
          {mode === 'register' && (
            <Field label="Код приглашения" htmlFor="invite-code">
              <input
                id="invite-code"
                name="invite_code"
                className="input font-mono uppercase tracking-widest"
                placeholder="ABCD-EFGH"
                autoComplete="one-time-code"
                {...plain}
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
                {...plain}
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
                  {...plain}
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
                  {...plain}
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  required
                />
              </Field>
              <Field label="Пароль" htmlFor={passwordId}>
                <div className="relative">
                  <input
                    id={passwordId}
                    name="password"
                    className="input pr-12"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                    enterKeyHint={newAccount ? 'next' : 'done'}
                    {...(showPassword ? plain : {})}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                  />
                  <button
                    type="button"
                    aria-label={showPassword ? 'Скрыть пароль' : 'Показать пароль'}
                    aria-pressed={showPassword}
                    onClick={() => setShowPassword((v) => !v)}
                    className="absolute inset-y-0 right-1 grid w-11 place-items-center rounded-lg text-muted transition-colors hover:text-fg"
                  >
                    <Icon name={showPassword ? 'eyeOff' : 'eye'} size={18} />
                  </button>
                </div>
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
                    {...(showPassword ? plain : {})}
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
              У меня уже есть аккаунт
            </button>
          )}
        </div>
        <p className="mt-2 text-center text-xs text-dim">
          {mode === 'login'
            ? emailSignup
              ? 'Аккаунт создаётся по почте или по приглашению администратора. Те же имя и пароль подходят для плеера.'
              : 'Код приглашения выдаёт администратор. С этим же аккаунтом можно войти в плеер.'
            : awaitingLetter
              ? 'Пришлём на почту код из 6 цифр: он подтвердит, что адрес ваш.'
              : 'Имя — латиницей или по-русски, без пробелов; пароль — не короче 6 символов.'}
        </p>
      </div>
    </div>
  );
}
