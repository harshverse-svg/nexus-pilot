import { describe, expect, it } from 'vitest';
import { checkKey } from './license';

const b64 = (b: ArrayBuffer | Uint8Array) =>
  btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

async function issuer() {
  const pair = (await crypto.subtle.generateKey('Ed25519', true, ['sign', 'verify'])) as CryptoKeyPair;
  const pub = b64(await crypto.subtle.exportKey('raw', pair.publicKey));
  const issue = async (exp: string) => {
    const body = b64(new TextEncoder().encode(JSON.stringify({ who: 'tester', exp })));
    const sig = await crypto.subtle.sign('Ed25519', pair.privateKey, new TextEncoder().encode(body));
    return `PRO1.${body}.${b64(sig)}`;
  };
  return { pub, issue };
}

describe('Pro license', () => {
  const now = Date.parse('2026-12-15');

  it('accepts a signed key until a few days past its date', async () => {
    const { pub, issue } = await issuer();
    const key = await issue('2027-01-15');
    expect(await checkKey(key, now, pub)).toEqual({ who: 'tester', exp: '2027-01-15' });
    expect(await checkKey(key, Date.parse('2027-01-17'), pub)).not.toBeNull(); // grace
    expect(await checkKey(key, Date.parse('2027-01-20'), pub)).toBeNull(); // lapsed
  });

  it('reads a real issued key with the shipped public key', async () => {
    const key = 'PRO1.eyJ3aG8iOiJmaXh0dXJlIiwiZXhwIjoiMjAyNy0wMS0xNSJ9.3Nm-Kxc07jDGp71GecUnoT_zN-Jk6TdtqP8t8-tIe0sXYP9UR-DLTgntJ5m9c7NcH9FyRQm4h7aKOXI3fPbZAA';
    expect(await checkKey(key, now)).toEqual({ who: 'fixture', exp: '2027-01-15' });
  });

  it('rejects edited, foreign and junk keys', async () => {
    const { pub, issue } = await issuer();
    const other = await issuer();
    const key = await issue('2027-01-15');
    const [tag, , sig] = key.split('.');
    const longer = b64(new TextEncoder().encode(JSON.stringify({ who: 'tester', exp: '2099-01-01' })));
    expect(await checkKey(`${tag}.${longer}.${sig}`, now, pub)).toBeNull();
    expect(await checkKey(await other.issue('2027-01-15'), now, pub)).toBeNull();
    expect(await checkKey('hello', now, pub)).toBeNull();
  });
});
