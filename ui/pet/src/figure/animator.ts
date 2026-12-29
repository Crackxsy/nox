/**
 * The directive over time: eased faces, blinking, the mouth that follows the voice, a hop after a
 * treat. Pure apart from its own state; time comes in with every call, so it is testable.
 */

import type { PetInput } from '../petState';
import { clamp } from '../petState';
import { approach, mulberry32 } from '../relief/math';
import { SpeechEnvelope, VoiceTracker } from '../relief/speech';
import { BONES, MORPHS, type Pose, type Turns, noMorphs } from './contract';
import { GESTURE_MS, type GestureName, IDLE_GESTURES, type Motion, fading, motionOf } from './gestures';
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
/** A happy state is one burst of hops, not a figure that bounces for as long as it lasts. */
export const HOP_MS = 1400;
const POKE_MS = 650;
/** A gesture that is cut off goes back to rest in this time instead of jumping there. */
const RELEASE_MS = 300;
/** States in which nothing anybody does moves the figure. */
const STILL_BADGES: ReadonlySet<Directive['badge']> = new Set([
  'offline', 'unavailable', 'error', 'muted', 'privacy',
]);
/** Seconds of idling before the next gesture: the first comes soon, then they are rare. */
const FIRST_IDLE_S = [8, 6] as const;
const NEXT_IDLE_S = [20, 25] as const;
const LOOK_TAU = 0.14;
const LOOK_YAW = 0.45;
const LOOK_PITCH = 0.22;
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
  private readonly idleRng: () => number;
  private act: { name: GestureName; since: number } | null = null;
  /** What the gesture added in the last frame, and which gesture that was. */
  private shown: { motion: Motion; act: object } | null = null;
  private released: { motion: Motion; since: number } | null = null;
  private nextGesture: number | null = null;
  private lastIdle: GestureName | null = null;
  /** The idle gestures still to come in this round: each one once before any comes again. */
  private bag: GestureName[] = [];
  private greeted = false;
  private pokedAt: number | null = null;
  private joyOf: string | null = null;
  private joySince = 0;
  private lookTarget = { x: 0, y: 0 };
  private readonly gaze = { x: 0, y: 0 };
  /** Something is visibly moving beyond calm idling. */
  busy = true;

  constructor(seed = 11) {
    this.rng = mulberry32(seed);
    this.idleRng = mulberry32(seed + 1);
  }

  /** The gesture being drawn, or null. */
  get gesture(): GestureName | null {
    return this.act?.name ?? null;
  }

  /** A click: a short duck and a smile, from the next frame on. */
  poke(nowMs: number): void {
    this.pokedAt = nowMs;
  }

  /** The person asks for a dance (or for it to stop). Nothing else starts one. */
  dance(nowMs: number): void {
    if (this.act?.name === 'dance') {
      this.act = null;
      return;
    }
    this.act = { name: 'dance', since: nowMs };
  }

  /** Where the pointer is, -1..1 from the middle of the figure; null when it left. */
  look(at: { x: number; y: number } | null): void {
    this.lookTarget = at ? { x: clamp(at.x, -1, 1), y: clamp(at.y, -1, 1) } : { x: 0, y: 0 };
  }

  private drawIdle(): GestureName {
    if (this.bag.length === 0) this.bag = [...IDLE_GESTURES];
    // never the same twice in a row, also not across two rounds
    const others = this.bag.filter((g) => g !== this.lastIdle);
    const name = others[Math.floor(this.idleRng() * others.length)];
    this.bag.splice(this.bag.indexOf(name), 1);
    return name;
  }

  /** A gesture that ended early (or made way for another) is let go of over `RELEASE_MS`. */
  private soften(nowMs: number, motion: Motion | null, snap: boolean): Motion | null {
    if (this.shown && this.shown.act !== this.act) {
      this.released = { motion: this.shown.motion, since: nowMs };
    }
    let out = motion;
    if (this.released) {
      const s = (nowMs - this.released.since) / RELEASE_MS;
      if (s >= 1 || snap) this.released = null;
      else out = fading(motion, this.released.motion, 1 - s);
    }
    this.shown = out && this.act ? { motion: out, act: this.act } : null;
    return out;
  }

  /**
   * The gesture for this frame. Idle gestures and the greeting need an idle figure with nothing to
   * say; they give way the moment there is something, so nothing ever waits for them. The dance
   * only needs a figure that is awake and not busy.
   */
  private gestureAt(nowMs: number, input: PetInput, d: Directive, o: SampleOptions): Motion | null {
    const awake = !d.asleep && (d.badge === null || d.badge === 'offline_mode') && !o.reduced;
    const free = awake && !o.snap && input.functional === 'idle';
    const calm = free && d.clip === 'ruhe' && !input.quiet;
    const dancing = this.act?.name === 'dance';
    // a dance just asked for over a state that forbids it never begins
    const mayDance = awake && (input.functional === 'idle' || input.functional === 'speaking');
    if (this.act && (dancing ? !mayDance : !calm)) this.act = null;
    if (this.act && nowMs - this.act.since >= GESTURE_MS[this.act.name]) this.act = null;

    if (!calm) {
      this.nextGesture = null;
    } else if (!this.act && !this.greeted) {
      this.greeted = true;
      this.act = { name: 'greet', since: nowMs };
    } else if (!this.act) {
      const wait = (range: readonly [number, number]) => nowMs + (range[0] + this.idleRng() * range[1]) * 1000;
      if (this.nextGesture === null) this.nextGesture = wait(this.lastIdle ? NEXT_IDLE_S : FIRST_IDLE_S);
      else if (nowMs >= this.nextGesture) {
        const name = this.drawIdle();
        this.lastIdle = name;
        this.act = { name, since: nowMs };
        this.nextGesture = null;
      }
    }
    return this.act ? motionOf(this.act.name, nowMs - this.act.since) : null;
  }

  /** @param nowMs frame time; @param dt seconds since the last frame (0 for the first). */
  sample(nowMs: number, dt: number, input: PetInput, d: Directive, o: SampleOptions): Pose {
    const t = nowMs / 1000;
    if (this.feeds !== null && input.feeds !== this.feeds) this.fedUntil = nowMs + FEED_MS;
    this.feeds = input.feeds;
    // asleep, muted, private, stopped: neither a treat nor a click moves the figure
    const holdsStill = d.asleep || STILL_BADGES.has(d.badge);
    const fed = nowMs < this.fedUntil && d.badge === null && !d.asleep;

    const face = { ...d.face };
    if (fed) face.froh = 1;

    let poke = 0;
    if (this.pokedAt !== null) {
      const s = Math.max(0, nowMs - this.pokedAt) / POKE_MS;
      if (s >= 1 || holdsStill) this.pokedAt = null;
      else poke = Math.sin(Math.PI * Math.sqrt(s));
    }
    if (poke > 0) face.froh = Math.max(face.froh, 0.9);
    const move = this.soften(nowMs, this.gestureAt(nowMs, input, d, o), !!o.snap || o.reduced);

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

    const joy = d.bounce > 0 ? input.expression : null;
    if (joy !== null && joy !== this.joyOf) this.joySince = nowMs;
    this.joyOf = joy;
    const jumping = joy !== null && nowMs - this.joySince < HOP_MS;

    // the gaze eases after the pointer
    const follow = o.snap ? 1 : approach(dt, LOOK_TAU);
    const target = o.reduced || d.asleep || d.badge !== null ? { x: 0, y: 0 } : this.lookTarget;
    moving ||= Math.abs(target.x - this.gaze.x) + Math.abs(target.y - this.gaze.y) > 0.02;
    this.gaze.x += (target.x - this.gaze.x) * follow;
    this.gaze.y += (target.y - this.gaze.y) * follow;

    const bounce = o.reduced ? 0 : Math.max(jumping ? d.bounce : 0, fed ? 0.6 : 0);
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

    this.busy =
      moving || fed || bounce > 0 || mouth > 0.01 || d.talking || farewell || stretch > 0 ||
      poke > 0 || move !== null;

    // The mouth follows the voice unless the state says Nox is not speaking: a posture (unsure,
    // asking back) and the offline mode are only words next to a figure that does speak.
    const voiced =
      d.badge === null || d.badge === 'offline_mode' || d.badge === 'unsure' || d.badge === 'asking'
        ? clamp(mouth * MOUTH_GAIN)
        : 0;
    const morphs = { ...this.morphs, reden: voiced };
    morphs.zu = Math.max(morphs.zu, blink);
    for (const [name, weight] of Object.entries(move?.face ?? {})) {
      const morph = name as keyof typeof morphs;
      morphs[morph] = Math.max(morphs[morph], weight);
    }
    if (!d.talking) morphs.reden = Math.max(morphs.reden, move?.mouth ?? 0);

    const turns: Turns = {};
    for (const bone of BONES) {
      const [pitch, yaw, roll] = move?.turns[bone] ?? [0, 0, 0];
      const head = bone === 'kopf' ? 1 : 0;
      turns[bone] = [pitch + head * this.gaze.y * LOOK_PITCH, yaw + head * this.gaze.x * LOOK_YAW, roll];
    }
    const duck = o.reduced ? 0 : poke;
    const sway = d.talking && !o.reduced ? SWAY_RAD * voiced * Math.sin(2 * Math.PI * SWAY_HZ * t) : 0;
    return {
      clip: d.clip,
      once: d.once,
      // reduced motion: the clips hold one pose; face and mouth still tell the state
      speed: o.reduced ? 0 : d.speed,
      morphs,
      tilt: this.tilt + sway + STRETCH_LEAN * stretch + (move?.tilt ?? 0),
      lift:
        this.lift + hop + (o.reduced ? 0 : VOICE_LIFT * voiced) + STRETCH_LIFT * stretch +
        (move?.lift ?? 0) - 0.04 * duck,
      turns,
      // the figure's light breathes with the voice
      glow: this.glow * (1 + 0.35 * voiced + 0.3 * poke),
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
