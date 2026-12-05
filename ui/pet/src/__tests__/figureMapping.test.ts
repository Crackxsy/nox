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

  it('knows funzel and nothing it was not told about', () => {
    expect(getFigure('funzel')?.model).toMatch(/\.gl(tf|b)$/);
    expect(getFigure('fox')).toBeNull();
    expect(getFigure('toString')).toBeNull();
    expect(getFigure(null)).toBeNull();
  });
});
