import { describe, expect, it } from 'vitest';

import { FigureAnimator } from '../figure/animator';
import { DANCE_MS, IDLE_GESTURES } from '../figure/gestures';
import { directiveFor } from '../figure/mapping';
import { INITIAL_STATE, type PetState, toInput } from '../petState';

const state = (over: Partial<PetState> = {}): PetState => ({ ...INITIAL_STATE, connected: true, ...over });

/** Drive an animator at 30 fps for `ms`. */
function run(animator: FigureAnimator, from: number, ms: number, s: PetState = state(), reduced = false) {
  const input = toInput(s);
  const poses = [];
  for (let t = from; t < from + ms; t += 33) {
    poses.push(animator.sample(t, 0.033, input, directiveFor(input), { reduced }));
  }
  return poses;
}

const arm = (p: ReturnType<typeof run>[number]) => Math.abs(p.turns?.arm_R?.[2] ?? 0);
const hops = (poses: ReturnType<typeof run>) => Math.max(...poses.map((p) => p.lift));

/** An animator that has already said hello. */
function settled(s: PetState = state()): FigureAnimator {
  const animator = new FigureAnimator();
  run(animator, 0, 3000, s);
  return animator;
}

describe('figure gestures', () => {
  it('waves hello once when it appears, not under reduced motion', () => {
    const animator = new FigureAnimator();
    expect(Math.max(...run(animator, 0, 1500).map(arm))).toBeGreaterThan(1);
    expect(arm(run(animator, 1500, 1500).at(-1)!)).toBe(0);
    expect(Math.max(...run(new FigureAnimator(), 0, 1500, state(), true).map(arm))).toBe(0);
  });

  it('reacts to a click at once', () => {
    const animator = settled();
    animator.poke(3000);
    const poses = run(animator, 3033, 100);
    expect(poses.at(-1)!.lift).toBeLessThan(-0.01);
    expect(poses.at(-1)!.morphs.froh).toBeGreaterThan(0.3);
  });

  it('does something different now and then while idle', () => {
    const animator = settled();
    const seen = new Set<string>();
    for (let t = 3000; t < 200_000; t += 100) {
      const input = toInput(state());
      animator.sample(t, 0.1, input, directiveFor(input), { reduced: false });
      if (animator.gesture) seen.add(animator.gesture);
    }
    expect([...seen].sort()).toEqual([...IDLE_GESTURES].sort());
    expect(seen.has('dance')).toBe(false);
  });

  it('drops an idle gesture the moment Nox has something to do', () => {
    const animator = settled();
    let t = 3000;
    while (!animator.gesture) t = (run(animator, t, 100), t + 100);
    run(animator, t, 33, state({ functional: 'listening' }));
    expect(animator.gesture).toBeNull();
  });

  it('dances only when asked, and stops when asked again', () => {
    const animator = settled();
    animator.dance(3000);
    const dancing = run(animator, 3033, 2000);
    expect(animator.gesture).toBe('dance');
    expect(Math.max(...dancing.map(arm))).toBeGreaterThan(1);
    animator.dance(5100);
    expect(animator.gesture).toBeNull();
    animator.dance(6000);
    run(animator, 6033, DANCE_MS + 100);
    expect(animator.gesture).not.toBe('dance');
  });

  it('does not dance while muted or under reduced motion', () => {
    const muted = settled(state({ functional: 'muted' }));
    muted.dance(3000);
    run(muted, 3033, 200, state({ functional: 'muted' }));
    expect(muted.gesture).toBeNull();
    const reduced = settled();
    reduced.dance(3000);
    run(reduced, 3033, 200, state(), true);
    expect(reduced.gesture).toBeNull();
  });

  it('jumps for joy once and then stands, however long the joy lasts', () => {
    const animator = settled();
    const stream = state({ expression: 'streaming', intensity: 1 });
    expect(hops(run(animator, 3000, 1400, stream))).toBeGreaterThan(0.005);
    expect(hops(run(animator, 6000, 3000, stream))).toBeLessThan(0.001);
  });

  it.each([
    ['muted', state({ functional: 'muted' })],
    ['private', state({ functional: 'privacy' })],
    ['stopped', state({ functional: 'unavailable' })],
    ['asleep', state({ expression: 'sleeping' })],
  ])('holds still under a click or a treat while %s', (_, s) => {
    const [left, poked] = [settled(s), settled(s)];
    poked.poke(3000);
    const fed = { ...s, feeds: s.feeds + 1 };
    const still = run(left, 3033, 600, s);
    const clicked = run(poked, 3033, 600, fed);
    const moving = (p: (typeof still)[number]) => [p.lift, p.glow, p.morphs.froh, p.tilt];
    expect(clicked.map(moving)).toEqual(still.map(moving));
  });

  it('eases out of a gesture that is cut off instead of jumping to rest', () => {
    const animator = settled();
    animator.dance(3000);
    const before = arm(run(animator, 3033, 1000).at(-1)!);
    const listening = state({ functional: 'listening' });
    const after = run(animator, 4054, 800, listening);
    expect(animator.gesture).toBeNull();
    expect(arm(after[0])).toBeGreaterThan(before * 0.7);
    expect(arm(after[4])).toBeLessThan(arm(after[0]));
    expect(arm(after.at(-1)!)).toBe(0);
  });

  it('looks towards the pointer', () => {
    const animator = settled();
    animator.look({ x: 1, y: 0 });
    expect(run(animator, 3000, 600).at(-1)!.turns!.kopf![1]).toBeGreaterThan(0.2);
    animator.look(null);
    expect(Math.abs(run(animator, 3600, 1500).at(-1)!.turns?.kopf?.[1] ?? 0)).toBeLessThan(0.02);
  });
});
