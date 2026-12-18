import { describe, it, expect, vi } from 'vitest';
import { offerAnalyticsChoice } from './analytics-invitation';

// The analytics / leaderboard opt-in prompt has been removed. It must never
// be offered, regardless of setup or prior-choice state.
describe('analytics invitation (removed)', () => {
  const cases = [
    { ready: true, sharingModalSeen: false },
    { ready: true, sharingModalSeen: true },
    { ready: false, sharingModalSeen: false },
  ];

  for (const base of cases) {
    it(`never opens the dialog (ready=${base.ready}, seen=${base.sharingModalSeen})`, () => {
      const open = vi.fn();
      const markSharingModalSeen = vi.fn();
      const cleanup = offerAnalyticsChoice({ ...base, open, markSharingModalSeen });
      expect(open).not.toHaveBeenCalled();
      expect(cleanup).toBeUndefined();
    });
  }
});
