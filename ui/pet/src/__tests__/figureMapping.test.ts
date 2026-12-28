import { describe, expect, it } from 'vitest';

import { CLIPS } from '../figure/contract';
import { EXPRESSION_LOOKS, directiveFor } from '../figure/mapping';
import { getFigure } from '../figure/registry';
import { EXPRESSIONS, INITIAL_STATE, type PetState, toInput } from '../petState';

const input = (over: Partial<PetState> = {}) => toInput({ ...INITIAL_STATE, connected: true, ...over });

describe('figure mapping', () => {
  it('gives every one of the expressions its own look', () => {
    const seen = new Set<string>();
    for (const expression of EXPRESSIONS) {
      const look = EXPRESSION_LOOKS[expression];
      expect(look, expression).toBeDefined();
      if (look.clip) expect(CLIPS).toContain(look.clip);
      seen.add(JSON.stringify(directiveFor(input({ expression, intensity: 0.8 }))));
    }
    expect(seen.size).toBe(EXPRESSIONS.length);
  });

  it('shows each functional state with its clip, and labels the ones nobody may miss', () => {
    const of = (functional: PetState['functional']) => directiveFor(input({ functional }));
    expect(of('idle')).toMatchObject({ clip: 'ruhe', badge: null, talking: false });
    expect(of('listening').clip).toBe('zuhoeren');
    expect(of('thinking').clip).toBe('nachdenken');
    expect(of('working').clip).toBe('arbeiten');
    expect(of('speaking').talking).toBe(true);
    expect(of('error')).toMatchObject({ clip: 'fehler', badge: 'error' });
    expect(of('muted')).toMatchObject({ badge: 'muted', talking: false });
    expect(of('privacy')).toMatchObject({ badge: 'privacy', blink: false });
    expect(of('privacy').face.zu).toBe(1);
    expect(of('unavailable')).toMatchObject({ clip: 'verabschieden', once: true, badge: 'unavailable' });
  });

  it('lets no expression soften privacy, mute or error', () => {
    for (const functional of ['privacy', 'muted', 'error'] as const) {
      const d = directiveFor(input({ functional, expression: 'celebrating', intensity: 1 }));
      expect(d.face.froh, functional).toBe(0);
      expect(d.bounce, functional).toBe(0);
    }
  });

  it('is grey and asleep without a connection, whatever the state said before', () => {
    const d = directiveFor(input({ connected: false, functional: 'speaking', expression: 'hype' }));
    expect(d).toMatchObject({ badge: 'offline', dim: 1, talking: false, blink: false });
  });

  it('names the offline sleep tier and treats an unknown expression as normal', () => {
    expect(directiveFor(input({ sleep: 'offline' })).badge).toBe('offline_mode');
    expect(directiveFor(input({ expression: 'made-up' }))).toEqual(directiveFor(input()));
  });

  describe('posture: unsure and asking back', () => {
    const calm = directiveFor(input());
    const posed = (posture: PetState['posture'], over: Partial<PetState> = {}) =>
      directiveFor(input({ posture, ...over }));

    it('tilts the head and always says it in words', () => {
      for (const posture of ['unsure', 'asking'] as const) {
        const d = posed(posture);
        expect(d.badge, posture).toBe(posture);
        expect(d.tilt, posture).toBeGreaterThan(calm.tilt + 0.1);
        expect(d.bounce, posture).toBe(0);
      }
      expect(posed('unsure').face.nachdenklich).toBeGreaterThan(0.4);
      expect(posed('unsure').speed).toBeLessThan(calm.speed);
      expect(posed('asking').face.ueberrascht).toBeGreaterThan(0.3);
    });

    it('does nothing for no posture', () => {
      expect(posed('')).toEqual(calm);
    });

    it('leaves the states that have a pose and a word of their own as they are', () => {
      for (const functional of ['error', 'muted', 'privacy', 'unavailable'] as const) {
        expect(posed('unsure', { functional }), functional).toEqual(directiveFor(input({ functional })));
      }
    });

    it('does not stop Nox talking, and keeps a face that is not neutral', () => {
      expect(posed('asking', { functional: 'speaking' }).talking).toBe(true);
      const hype = posed('unsure', { expression: 'hype', intensity: 1 });
      expect(hype.bounce).toBe(0);
      expect(hype.badge).toBe('unsure');
    });

    it('keeps its own word in the offline mode, with the offline mode next to it', () => {
      for (const posture of ['unsure', 'asking'] as const) {
        expect(posed(posture, { sleep: 'offline' }), posture).toMatchObject({
          badge: posture,
          extra: ['offline_mode'],
        });
      }
      expect(posed('asking', { connected: false }).badge).toBe('offline');
    });

    it('wakes the figure: an open question outranks sleep, in words', () => {
      for (const over of [
        { rest: 'microphone_off' as const },
        { rest: 'quiet_hours' as const, quiet: true },
        { expression: 'sleeping' },
      ]) {
        const d = posed('asking', over);
        expect(d, JSON.stringify(over)).toMatchObject({ asleep: false, badge: 'asking', blink: true });
        expect(d.face.zu).toBe(0);
        expect(d.face.schlaefrig).toBe(0);
      }
      // the reason it would sleep stays written next to the question (honest: the mic is still off)
      expect(posed('asking', { rest: 'microphone_off' })).toMatchObject({
        asleep: false,
        badge: 'asking',
        extra: ['mic_off'],
      });
      expect(posed('unsure', { rest: 'quiet_hours', quiet: true })).toMatchObject({
        asleep: false,
        badge: 'unsure',
        extra: ['quiet_hours'],
      });
      // all three words at once: the posture first, then the offline mode, then the reason
      const both = posed('asking', { rest: 'microphone_off', sleep: 'offline' });
      expect([both.badge, both.extra]).toEqual(['asking', ['offline_mode', 'mic_off']]);
      // without the posture the same figure sleeps
      expect(directiveFor(input({ rest: 'microphone_off' }))).toMatchObject({ asleep: true });
    });
  });

  describe('sleeping and the quiet hours', () => {
    const rest = (r: PetState['rest']) => directiveFor(input({ rest: r }));
    const awake = directiveFor(input());

    it('sleeps for a microphone that is off and for quiet hours, and says why in words', () => {
      for (const [reason, badge] of [
        ['microphone_off', 'mic_off'],
        ['quiet_hours', 'quiet_hours'],
      ] as const) {
        const d = rest(reason);
        expect(d, reason).toMatchObject({ asleep: true, badge, blink: false, talking: false, bounce: 0 });
        expect(d.face.zu, reason).toBe(1);
        expect(d.speed, reason).toBeLessThan(awake.speed);
        expect(d.glow, reason).toBeLessThan(awake.glow);
      }
      expect(awake.asleep).toBe(false);
    });

    it('lets a muted Nox sleep too, with the word that says it', () => {
      const d = directiveFor(input({ functional: 'muted' }));
      expect(d).toMatchObject({ asleep: true, badge: 'muted', blink: false, talking: false });
      expect(d.face.zu).toBe(1);
    });

    it('wakes for anything Nox is doing, whatever the core still says about rest', () => {
      for (const functional of ['listening', 'thinking', 'speaking', 'working', 'error'] as const) {
        const d = directiveFor(input({ functional, rest: 'microphone_off', quiet: true }));
        expect(d.asleep, functional).toBe(false);
        expect(d.badge === 'mic_off' || d.badge === 'quiet_hours', functional).toBe(false);
        expect(d.face.zu, functional).toBeLessThan(1);
      }
    });

    it('writes both words when the offline mode and a resting reason meet, and hides neither', () => {
      for (const [rest, word] of [
        ['microphone_off', 'mic_off'],
        ['quiet_hours', 'quiet_hours'],
      ] as const) {
        const d = directiveFor(input({ sleep: 'offline', rest }));
        expect(d, rest).toMatchObject({ asleep: true, badge: 'offline_mode', extra: [word] });
      }
      // alone, each one is the badge and there is no second word
      expect(directiveFor(input({ sleep: 'offline' }))).toMatchObject({ badge: 'offline_mode', extra: [] });
      expect(directiveFor(input({ rest: 'microphone_off' }))).toMatchObject({
        badge: 'mic_off',
        extra: [],
      });
    });

    it('is asleep for the sleeping expression only while idle', () => {
      expect(directiveFor(input({ expression: 'sleeping' })).asleep).toBe(true);
      expect(directiveFor(input({ expression: 'sleeping', functional: 'listening' })).asleep).toBe(false);
    });

    it('moves less in the quiet hours, awake, and still speaks', () => {
      const lively = { expression: 'hype', intensity: 1 } as const;
      const day = directiveFor(input(lively));
      const night = directiveFor(input({ ...lively, quiet: true }));
      expect(night.bounce).toBe(0);
      expect(night.speed).toBeLessThan(day.speed);
      expect(night.glow).toBeLessThan(day.glow);
      expect(directiveFor(input({ functional: 'speaking', quiet: true })).talking).toBe(true);
    });
  });

  it('knows funzel and nothing it was not told about', () => {
    expect(getFigure('funzel')?.model).toMatch(/\.gl(tf|b)$/);
    expect(getFigure('fox')).toBeNull();
    expect(getFigure('toString')).toBeNull();
    expect(getFigure(null)).toBeNull();
  });
});
