/**
 * Ultron's v3 neural orb: which state it shows and the per-state look.
 *
 * The orb blends between ten states. Each state is a row of 16 numbers (the
 * same table the reference renders were made from); the renderer eases the
 * live row toward the target so changes never snap.
 */

export type OrbState =
  | 'idle' | 'wake' | 'listen' | 'easy' | 'normal' | 'hard' | 'tool' | 'speak' | 'success' | 'error';
export type Effort = 'easy' | 'normal' | 'hard';
export type HudPhase = 'idle' | 'listening' | 'thinking' | 'speaking';

export const PARAM_NAMES = [
  'morph', 'ring', 'spin', 'flow', 'fire', 'pulse', 'heat', 'ember',
  'ripple', 'glitch', 'bright', 'core', 'effort', 'energy', 'flush', 'scatter',
] as const;
export type ParamName = (typeof PARAM_NAMES)[number];
export const PARAM_INDEX = Object.fromEntries(PARAM_NAMES.map((n, i) => [n, i])) as Record<ParamName, number>;

// morph: how far the dust cloud unfolds into sheets; ring: tool gyroscope; spin/flow/pulse: speeds;
// fire: share of synapses firing; heat/ember: molten core; ripple: voice ripples; glitch: error bands;
// bright/core: light; effort: meter steps; energy: amber swirl; flush: amber surface; scatter: wisps.
//                  morph ring spin  flow  fire  pulse heat  ember ripple glitch bright core effort energy flush scatter
export const ORB_PARAMS: Record<OrbState, readonly number[]> = {
  idle:    [0.00, 0.0, 0.35, 0.10, 0.10, 0.5, 0.00, 0.00, 0.0, 0, 0.85, 0.15, 0, 0.05, 0.00, 0.00],
  wake:    [0.04, 0.0, 0.70, 0.20, 0.35, 1.0, 0.15, 0.00, 0.3, 0, 1.15, 0.45, 0, 0.60, 1.00, 0.00],
  listen:  [0.08, 0.0, 0.45, 0.20, 0.20, 0.8, 0.05, 0.00, 1.0, 0, 1.00, 0.30, 0, 0.20, 0.00, 0.12],
  easy:    [0.40, 0.0, 0.60, 0.35, 0.25, 1.0, 0.12, 0.00, 0.0, 0, 1.00, 0.35, 1, 0.30, 0.00, 0.00],
  normal:  [0.70, 0.0, 1.00, 0.60, 0.50, 1.6, 0.35, 0.15, 0.0, 0, 1.10, 0.50, 2, 0.55, 0.00, 0.00],
  hard:    [1.00, 0.0, 2.00, 1.10, 0.97, 2.8, 0.95, 1.00, 0.0, 0, 1.30, 1.00, 3, 0.80, 0.00, 0.00],
  tool:    [0.35, 0.9, 1.20, 0.80, 0.45, 2.0, 0.35, 0.00, 0.0, 0, 1.10, 0.55, 0, 0.45, 0.00, 0.00],
  speak:   [0.62, 0.0, 0.80, 0.50, 0.60, 1.6, 0.30, 0.10, 0.0, 0, 1.15, 0.60, 0, 0.60, 0.00, 0.00],
  success: [0.04, 0.0, 0.60, 0.30, 0.30, 1.0, 0.20, 0.00, 0.0, 0, 1.30, 0.70, 0, 0.80, 0.60, 0.00],
  error:   [0.20, 0.0, 0.20, 0.10, 0.05, 0.3, 0.00, 0.00, 0.0, 1, 0.70, 0.10, 0, 0.00, 0.00, 1.00],
};

/** How long the one-off beats hold the orb (ms). */
export const WAKE_MS = 700;
export const DONE_MS = 1800;
export const ERROR_MS = 2600;

export type OrbInputs = {
  phase: HudPhase;
  effort: Effort;
  /** Tools running right now (start minus end events). */
  tools: number;
  /** performance.now() of the last wake word / finished reply / failure; -Infinity if none. */
  wakeAt: number;
  doneAt: number;
  errorAt: number;
  now: number;
};

