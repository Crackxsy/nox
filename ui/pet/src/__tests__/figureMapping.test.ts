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

    it('does not hide the offline mode, and is not shown without a connection', () => {
      expect(posed('asking', { sleep: 'offline' }).badge).toBe('offline_mode');
      expect(posed('asking', { connected: false }).badge).toBe('offline');
    });
  });

  it('knows funzel and nothing it was not told about', () => {
    expect(getFigure('funzel')?.model).toMatch(/\.gl(tf|b)$/);
    expect(getFigure('fox')).toBeNull();
    expect(getFigure('toString')).toBeNull();
    expect(getFigure(null)).toBeNull();
  });
});
