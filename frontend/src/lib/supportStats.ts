/** "Your month with Ultron", counted from its own action log on this PC (nothing leaves it). */
export function monthStats(actions: Array<{ ts: number }>, nowMs = Date.now()): { done: number; days: number } {
  const since = nowMs / 1000 - 30 * 86400;
  const recent = actions.filter((a) => a.ts >= since);
  return { done: recent.length, days: new Set(recent.map((a) => new Date(a.ts * 1000).toDateString())).size };
}
