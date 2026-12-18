// Pro license: an Ed25519-signed {who, exp}, checked offline with WebCrypto.
// No account, no server, no tracking. Keys come from the maintainer's private issuer.
// ponytail: a determined user can patch this check out; the paid part is the signed app
// and updates. Upgrade path: server-side checks only if piracy actually costs sales.
export const PUBLIC_KEY = 'y1PjSghMKC3V85DaSyxJzZh9HtnJIr9Ys90aUonLBbo';
const STORE = 'ultron.license';
const GRACE_MS = 3 * 864e5; // a few days to renew after the month ends

export type License = { who: string; exp: string };

const bytes = (s: string) =>
  Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));

export async function checkKey(key: string, now = Date.now(), pub = PUBLIC_KEY): Promise<License | null> {
  const [tag, body, sig] = key.trim().split('.');
  if (tag !== 'PRO1' || !body || !sig) return null;
  try {
    const k = await crypto.subtle.importKey('raw', bytes(pub), { name: 'Ed25519' }, false, ['verify']);
    const ok = await crypto.subtle.verify('Ed25519', k, bytes(sig), new TextEncoder().encode(body));
    if (!ok) return null;
    const lic = JSON.parse(new TextDecoder().decode(bytes(body))) as License;
    return now <= Date.parse(lic.exp) + GRACE_MS ? lic : null;
  } catch {
    return null; // malformed key, or a WebView too old for Ed25519
  }
}

/** Ed25519 in WebCrypto needs Chrome/WebView 137+ (May 2025). */
export const keysSupported = () =>
  crypto.subtle.importKey('raw', bytes(PUBLIC_KEY), { name: 'Ed25519' }, false, ['verify']).then(
    () => true,
    () => false,
  );

export const savedKey = () => localStorage.getItem(STORE) ?? '';
export const saveKey = (key: string) => localStorage.setItem(STORE, key.trim());
