/**
 * State machine output -> what the figure does. Pure: no clock, no three.js.
 *
 * Functional state is the primary, always-readable layer (clip, face and a labelled badge for the
 * states a person must not miss); the 21 expressions shade the face, the posture and the pace.
 */

import { type Expression, type PetInput, clamp, isExpression } from '../petState';
import { type ClipName, IDLE_CLIP, type MorphName, type Morphs, noMorphs } from './contract';

export interface Look {
  face?: Partial<Record<Exclude<MorphName, 'reden'>, number>>;
  clip?: ClipName;
  tilt?: number;
  lift?: number;
  /** 0..1 hop. */
  bounce?: number;
  /** Clip playback rate. */
  speed?: number;
}

export const EXPRESSION_LOOKS: Readonly<Record<Expression, Look>> = {
  normal: {},
  happy: { face: { froh: 0.85 }, bounce: 0.2 },
  excited: { face: { froh: 0.8, ueberrascht: 0.45 }, bounce: 0.8, speed: 1.35 },
  confused: { face: { nachdenklich: 0.5, ueberrascht: 0.3 }, tilt: 0.2 },
  curious: { face: { ueberrascht: 0.45 }, tilt: 0.13, lift: 0.025 },
  bored: { face: { schlaefrig: 0.5 }, tilt: -0.05, speed: 0.7 },
  proud: { face: { froh: 0.55, zu: 0.15 }, lift: 0.04 },
  shy: { face: { froh: 0.3, zu: 0.3 }, tilt: -0.16, lift: -0.015 },
  scared: { face: { ueberrascht: 1, nachdenklich: 0.2 }, lift: -0.025, speed: 1.4 },
  angry: { face: { nachdenklich: 0.9, zu: 0.25 }, tilt: 0.04, speed: 1.25 },
  sad: { face: { nachdenklich: 0.6, schlaefrig: 0.4 }, tilt: -0.09, lift: -0.04, speed: 0.7 },
  coding: { face: { nachdenklich: 0.25, zu: 0.1 }, clip: 'arbeiten' },
  working: { face: { nachdenklich: 0.15 }, clip: 'arbeiten' },
  thinking: { face: { nachdenklich: 0.75 }, clip: 'nachdenken' },
  coaching: { face: { froh: 0.35, ueberrascht: 0.15 }, clip: 'zuhoeren', lift: 0.02 },
  streaming: { face: { froh: 0.65 }, bounce: 0.35, speed: 1.1 },
  celebrating: { face: { froh: 1 }, bounce: 1, speed: 1.4 },
  sleeping: { face: { schlaefrig: 1, zu: 1 }, tilt: 0.14, lift: -0.04, speed: 0.45 },
  tilted: { face: { nachdenklich: 0.5, schlaefrig: 0.2 }, tilt: 0.34, speed: 1.1 },
  hype: { face: { froh: 0.9, ueberrascht: 0.55 }, bounce: 1, speed: 1.55 },
  smug: { face: { froh: 0.45, zu: 0.45 }, tilt: -0.11 },
};

/** Posture on top of an ordinary state. Unsure: head to the side, a little smaller and slower, as if
 * about to say "hm?". Asking back: upright and attentive, tilted a little, eyes wide. Both come
 * with a word (the badge) - the posture only backs it up. */
export const POSTURE_LOOKS = {
  unsure: { face: { nachdenklich: 0.55, ueberrascht: 0.15 }, tilt: 0.26, lift: -0.015, speed: 0.7 },
  asking: { face: { ueberrascht: 0.4 }, tilt: 0.14, lift: 0.03, speed: 1 },
} as const;

/** The states that are spelled out next to the figure, never carried by the face alone. */
export type Badge =
  | 'offline'
  | 'offline_mode'
  | 'unavailable'
  | 'error'
  | 'muted'
  | 'privacy'
  | 'unsure'
  | 'asking'
  | 'mic_off'
  | 'quiet_hours';

export interface Directive {
  clip: ClipName;
  once: boolean;
  speed: number;
  face: Morphs;
  tilt: number;
  lift: number;
  bounce: number;
  /** The mouth follows the voice. */
  talking: boolean;
  blink: boolean;
  badge: Badge | null;
  /** More words next to the badge, when several things must all stay readable (a posture, the
   * offline mode, a microphone that is off); empty otherwise. */
  extra: Badge[];
  /** Asleep: eyes shut, slow breath. Waking from it is the stretch (`animator.ts`). */
  asleep: boolean;
  /** 0..1 how much colour is taken out of the picture. */
  dim: number;
  glow: number;
}

const SLEEPING = EXPRESSION_LOOKS.sleeping;

/** The user's quiet hours, awake: the same figure, less movement and a little less light. */
function calm(d: Directive): void {
  d.bounce = 0;
  d.speed *= 0.85;
  d.glow *= 0.85;
}

function faceFrom(look: Look['face'], k: number): Morphs {
  const face = noMorphs();
  for (const [name, weight] of Object.entries(look ?? {})) {
    face[name as MorphName] = clamp(weight * k);
  }
  return face;
}

function atLeast(face: Morphs, name: MorphName, weight: number): void {
  face[name] = Math.max(face[name], weight);
}

