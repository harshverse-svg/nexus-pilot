import { describe, it, expect } from 'vitest';
import * as analytics from './analytics';

// Analytics is permanently disabled in this build (no PostHog, no network).
// These tests lock in that contract so telemetry can't silently come back.
describe('analytics (disabled build)', () => {
  it('reports analytics disabled without contacting the backend', async () => {
    const id = await analytics.fetchAnalyticsIdentity();
    expect(id.enabled).toBe(false);
    expect(id.key).toBe('');
    expect(id.anon_id).toBe('');
  });

  it('isAnalyticsEnabled() is always false', () => {
    expect(analytics.isAnalyticsEnabled()).toBe(false);
  });

  it('saveAnalyticsPreference never enables capture and never throws', async () => {
    await expect(analytics.saveAnalyticsPreference(true)).resolves.toBeUndefined();
    expect(analytics.isAnalyticsEnabled()).toBe(false);
  });

  it('track() and initAnalytics() are inert no-ops', async () => {
    expect(() => analytics.track('app_opened', { foo: 'bar' })).not.toThrow();
    await expect(analytics.initAnalytics(true)).resolves.toBeUndefined();
    expect(analytics.isAnalyticsEnabled()).toBe(false);
  });

  it('hashId() still computes a local value without network', async () => {
    const h = await analytics.hashId('some-model');
    expect(typeof h).toBe('string');
  });
});
