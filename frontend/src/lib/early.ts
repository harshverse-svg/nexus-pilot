// Sponsorware: a new feature reaches supporters first, then turns free for everyone on its
// date, by itself (no release needed). Supporters hold a key from a chai, crypto or
// GitHub Sponsors (see README, "Support Ultron"). The core stays free forever.
import { useEffect, useState } from 'react';
import { checkKey, savedKey, type License } from './license';

/** feature -> the day it becomes free for everyone (about six weeks after it ships). */
export const EARLY: Record<string, string> = {};

export const unlocked = (feature: string, supporter: License | null, now = Date.now(), early = EARLY) =>
  !(feature in early) || !!supporter || now >= Date.parse(early[feature]);

/** The saved supporter key, checked offline; null without a valid one. */
export function useSupporter() {
  const [lic, setLic] = useState<License | null>(null);
  useEffect(() => {
    void checkKey(savedKey()).then(setLic);
  }, []);
  return [lic, setLic] as const;
}
