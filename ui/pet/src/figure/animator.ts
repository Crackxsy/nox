/**
 * The directive over time: eased faces, blinking, the mouth that follows the voice, a hop after a
 * treat. Pure apart from its own state; time comes in with every call, so it is testable.
 */

import type { PetInput } from '../petState';
import { clamp } from '../petState';
import { approach, mulberry32 } from '../relief/math';
import { SpeechEnvelope, VoiceTracker } from '../relief/speech';
import { MORPHS, type Pose, noMorphs } from './contract';
import type { Directive } from './mapping';

const FACE_TAU = 0.12;
const POSTURE_TAU = 0.25;
const BLINK_S = 0.16;
const FEED_MS = 2600;
const HOP_HZ = 2.2;
/** The figure is small on screen: an ordinary voice has to open the mouth well. */
const MOUTH_GAIN = 1.35;
/** While talking the whole figure moves with the voice: up with each syllable, a slow sway. */
const VOICE_LIFT = 0.014;
const SWAY_RAD = 0.035;
const SWAY_HZ = 0.55;
/** How long a play-once clip (the farewell) counts as movement. */
const FAREWELL_MS = 2500;
/** Waking up: the figure stretches once - up and a little back, then settles. */
export const STRETCH_MS = 1500;
const STRETCH_LIFT = 0.05;
const STRETCH_LEAN = -0.1;
/** Highest rates while nothing but idling happens: calm breathing needs no more. */
export const IDLE_FPS = 24;
export const ASLEEP_FPS = 12;
export const REDUCED_FPS = 10;

export interface SampleOptions {
  reduced: boolean;
  /** Jump to the target at once (the first frame, still frames). */
  snap?: boolean;
}

export class FigureAnimator {
  private readonly rng: () => number;
  private readonly envelope = new SpeechEnvelope();
  private readonly voice = new VoiceTracker();
  private readonly morphs = noMorphs();
  private tilt = 0;
  private lift = 0;
  private glow = 1;
  private nextBlink = 2;
  private feeds: number | null = null;
  private fedUntil = 0;
  private onceSince: number | null = null;
  private wasAsleep: boolean | null = null;
  private stretchSince: number | null = null;
  /** Something is visibly moving beyond calm idling. */
  busy = true;

  constructor(seed = 11) {
    this.rng = mulberry32(seed);
  }

  /** @param nowMs frame time; @param dt seconds since the last frame (0 for the first). */
  sample(nowMs: number, dt: number, input: PetInput, d: Directive, o: SampleOptions): Pose {
    const t = nowMs / 1000;
    if (this.feeds !== null && input.feeds !== this.feeds) this.fedUntil = nowMs + FEED_MS;
    this.feeds = input.feeds;
    const fed = nowMs < this.fedUntil && d.badge === null;

    const face = { ...d.face };
    if (fed) face.froh = 1;

    let blink = 0;
    if (d.blink) {
      if (t > this.nextBlink + BLINK_S) this.nextBlink = t + 2.4 + this.rng() * 3.6;
      const s = (t - this.nextBlink) / BLINK_S;
      if (s > 0 && s < 1) blink = Math.sin(Math.PI * s);
    }

    const measured = this.voice.sample(nowMs, input.voiceSeq, input.voiceLevel, d.talking);
    // outside speech the envelope still runs, so that the mouth closes instead of snapping shut
    const mouth = this.envelope.sample(t, dt, d.talking ? input.speakingLevel : 0, measured ?? undefined);

    let moving = false;
    const ease = o.snap ? 1 : approach(dt, FACE_TAU);
    for (const name of MORPHS) {
      if (name === 'reden') continue;
      moving ||= Math.abs(face[name] - this.morphs[name]) > 0.02;
      this.morphs[name] += (face[name] - this.morphs[name]) * ease;
    }
    const slow = o.snap ? 1 : approach(dt, POSTURE_TAU);
    moving ||= Math.abs(d.tilt - this.tilt) > 0.005 || Math.abs(d.lift - this.lift) > 0.002;
    this.tilt += (d.tilt - this.tilt) * slow;
    this.lift += (d.lift - this.lift) * slow;
    this.glow += (d.glow - this.glow) * slow;

    const bounce = o.reduced ? 0 : Math.max(d.bounce, fed ? 0.6 : 0);
    const hop = bounce * 0.05 * Math.abs(Math.sin(Math.PI * HOP_HZ * t));

    if (!d.once) this.onceSince = null;
    else this.onceSince ??= nowMs;
    const farewell = this.onceSince !== null && nowMs - this.onceSince < FAREWELL_MS;

    // Waking from sleep is one short stretch, drawn alongside whatever wakes the figure: it
    // adds to the pose and waits for nothing, so an answer is never held back by it. Not on the
    // first frame (a figure that starts awake did not wake up) and not under reduced motion.
    if (this.wasAsleep === true && !d.asleep && !o.reduced && !o.snap) this.stretchSince = nowMs;
    this.wasAsleep = d.asleep;
    let stretch = 0;
    if (this.stretchSince !== null) {
      const s = (nowMs - this.stretchSince) / STRETCH_MS;
      if (s >= 1 || o.reduced || d.asleep) this.stretchSince = null;
      else stretch = Math.sin(Math.PI * s) ** 2;
    }

    this.busy = moving || fed || bounce > 0 || mouth > 0.01 || d.talking || farewell || stretch > 0;

    // The mouth follows the voice unless the state says Nox is not speaking: a posture (unsure,
    // asking back) and the offline mode are only words next to a figure that does speak.
    const voiced =
      d.badge === null || d.badge === 'offline_mode' || d.badge === 'unsure' || d.badge === 'asking'
        ? clamp(mouth * MOUTH_GAIN)
        : 0;
    const morphs = { ...this.morphs, reden: voiced };
    morphs.zu = Math.max(morphs.zu, blink);
    const sway = d.talking && !o.reduced ? SWAY_RAD * voiced * Math.sin(2 * Math.PI * SWAY_HZ * t) : 0;
    return {
      clip: d.clip,
      once: d.once,
      // reduced motion: the clips hold one pose; face and mouth still tell the state
      speed: o.reduced ? 0 : d.speed,
      morphs,
      tilt: this.tilt + sway + STRETCH_LEAN * stretch,
      lift: this.lift + hop + (o.reduced ? 0 : VOICE_LIFT * voiced) + STRETCH_LIFT * stretch,
      // the figure's light breathes with the voice
      glow: this.glow * (1 + 0.35 * morphs.reden),
    };
  }
}

/** Frames per second worth drawing now; never above what the pet is allowed (`fps`). */
export function fpsCap(fps: number, d: Directive, busy: boolean, reduced: boolean): number {
  if (busy) return fps;
  if (reduced) return Math.min(fps, REDUCED_FPS);
  // asleep, or a state that holds still (offline, privacy, muted, stopped)
  // asleep rests whatever else is written next to it (offline mode, say); a posture (unsure,
  // asking) is an awake figure with a word next to it, not a still one
  const awake = d.badge === null || d.badge === 'unsure' || d.badge === 'asking';
  const resting =
    d.asleep || (awake ? !d.blink : d.badge !== 'error' && d.badge !== 'offline_mode');
  if (resting) return Math.min(fps, ASLEEP_FPS);
  return Math.min(fps, d.clip === 'ruhe' ? IDLE_FPS : 30);
}
