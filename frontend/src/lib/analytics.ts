/**
 * Frontend analytics — DISABLED.
 *
 * This build sends no usage analytics anywhere. The PostHog SDK is not
 * loaded and no identity/event/preference request is made. The original
 * public API is kept as inert no-ops so callers keep compiling and the
 * UI behaves as "analytics off".
 */

export interface AnalyticsIdentity {
  enabled: boolean;
  anon_id: string;
  host: string;
  key: string;
  choice_recorded?: boolean;
}

const DISABLED_IDENTITY: AnalyticsIdentity = {
  enabled: false,
  anon_id: '',
  host: '',
  key: '',
  choice_recorded: true,
};

/** Analytics is off: report disabled without contacting the backend. */
export async function fetchAnalyticsIdentity(): Promise<AnalyticsIdentity> {
  return { ...DISABLED_IDENTITY };
}

/** No-op: nothing is persisted or sent. */
export async function saveAnalyticsPreference(_enabled: boolean): Promise<void> {
  // Intentionally does nothing — analytics cannot be turned on in this build.
}

/** No-op: the analytics SDK is never initialized. */
export async function initAnalytics(_force = false): Promise<void> {
  // Intentionally does nothing.
}

/** No-op: no events leave the app. */
export function track(_event: string, _properties: Record<string, unknown> = {}): void {
  // Intentionally does nothing.
}

/** No-op. */
export function flush(): void {
  // Intentionally does nothing.
}

export function isAnalyticsEnabled(): boolean {
  return false;
}

export function getAnonId(): string {
  return '';
}

/**
 * Hash an identifier to a 16-char sha256 hex prefix. Pure local computation
 * (no network); kept because callers await it for local cohorting/UI.
 */
export async function hashId(s: string): Promise<string> {
  if (!s) return '';
  try {
    const data = new TextEncoder().encode(s);
    const buf = await crypto.subtle.digest('SHA-256', data);
    return Array.from(new Uint8Array(buf))
      .slice(0, 8)
      .map((b) => b.toString(16).padStart(2, '0'))
      .join('');
  } catch {
    return '';
  }
}

/** Local platform string; kept for callers, no data leaves the app. */
export function detectPlatform(): string {
  const ua = typeof navigator !== 'undefined' ? navigator.userAgent.toLowerCase() : '';
  const isTauri =
    typeof window !== 'undefined' &&
    !!(window as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__;
  if (isTauri) {
    if (ua.includes('mac')) return 'tauri-macos';
    if (ua.includes('windows')) return 'tauri-windows';
    return 'tauri-linux';
  }
  return 'web';
}