export function directiveFor(input: PetInput): Directive {
  const expression: Expression = isExpression(input.expression) ? input.expression : 'normal';
  const look = EXPRESSION_LOOKS[expression];
  const intensity = clamp(input.intensity);
  // asleep is asleep, however strong the core says it is
  const k = expression === 'sleeping' ? 1 : 0.4 + 0.6 * intensity;

  const d: Directive = {
    clip: look.clip ?? IDLE_CLIP,
    once: false,
    speed: look.speed ?? 1,
    face: faceFrom(look.face, k),
    tilt: (look.tilt ?? 0) * k,
    lift: (look.lift ?? 0) * k,
    bounce: (look.bounce ?? 0) * k,
    talking: false,
    blink: expression !== 'sleeping',
    badge: null,
    extra: [],
    asleep: expression === 'sleeping' && input.functional === 'idle',
    dim: 0,
    glow: expression === 'sleeping' ? 0.35 : 1,
  };

  /** States that replace the expression altogether: it must not soften what they say. */
  const plain = (clip: ClipName, face: Look['face']): void => {
    d.clip = clip;
    d.face = faceFrom(face, 1);
    d.speed = 1;
    d.tilt = 0;
    d.lift = 0;
    d.bounce = 0;
  };

  /** Asleep, however lively the expression: the one resting pose, the same for every reason. */
  const sleep = (): void => {
    plain(IDLE_CLIP, SLEEPING.face);
    d.speed = SLEEPING.speed ?? 1;
    d.tilt = SLEEPING.tilt ?? 0;
    d.lift = SLEEPING.lift ?? 0;
    d.blink = false;
    d.asleep = true;
    d.glow = 0.35;
  };

  if (!input.connected) {
    plain(IDLE_CLIP, { schlaefrig: 0.6, zu: 0.85 });
    d.speed = 0.35;
    d.blink = false;
    d.badge = 'offline';
    d.dim = 1;
    d.glow = 0.05;
    return d;
  }

  if (input.quiet && input.functional !== 'idle') calm(d);

  switch (input.functional) {
    case 'idle':
      if (input.sleep === 'offline') d.badge = 'offline_mode';
      if (input.rest) {
        // Nothing to hear with, or the user's quiet hours: asleep, and the reason in words. The
        // offline mode keeps its word: both are written, neither hides the other. A posture (an
        // open question) keeps the figure awake, but the reason stays written next to it.
        if (!input.posture) sleep();
        const reason: Badge = input.rest === 'microphone_off' ? 'mic_off' : 'quiet_hours';
        if (d.badge === null) d.badge = reason;
        else d.extra.push(reason);
      } else if (input.quiet) {
        calm(d);
      }
      break;
    case 'listening':
      d.clip = 'zuhoeren';
      atLeast(d.face, 'ueberrascht', 0.18);
      d.lift = Math.max(d.lift, 0.02);
      d.glow = 1.25;
      break;
    case 'thinking':
      d.clip = 'nachdenken';
      atLeast(d.face, 'nachdenklich', 0.6);
      break;
    case 'speaking':
      d.talking = true;
      d.glow = 1.1;
      break;
    case 'working':
      d.clip = 'arbeiten';
      break;
    case 'error':
      plain('fehler', { nachdenklich: 0.6, ueberrascht: 0.45 });
      d.badge = 'error';
      d.glow = 0.55;
      break;
    case 'muted':
      // a muted Nox sleeps: it neither speaks nor wants to be spoken to; the badge says it
      sleep();
      d.badge = 'muted';
      d.dim = 0.3;
      break;
    case 'privacy':
      plain(IDLE_CLIP, { zu: 1 });
      d.speed = 0.5;
      d.blink = false;
      d.badge = 'privacy';
      d.dim = 0.35;
      d.glow = 0.15;
      break;
    case 'unavailable':
      plain('verabschieden', { froh: 0.3 });
      d.once = true;
      d.badge = 'unavailable';
      d.dim = 0.6;
      d.glow = 0.2;
      break;
  }
  // A posture never overrides a state that has a pose and a word of its own (error, muted,
  // privacy, unavailable), and it never changes what the mouth does: Nox goes on speaking.
  if (input.posture && !['error', 'muted', 'privacy', 'unavailable'].includes(input.functional)) {
    const look = POSTURE_LOOKS[input.posture];
    for (const [name, weight] of Object.entries(look.face)) {
      atLeast(d.face, name as MorphName, weight);
    }
    d.tilt = Math.max(d.tilt, look.tilt);
    d.lift = look.lift;
    d.speed = Math.min(d.speed, look.speed);
    d.bounce = 0;
    // An open question (or doubt) outranks sleep: awake, eyes open, and the word says why.
    d.asleep = false;
    d.blink = true;
    d.face.zu = 0;
    d.face.schlaefrig = 0;
    d.glow = Math.max(d.glow, 0.9);
    // The posture's word comes first and is never hidden; the words that were already there (the
    // offline mode, a microphone that is off) stay next to it.
    if (d.badge !== null && d.badge !== input.posture) d.extra.unshift(d.badge);
    d.badge = input.posture;
  }
  return d;
}