/** The state to show. A failure wins, then the wake beat, then the work in hand. */
export function resolveOrbState(i: OrbInputs): OrbState {
  if (i.now - i.errorAt < ERROR_MS) return 'error';
  if (i.now - i.wakeAt < WAKE_MS) return 'wake';
  if (i.phase === 'thinking') return i.tools > 0 ? 'tool' : i.effort;
  if (i.phase === 'speaking') return 'speak';
  if (i.now - i.doneAt < DONE_MS) return 'success';
  return i.phase === 'listening' ? 'listen' : 'idle';
}

/** The live parameter row, eased toward a state's row with time constant `tau` seconds. */
export class OrbParams {
  readonly v = Float32Array.from(ORB_PARAMS.idle);
  constructor(private tau = 0.32) {}
  step(state: OrbState, dt: number): Float32Array {
    const target = ORB_PARAMS[state];
    const k = 1 - Math.exp(-Math.max(0, Math.min(dt, 0.25)) / this.tau);
    for (let j = 0; j < this.v.length; j++) this.v[j] += (target[j] - this.v[j]) * k;
    return this.v;
  }
  get(name: ParamName): number {
    return this.v[PARAM_INDEX[name]];
  }
}

// ---------------------------------------------------------------- status frames
// The brain's reply stream can carry status frames between answer text:
// ASCII record separator (\x1e), one JSON object, newline.

export type OrbEvent =
  | { type: 'effort'; level: Effort; round?: number }
  | { type: 'tool'; name: string; phase: 'start' | 'end' }
  | { type: 'error' };

export const FRAME_MARK = '\x1e';

/**
 * Split a chunk of the reply stream into answer text and status frames.
 * `rest` holds a frame that hasn't fully arrived; pass it back in with the next chunk.
 */
export function splitStatusFrames(chunk: string): { text: string; events: OrbEvent[]; rest: string } {
  let text = '';
  const events: OrbEvent[] = [];
  let i = 0;
  for (;;) {
    const at = chunk.indexOf(FRAME_MARK, i);
    if (at < 0) {
      text += chunk.slice(i);
      return { text, events, rest: '' };
    }
    text += chunk.slice(i, at);
    const end = chunk.indexOf('\n', at);
    if (end < 0) return { text, events, rest: chunk.slice(at) };
    try {
      const ev = JSON.parse(chunk.slice(at + 1, end));
      if (ev && typeof ev.type === 'string') events.push(ev as OrbEvent);
    } catch {
      /* a malformed frame is dropped, never shown or spoken */
    }
    i = end + 1;
  }
}

// ---------------------------------------------------------------- preview tour
// Open the HUD as /ultron?orbdemo to watch every state in turn (the reference
// loop's order and timing), with a made-up voice for listening and speaking.

export const DEMO_TOUR: ReadonlyArray<readonly [OrbState, number]> = [
  ['idle', 2.6], ['wake', 1.6], ['listen', 2.6], ['easy', 2.4], ['normal', 2.4],
  ['hard', 3.2], ['tool', 2.6], ['speak', 3.0], ['success', 1.8], ['error', 2.0],
];
const TOUR_S = DEMO_TOUR.reduce((a, [, d]) => a + d, 0);

function fakeVoice(local: number, dur: number, rate: number): number {
  const env = Math.max(0, Math.min(1, local / 0.25, (dur - local) / 0.35));
  const syl = Math.abs(Math.sin(2 * Math.PI * rate * local)) * (0.6 + 0.4 * Math.sin(2 * Math.PI * 1.3 * local + 1));
  return env * (0.35 + 0.65 * syl);
}

/** Where the tour is at `t` seconds: the state, how long it has run, and voice levels. */
export function demoFrame(t: number) {
  let local = ((t % TOUR_S) + TOUR_S) % TOUR_S;
  let i = 0;
  while (local >= DEMO_TOUR[i][1]) local -= DEMO_TOUR[i++][1];
  const [state, dur] = DEMO_TOUR[i];
  return {
    state,
    local,
    amp: state === 'speak' ? fakeVoice(local, dur, 3.3) : 0,
    listen: state === 'listen' ? fakeVoice(local, dur, 2.6) : 0,
    sinceWake: state === 'wake' ? local : Infinity,
    sinceDone: state === 'success' ? local : Infinity,
  };
}
