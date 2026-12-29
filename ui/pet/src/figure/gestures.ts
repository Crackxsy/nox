/**
 * Short movements laid over the clips: a wave hello, the small things an idle figure does, and the
 * dance. Pure functions of the time since the gesture began.
 *
 * The dance is only ever started by the person (`FigureAnimator.dance`): it is not in
 * `IDLE_GESTURES`, and no state or event leads to it.
 */

import { BONES, type FaceMorph, type Turns } from './contract';

/** What a gesture adds to the pose at one instant. */
export interface Motion {
  turns: Turns;
  lift?: number;
  tilt?: number;
  face?: Partial<Record<FaceMorph, number>>;
  /** Mouth opening (a yawn); speech has the mouth first. */
  mouth?: number;
}

export const DANCE_MS = 6000;
/** Beats per second of the dance. */
const BEAT_HZ = 2;

/** What an idle figure does now and then. */
export const IDLE_GESTURES = ['look', 'stretch', 'yawn', 'ponder'] as const;
export type GestureName = (typeof IDLE_GESTURES)[number] | 'greet' | 'dance';

export const GESTURE_MS: Readonly<Record<GestureName, number>> = {
  greet: 1900,
  look: 3200,
  stretch: 2400,
  yawn: 2600,
  ponder: 2200,
  dance: DANCE_MS,
};

const smooth = (x: number): number => {
  const c = Math.min(1, Math.max(0, x));
  return c * c * (3 - 2 * c);
};

/** `now` with what is left (`k`, 1 -> 0) of a gesture that was cut off laid over it. */
export function fading(now: Motion | null, old: Motion, k: number): Motion {
  const w = smooth(k);
  const turns: Turns = {};
  for (const bone of BONES) {
    const [a, b, c] = now?.turns[bone] ?? [0, 0, 0];
    const [x, y, z] = old.turns[bone] ?? [0, 0, 0];
    turns[bone] = [a + x * w, b + y * w, c + z * w];
  }
  const face = { ...now?.face };
  for (const [name, weight] of Object.entries(old.face ?? {})) {
    face[name as FaceMorph] = Math.max(face[name as FaceMorph] ?? 0, weight * w);
  }
  return {
    turns,
    face,
    lift: (now?.lift ?? 0) + (old.lift ?? 0) * w,
    tilt: (now?.tilt ?? 0) + (old.tilt ?? 0) * w,
    mouth: Math.max(now?.mouth ?? 0, (old.mouth ?? 0) * w),
  };
}

/** 0 -> 1 -> 0 over the gesture: up during the first `rise`, down during the last `fall`. */
function envelope(s: number, rise: number, fall = rise): number {
  return smooth(s / rise) * smooth((1 - s) / fall);
}

/** The motion of `name`, `elapsedMs` after it began. `arm_R` (on the right of the picture) lifts
 * with a positive roll, `arm_L` with a negative one; a yaw of the same sign keeps the hand beside
 * the head instead of in front of the face. */
export function motionOf(name: GestureName, elapsedMs: number): Motion {
  const s = Math.min(1, Math.max(0, elapsedMs / GESTURE_MS[name]));
  const t = elapsedMs / 1000;
  const wave = (hz: number): number => Math.sin(2 * Math.PI * hz * t);
  switch (name) {
    case 'greet': {
      const e = envelope(s, 0.22);
      return {
        turns: { arm_R: [0, 0.8 * e, e * (1.9 + 0.4 * wave(2.2))], kopf: [0, 0, -0.14 * e] },
        face: { froh: 0.8 * e },
      };
    }
    case 'look': {
      const e = envelope(s, 0.2);
      return { turns: { kopf: [0, 0.55 * e * Math.sin(2 * Math.PI * s), 0.06 * e] } };
    }
    case 'stretch': {
      const e = envelope(s, 0.35);
      return {
        turns: { arm_L: [0, -0.8 * e, -2.2 * e], arm_R: [0, 0.8 * e, 2.2 * e], kopf: [-0.22 * e, 0, 0] },
        lift: 0.045 * e,
        face: { zu: 0.8 * e, froh: 0.4 * e },
      };
    }
    case 'yawn': {
      const e = envelope(s, 0.35);
      return {
        turns: { arm_R: [-1.1 * e, 0, 0.35 * e], kopf: [-0.24 * e, 0, 0.1 * e] },
        lift: 0.02 * e,
        face: { zu: 0.9 * e, schlaefrig: 0.7 * e },
        mouth: 0.95 * e,
      };
    }
    case 'ponder': {
      const e = envelope(s, 0.25);
      return {
        turns: { kopf: [0.05 * e, -0.2 * e, 0.3 * e], arm_L: [0, 0, -0.35 * e] },
        face: { ueberrascht: 0.45 * e },
      };
    }
    case 'dance': {
      const e = envelope(s, 0.06, 0.08);
      const side = wave(BEAT_HZ / 2);
      return {
        turns: {
          arm_L: [0, -0.8 * e, -e * (1.5 - 0.6 * side)],
          arm_R: [0, 0.8 * e, e * (1.5 + 0.6 * side)],
          kopf: [0.08 * e * wave(BEAT_HZ), 0.2 * e * side, -0.2 * e * side],
        },
        lift: 0.055 * e * Math.abs(Math.sin(Math.PI * BEAT_HZ * t)),
        tilt: 0.17 * e * side,
        face: { froh: 0.95 * e },
      };
    }
  }
}
