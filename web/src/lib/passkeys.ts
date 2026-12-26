/** Native WebAuthn Passkeys client (Face ID, Touch ID, Windows Hello, Android, password managers).
 *
 * Uses native W3C WebAuthn JSON helpers (`parseCreationOptionsFromJSON`, `parseRequestOptionsFromJSON`, `cred.toJSON()`)
 * with unpadded Base64URL fallback for older Safari builds, plus WebAuthn Signal API (`signalUnknownCredential`,
 * `signalAllAcceptedCredentials`) so authenticators immediately purge deleted or orphaned credentials.
 */

import { ApiError, api } from '../api/client';
import type {
  MeOut,
  PasskeyCreationOptionsOut,
  PasskeyListOut,
  PasskeyLoginVerifyIn,
  PasskeyOut,
  PasskeyRegisterVerifyIn,
  PasskeyRequestOptionsOut,
} from '../api/types';

const BASE64URL_RE = /^[A-Za-z0-9_-]+$/;
const VALID_TRANSPORTS = new Set<AuthenticatorTransport>([
  'ble',
  'hybrid',
  'internal',
  'nfc',
  'usb',
]);

interface SignalUnknownParams {
  rpId: string;
  credentialId: string;
}

interface SignalAcceptedParams {
  rpId: string;
  userId: string;
  allAcceptedCredentialIds: string[];
}

interface PublicKeyCredentialStatics {
  isConditionalMediationAvailable?: () => Promise<boolean>;
  parseCreationOptionsFromJSON?: (opts: unknown) => PublicKeyCredentialCreationOptions;
  parseRequestOptionsFromJSON?: (opts: unknown) => PublicKeyCredentialRequestOptions;
  signalUnknownCredential?: (params: SignalUnknownParams) => Promise<void>;
  signalAllAcceptedCredentials?: (params: SignalAcceptedParams) => Promise<void>;
}

function pkStatics(): PublicKeyCredentialStatics | null {
  if (typeof window === 'undefined' || typeof window.PublicKeyCredential === 'undefined') return null;
  return window.PublicKeyCredential as PublicKeyCredentialStatics;
}

export function isPasskeySupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.PublicKeyCredential !== 'undefined' &&
    typeof navigator !== 'undefined' &&
    typeof navigator.credentials?.get === 'function' &&
    typeof navigator.credentials?.create === 'function'
  );
}

export async function isConditionalPasskeySupported(): Promise<boolean> {
  const pk = pkStatics();
  if (!pk || typeof pk.isConditionalMediationAvailable !== 'function') return false;
  try {
    return await pk.isConditionalMediationAvailable();
  } catch {
    return false;
  }
}

export function isValidBase64Url(value: string): boolean {
  return value.length > 0 && BASE64URL_RE.test(value);
}

export function base64UrlToBytes(b64url: string): Uint8Array<ArrayBuffer> {
  const norm = b64url.trim().replace(/-/g, '+').replace(/_/g, '/');
  const pad = norm.length % 4 === 0 ? '' : '='.repeat(4 - (norm.length % 4));
  const bin = atob(norm + pad);
  const out = new Uint8Array(new ArrayBuffer(bin.length));
  for (let i = 0; i < bin.length; i += 1) {
    out[i] = bin.charCodeAt(i);
  }
  return out;
}

export function bytesToBase64Url(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 1) {
    bin += String.fromCharCode(bytes[i]);
  }
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function toTransports(list: readonly string[] | null | undefined): AuthenticatorTransport[] | undefined {
  if (!list || list.length === 0) return undefined;
  const filtered = list.filter((t): t is AuthenticatorTransport => VALID_TRANSPORTS.has(t as AuthenticatorTransport));
  return filtered.length > 0 ? filtered : undefined;
}

