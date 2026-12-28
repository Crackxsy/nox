import { describe, expect, it } from 'vitest';

import { ASLEEP_FPS, FigureAnimator, IDLE_FPS, REDUCED_FPS, STRETCH_MS, fpsCap } from '../figure/animator';
import { directiveFor } from '../figure/mapping';
import { INITIAL_STATE, type PetState, toInput } from '../petState';

const state = (over: Partial<PetState> = {}): PetState => ({ ...INITIAL_STATE, connected: true, ...over });

/** Drive an animator at 30 fps for `ms`, with the state a function of time. */
function run(animator: FigureAnimator, from: number, ms: number, at: (t: number) => PetState) {
  const poses = [];
  for (let t = from; t < from + ms; t += 33) {
    const input = toInput(at(t));
    poses.push(animator.sample(t, 0.033, input, directiveFor(input), { reduced: false }));
  }
  return poses;
}

const speaking = (level: number) => (t: number) =>
  state({ functional: 'speaking', speakingLevel: 0.6, voiceLevel: level, voiceSeq: Math.floor(t / 33) });

describe('figure animator', () => {
  it('opens the mouth with the voice and shuts it in silence', () => {
    const animator = new FigureAnimator();
    const loud = run(animator, 1000, 600, speaking(0.2));
    expect(loud.at(-1)!.morphs.reden).toBeGreaterThan(0.5);
    const quiet = run(animator, 1600, 800, speaking(0));
    expect(quiet.at(-1)!.morphs.reden).toBeLessThan(0.05);
  });

  it('keeps the mouth shut when muted, however loud the level', () => {
    const poses = run(new FigureAnimator(), 1000, 600, (t) =>
      state({ functional: 'muted', voiceLevel: 0.3, voiceSeq: Math.floor(t / 33) }),
    );
    expect(Math.max(...poses.map((p) => p.morphs.reden))).toBe(0);
  });

  it('blinks now and then while idle', () => {
    const shut = run(new FigureAnimator(), 0, 20_000, () => state()).map((p) => p.morphs.zu);
    expect(Math.max(...shut)).toBeGreaterThan(0.8);
    expect(shut.filter((w) => w > 0.5).length).toBeLessThan(shut.length / 10);
  });

  it('eases a face in instead of switching it', () => {
    const animator = new FigureAnimator();
    run(animator, 0, 300, () => state());
    const [first] = run(animator, 300, 33, () => state({ expression: 'happy', intensity: 1 }));
    const later = run(animator, 333, 800, () => state({ expression: 'happy', intensity: 1 })).at(-1)!;
    expect(first.morphs.froh).toBeLessThan(later.morphs.froh);
    expect(later.morphs.froh).toBeGreaterThan(0.8);
  });

  it('cheers for a treat and holds the clips with reduced motion', () => {
    const animator = new FigureAnimator();
    run(animator, 0, 300, () => state());
    const fed = run(animator, 300, 600, () => state({ feeds: 1 })).at(-1)!;
    expect(fed.morphs.froh).toBeGreaterThan(0.8);
    const input = toInput(state({ expression: 'celebrating' }));
    const still = animator.sample(2000, 0.033, input, directiveFor(input), { reduced: true });
    expect(still.speed).toBe(0);
  });

  it('draws less while idle or resting and never more than allowed', () => {
    const cap = (over: Partial<PetState>, busy = false, reduced = false, fps = 60) =>
      fpsCap(fps, directiveFor(toInput(state(over))), busy, reduced);
    expect(cap({}, true)).toBe(60);
    expect(cap({})).toBe(IDLE_FPS);
    expect(cap({ expression: 'sleeping' })).toBe(ASLEEP_FPS);
    expect(cap({ functional: 'privacy' })).toBe(ASLEEP_FPS);
    // a posture is an awake figure with a word next to it, not a still one
    expect(cap({ posture: 'unsure' })).toBe(IDLE_FPS);
    expect(cap({ posture: 'asking' })).toBe(IDLE_FPS);
    expect(cap({ connected: false })).toBe(ASLEEP_FPS);
    expect(cap({}, false, true)).toBe(REDUCED_FPS);
    expect(cap({}, false, false, 15)).toBe(15);
  });

  describe('waking up', () => {
    const asleep = () => state({ rest: 'microphone_off' });
    const lifts = (poses: { lift: number }[]) => poses.map((p) => p.lift);

    it('stretches once when the figure wakes, and then settles', () => {
      const animator = new FigureAnimator();
      const sleeping = run(animator, 0, 1000, asleep);
      expect(animator.busy).toBe(false);
      const woken = run(animator, 1000, STRETCH_MS, () => state());
      const rest = Math.max(...lifts(sleeping.slice(-5)));
      expect(Math.max(...lifts(woken))).toBeGreaterThan(rest + 0.03);
      expect(Math.min(...woken.map((p) => p.tilt))).toBeLessThan(-0.05);
      expect(animator.busy).toBe(true);
      const after = run(animator, 1000 + STRETCH_MS, 3000, () => state());
      expect(Math.max(...lifts(after.slice(-20)))).toBeLessThan(0.01);
      expect(animator.busy).toBe(false);
    });

    it('does not stretch on the first frame, or for a figure that was already awake', () => {
      const first = run(new FigureAnimator(), 0, STRETCH_MS, () => state());
      expect(Math.max(...lifts(first))).toBeLessThan(0.01);
      const animator = new FigureAnimator();
      run(animator, 0, 1000, () => state());
      const again = run(animator, 1000, STRETCH_MS, () => state({ functional: 'listening' }));
      expect(Math.max(...lifts(again))).toBeLessThan(0.05);
    });

    it('does not stretch under reduced motion, and holds the clips', () => {
      const animator = new FigureAnimator();
      const feed = (t: number, st: PetState) => {
        const input = toInput(st);
        return animator.sample(t, 0.033, input, directiveFor(input), { reduced: true });
      };
      for (let t = 0; t < 1000; t += 33) feed(t, asleep());
      const poses = [];
      for (let t = 1000; t < 1000 + STRETCH_MS; t += 33) poses.push(feed(t, state()));
      expect(Math.max(...lifts(poses))).toBeLessThan(0.01);
      expect(poses.every((p) => p.speed === 0)).toBe(true);
    });

    it('does not hold the answer back: the mouth moves while it stretches', () => {
      const animator = new FigureAnimator();
      run(animator, 0, 1000, asleep);
      const talking = run(animator, 1000, 600, (t) =>
        state({ functional: 'speaking', speakingLevel: 0.6, voiceLevel: 0.3, voiceSeq: Math.floor(t / 33) }),
      );
      expect(talking.at(-1)!.morphs.reden).toBeGreaterThan(0.4);
    });

    it('wakes from sleep that came from muting, too', () => {
      const animator = new FigureAnimator();
      run(animator, 0, 1000, () => state({ functional: 'muted' }));
      const woken = run(animator, 1000, STRETCH_MS, () => state());
      expect(Math.max(...lifts(woken))).toBeGreaterThan(0.03);
    });

    it('draws little while it sleeps and never more than allowed', () => {
      const cap = (over: Partial<PetState>, fps = 60) =>
        fpsCap(fps, directiveFor(toInput(state(over))), false, false);
      expect(cap({ rest: 'microphone_off' })).toBe(ASLEEP_FPS);
      expect(cap({ rest: 'quiet_hours' })).toBe(ASLEEP_FPS);
      expect(cap({ functional: 'muted' })).toBe(ASLEEP_FPS);
      expect(cap({ rest: 'quiet_hours' }, 8)).toBe(8);
    // asleep in the offline mode is still asleep: the second word does not wake the drawing
    expect(cap({ rest: 'microphone_off', sleep: 'offline' })).toBe(ASLEEP_FPS);
    });
  });

  describe('posture and the mouth', () => {
    it('keeps the mouth with the voice while unsure or asking back, as it does without', () => {
      for (const posture of ['unsure', 'asking'] as const) {
        const poses = run(new FigureAnimator(), 1000, 600, (t) =>
          state({ functional: 'speaking', posture, speakingLevel: 0.6, voiceLevel: 0.3, voiceSeq: Math.floor(t / 33) }),
        );
        expect(poses.at(-1)!.morphs.reden, posture).toBeGreaterThan(0.4);
      }
      const quiet = run(new FigureAnimator(), 1000, 600, () => state({ functional: 'speaking', posture: 'asking' }));
      expect(quiet.at(-1)!.morphs.reden).toBeLessThan(0.05);
    });

    it('still keeps the mouth shut for the states that are not speaking', () => {
      const poses = run(new FigureAnimator(), 1000, 600, (t) =>
        state({ functional: 'muted', posture: 'asking', voiceLevel: 0.3, voiceSeq: Math.floor(t / 33) }),
      );
      expect(Math.max(...poses.map((p) => p.morphs.reden))).toBe(0);
    });

    it('holds the tilt under reduced motion, as a still pose', () => {
      const animator = new FigureAnimator();
      const input = toInput(state({ posture: 'unsure' }));
      const d = directiveFor(input);
      let pose = animator.sample(0, 0.033, input, d, { reduced: true, snap: true });
      for (let t = 33; t < 1500; t += 33) pose = animator.sample(t, 0.033, input, d, { reduced: true });
      expect(pose.speed).toBe(0);
      expect(pose.tilt).toBeGreaterThan(0.2);
    });
  });

  it('settles after a farewell', () => {
    const animator = new FigureAnimator();
    run(animator, 0, 1000, () => state({ functional: 'unavailable' }));
    expect(animator.busy).toBe(true);
    run(animator, 1000, 4000, () => state({ functional: 'unavailable' }));
    expect(animator.busy).toBe(false);
  });
});
