import { describe, expect, it } from 'vitest';
import { unlocked } from './early';

const early = { guide: '2027-02-01' };
const fan = { who: 'Asha', exp: '2099-12-31' };

describe('sponsorware', () => {
  it('opens early features to supporters only, until their free date', () => {
    const before = Date.parse('2027-01-10');
    expect(unlocked('guide', null, before, early)).toBe(false);
    expect(unlocked('guide', fan, before, early)).toBe(true);
    expect(unlocked('guide', null, Date.parse('2027-02-01'), early)).toBe(true);
  });

  it('leaves everything else free', () => {
    expect(unlocked('pilot', null, Date.now(), early)).toBe(true);
  });
});
