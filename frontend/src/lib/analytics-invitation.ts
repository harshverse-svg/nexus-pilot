/**
 * The analytics / leaderboard opt-in prompt has been removed.
 * `offerAnalyticsChoice` is kept as an inert no-op so callers keep compiling;
 * it never opens any dialog.
 */

interface AnalyticsInvitation {
  ready: boolean;
  sharingModalSeen: boolean;
  open: () => void;
  markSharingModalSeen: () => void;
}

/** No-op: the opt-in dialog is never offered. */
export function offerAnalyticsChoice(_opts: AnalyticsInvitation): (() => void) | undefined {
  return undefined;
}
