import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  base64UrlToBytes,
  bytesToBase64Url,
  humanizePasskeyError,
  isPasskeyDismissed,
  isValidBase64Url,
  syncAcceptedPasskeys,
} from '../lib/passkeys';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('passkeys helpers', () => {
  it('roundtrips unpadded Base64URL binary buffers and rejects padded/standard Base64', () => {
    const sample = new Uint8Array([0, 1, 2, 250, 251, 252, 253, 254, 255]);
    const encoded = bytesToBase64Url(sample.buffer);
    expect(isValidBase64Url(encoded)).toBe(true);
    expect(encoded.includes('=')).toBe(false);
    expect(encoded.includes('+')).toBe(false);
    expect(encoded.includes('/')).toBe(false);

    const decoded = base64UrlToBytes(encoded);
    expect(Array.from(decoded)).toEqual(Array.from(sample));

    expect(isValidBase64Url('')).toBe(false);
    expect(isValidBase64Url('abc=')).toBe(false);
    expect(isValidBase64Url('ab+c/d')).toBe(false);
  });

  it('treats AbortError and NotAllowedError as quiet user dismissal and humanizes real failures', () => {
    const abort = new Error('cancelled');
    abort.name = 'AbortError';
    const denied = new Error('not allowed');
    denied.name = 'NotAllowedError';
    expect(isPasskeyDismissed(abort)).toBe(true);
    expect(isPasskeyDismissed(denied)).toBe(true);
    expect(isPasskeyDismissed(new Error('network'))).toBe(false);

    const dup = new Error('exists');
    dup.name = 'InvalidStateError';
    expect(humanizePasskeyError(dup)).toContain('уже подключён');

    const sec = new Error('insecure');
    sec.name = 'SecurityError';
    expect(humanizePasskeyError(sec)).toContain('HTTPS');
  });

  it('syncs only valid unpadded Base64URL credential IDs via WebAuthn Signal API', async () => {
    const signalAllAcceptedCredentials = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('window', {
      PublicKeyCredential: { signalAllAcceptedCredentials },
    });

    await syncAcceptedPasskeys({
      rp_id: 'music.pleasedonthackme.ru',
      user_id_b64: 'aG0tdXNlci0x',
      credentials: [
        {
          id: 'valid_cred-ID_01',
          name: 'Связка ключей iCloud',
          device_type: 'multiDevice',
          backed_up: true,
          created_at: '2026-12-26T12:00:00Z',
          last_used_at: null,
        },
        {
          id: 'padded_bad==',
          name: 'Broken',
          device_type: 'singleDevice',
          backed_up: false,
          created_at: '2026-12-26T12:00:00Z',
          last_used_at: null,
        },
      ],
    });

    expect(signalAllAcceptedCredentials).toHaveBeenCalledTimes(1);
    expect(signalAllAcceptedCredentials).toHaveBeenCalledWith({
      rpId: 'music.pleasedonthackme.ru',
      userId: 'aG0tdXNlci0x',
      allAcceptedCredentialIds: ['valid_cred-ID_01'],
    });
  });
});