function buildCreationOptions(opts: PasskeyCreationOptionsOut): PublicKeyCredentialCreationOptions {
  const pk = pkStatics();
  if (pk && typeof pk.parseCreationOptionsFromJSON === 'function') {
    return pk.parseCreationOptionsFromJSON(opts);
  }
  const sel = opts.authenticatorSelection;
  return {
    rp: { name: opts.rp.name, id: opts.rp.id },
    user: {
      id: base64UrlToBytes(opts.user.id),
      name: opts.user.name,
      displayName: opts.user.displayName,
    },
    challenge: base64UrlToBytes(opts.challenge),
    pubKeyCredParams: opts.pubKeyCredParams.map((p) => ({ type: 'public-key', alg: p.alg })),
    timeout: opts.timeout ?? 60000,
    attestation: (opts.attestation ?? 'none') as AttestationConveyancePreference,
    excludeCredentials: (opts.excludeCredentials ?? []).map((d) => ({
      id: base64UrlToBytes(d.id),
      type: 'public-key',
      transports: toTransports(d.transports),
    })),
    authenticatorSelection: sel
      ? {
          authenticatorAttachment: (sel.authenticatorAttachment ?? undefined) as AuthenticatorAttachment | undefined,
          residentKey: (sel.residentKey ?? undefined) as ResidentKeyRequirement | undefined,
          requireResidentKey: sel.requireResidentKey ?? undefined,
          userVerification: (sel.userVerification ?? undefined) as UserVerificationRequirement | undefined,
        }
      : undefined,
  };
}

function buildRequestOptions(opts: PasskeyRequestOptionsOut): PublicKeyCredentialRequestOptions {
  const pk = pkStatics();
  if (pk && typeof pk.parseRequestOptionsFromJSON === 'function') {
    return pk.parseRequestOptionsFromJSON(opts);
  }
  return {
    challenge: base64UrlToBytes(opts.challenge),
    timeout: opts.timeout ?? 60000,
    rpId: opts.rpId,
    userVerification: (opts.userVerification ?? 'preferred') as UserVerificationRequirement,
    allowCredentials: (opts.allowCredentials ?? []).map((d) => ({
      id: base64UrlToBytes(d.id),
      type: 'public-key',
      transports: toTransports(d.transports),
    })),
  };
}

function serializeRegistration(cred: PublicKeyCredential, customName?: string): PasskeyRegisterVerifyIn {
  const resp = cred.response as AuthenticatorAttestationResponse;
  const transports = typeof resp.getTransports === 'function' ? resp.getTransports() : [];
  const pubKey = typeof resp.getPublicKey === 'function' ? resp.getPublicKey() : null;
  const alg = typeof resp.getPublicKeyAlgorithm === 'function' ? resp.getPublicKeyAlgorithm() : undefined;
  const authData = typeof resp.getAuthenticatorData === 'function' ? resp.getAuthenticatorData() : null;
  return {
    id: cred.id.replace(/=+$/, ''),
    rawId: bytesToBase64Url(cred.rawId),
    type: 'public-key',
    authenticatorAttachment: cred.authenticatorAttachment ?? undefined,
    clientExtensionResults: {},
    response: {
      clientDataJSON: bytesToBase64Url(resp.clientDataJSON),
      attestationObject: bytesToBase64Url(resp.attestationObject),
      transports,
      publicKey: pubKey ? bytesToBase64Url(pubKey) : undefined,
      publicKeyAlgorithm: typeof alg === 'number' ? alg : undefined,
      authenticatorData: authData ? bytesToBase64Url(authData) : undefined,
    },
    ...(customName ? { name: customName } : {}),
  };
}

function serializeAssertion(cred: PublicKeyCredential): PasskeyLoginVerifyIn {
  const resp = cred.response as AuthenticatorAssertionResponse;
  if (typeof cred.toJSON === 'function') {
    const raw = cred.toJSON();
    if ('signature' in raw.response) {
      return {
        id: raw.id.replace(/=+$/, ''),
        rawId: raw.rawId.replace(/=+$/, ''),
        type: 'public-key',
        authenticatorAttachment: raw.authenticatorAttachment,
        clientExtensionResults: {},
        response: {
          clientDataJSON: raw.response.clientDataJSON,
          authenticatorData: raw.response.authenticatorData,
          signature: raw.response.signature,
          userHandle: raw.response.userHandle,
        },
      };
    }
  }
  return {
    id: cred.id.replace(/=+$/, ''),
    rawId: bytesToBase64Url(cred.rawId),
    type: 'public-key',
    authenticatorAttachment: cred.authenticatorAttachment ?? undefined,
    clientExtensionResults: {},
    response: {
      clientDataJSON: bytesToBase64Url(resp.clientDataJSON),
      authenticatorData: bytesToBase64Url(resp.authenticatorData),
      signature: bytesToBase64Url(resp.signature),
      userHandle: resp.userHandle ? bytesToBase64Url(resp.userHandle) : undefined,
    },
  };
}

export function isPasskeyDismissed(err: unknown): boolean {
  if (!(err instanceof Error)) return false;
  return err.name === 'AbortError' || err.name === 'NotAllowedError';
}

export function humanizePasskeyError(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) {
    if (err.name === 'InvalidStateError') return 'Этот ключ доступа уже подключён к вашему аккаунту';
    if (err.name === 'SecurityError') return 'Ключи доступа работают только по защищённому адресу HTTPS';
    if (err.name === 'NotSupportedError') return 'Это устройство не поддерживает ключи доступа Passkey';
  }
  return 'Не удалось проверить ключ доступа';
}

async function signalUnknownPasskey(rpId: string, credentialId: string): Promise<void> {
  const pk = pkStatics();
  if (!pk || typeof pk.signalUnknownCredential !== 'function') return;
  if (!rpId || !isValidBase64Url(credentialId)) return;
  try {
    await pk.signalUnknownCredential({ rpId, credentialId });
  } catch (warn) {
    console.warn('passkey signalUnknownCredential failed', warn);
  }
}

export async function syncAcceptedPasskeys(list: PasskeyListOut): Promise<void> {
  const pk = pkStatics();
  if (!pk || typeof pk.signalAllAcceptedCredentials !== 'function') return;
  if (!list.rp_id || !isValidBase64Url(list.user_id_b64)) return;
  const accepted = list.credentials.map((c) => c.id).filter(isValidBase64Url);
  try {
    await pk.signalAllAcceptedCredentials({
      rpId: list.rp_id,
      userId: list.user_id_b64,
      allAcceptedCredentialIds: accepted,
    });
  } catch (warn) {
    console.warn('passkey signalAllAcceptedCredentials failed', warn);
  }
}

export async function registerPasskey(customName?: string): Promise<PasskeyOut | null> {
  const opts = await api.passkeyRegisterOptions();
  let cred: Credential | null = null;
  try {
    cred = await navigator.credentials.create({ publicKey: buildCreationOptions(opts) });
  } catch (err) {
    if (isPasskeyDismissed(err)) return null;
    throw new Error(humanizePasskeyError(err));
  }
  if (!cred || !(cred instanceof PublicKeyCredential)) return null;
  return api.passkeyRegisterVerify(serializeRegistration(cred, customName));
}

async function verifyPasskeyCredential(cred: PublicKeyCredential, rpId: string): Promise<MeOut> {
  const payload = serializeAssertion(cred);
  try {
    return await api.passkeyLoginVerify(payload);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      await signalUnknownPasskey(rpId, payload.id);
    }
    throw err;
  }
}

export async function loginWithPasskey(): Promise<MeOut | null> {
  const opts = await api.passkeyLoginOptions();
  let cred: Credential | null = null;
  try {
    cred = await navigator.credentials.get({ publicKey: buildRequestOptions(opts) });
  } catch (err) {
    if (isPasskeyDismissed(err)) return null;
    throw new Error(humanizePasskeyError(err));
  }
  if (!cred || !(cred instanceof PublicKeyCredential)) return null;
  return verifyPasskeyCredential(cred, opts.rpId);
}

export async function startConditionalPasskeyLogin(signal: AbortSignal): Promise<MeOut | null> {
  if (!(await isConditionalPasskeySupported()) || signal.aborted) return null;
  let opts: PasskeyRequestOptionsOut;
  try {
    opts = await api.passkeyLoginOptions(signal);
  } catch {
    return null;
  }
  if (signal.aborted) return null;
  try {
    const cred = await navigator.credentials.get({
      publicKey: buildRequestOptions(opts),
      mediation: 'conditional',
      signal,
    });
    if (!cred || !(cred instanceof PublicKeyCredential) || signal.aborted) return null;
    return await verifyPasskeyCredential(cred, opts.rpId);
  } catch (err) {
    if (signal.aborted || isPasskeyDismissed(err)) return null;
    throw err;
  }
}
