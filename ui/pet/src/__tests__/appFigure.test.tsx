/**
 * Which pet the 3D variant ends up with, through `App`: the figure when it can be drawn, the 2D
 * pet whenever it cannot, and the states nobody may miss spelled out. The GPU is a stand-in.
 */

import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from '../App';
import { FIGURE_LOAD_TIMEOUT_MS, FigurePet } from '../FigurePet';
import { getFigure } from '../figure/registry';
import { INITIAL_STATE, deriveAnim, toInput } from '../petState';
import { petTranslator } from '../strings';

const gpu = vi.hoisted(() => ({
  webgl: true,
  load: 'ok' as 'ok' | 'fail' | 'hang',
  frames: 0,
  disposed: 0,
}));

vi.mock('../Pet', () => ({ Pet: () => <div data-testid="procedural" /> }));
vi.mock('../figure/scene', () => ({
  createRenderer: () => {
    if (!gpu.webgl) throw new Error('Error creating WebGL context.');
    return { dispose: () => {} };
  },
  loadModel: () => {
    if (gpu.load === 'fail') return Promise.reject(new Error('HTTP 404'));
    if (gpu.load === 'hang') return new Promise(() => {});
    return Promise.resolve({ dispose: () => {} });
  },
  createScene: () => ({
    hitBox: { left: 0.25, top: 0.1, width: 0.5, height: 0.8 },
    resize: () => {},
    frame: () => {
      gpu.frames += 1;
    },
    dispose: () => {
      gpu.disposed += 1;
    },
  }),
}));

const app = (over: { variantId?: string; stillExpression?: string } = {}) => (
  <App
    token={null}
    lang="de"
    overlay={false}
    variantId={over.variantId ?? 'funzel'}
    still
    animate={false}
    stillExpression={over.stillExpression ?? 'normal'}
  />
);

beforeEach(() => {
  Object.assign(gpu, { webgl: true, load: 'ok', frames: 0, disposed: 0 });
  vi.spyOn(console, 'warn').mockImplementation(() => {});
  vi.spyOn(console, 'info').mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('the 3D figure in the app', () => {
  it('draws the figure and releases it when another creature is chosen', async () => {
    const view = render(app());
    await waitFor(() => expect(gpu.frames).toBeGreaterThan(0));
    expect(screen.queryByTestId('procedural')).toBeNull();
    view.rerender(app({ variantId: 'fox' }));
    expect(screen.getByTestId('procedural')).toBeDefined();
    expect(gpu.disposed).toBe(1);
  });

  it('marks how much of its square the figure fills, for clicks beside it', async () => {
    render(app());
    await waitFor(() => expect(document.querySelector('[data-hit-box]')).not.toBeNull());
    const box = document.querySelector<HTMLElement>('[data-hit-box]')!;
    expect([box.style.left, box.style.width, box.style.height]).toEqual(['25%', '50%', '80%']);
  });

  it('labels privacy in words', async () => {
    render(app({ stillExpression: 'privacy' }));
    await waitFor(() => expect(screen.getByRole('img', { name: /Privatsphäre/ })).toBeDefined());
    expect(document.querySelector('[data-badge="privacy"]')?.textContent).toContain('Privatsphäre');
  });

  it('says in words when it is unsure or waits for an answer, never by posture alone', async () => {
    const { unmount } = render(app({ stillExpression: 'unsure' }));
    await waitFor(() => expect(screen.getByRole('img', { name: /unsicher/ })).toBeDefined());
    expect(document.querySelector('[data-badge="unsure"]')?.textContent).toContain('unsicher');
    unmount();
    render(app({ stillExpression: 'asking' }));
    await waitFor(() => expect(screen.getByRole('img', { name: /wartet auf Antwort/ })).toBeDefined());
    expect(document.querySelector('[data-badge="asking"]')?.textContent).toContain('wartet auf Antwort');
  });

  it('says in words why the figure sleeps', async () => {
    const { unmount } = render(app({ stillExpression: 'microphone_off' }));
    await waitFor(() => expect(screen.getByRole('img', { name: /Mikrofon aus/ })).toBeDefined());
    expect(document.querySelector('[data-badge="mic_off"]')?.textContent).toContain('Mikrofon aus');
    unmount();
    render(app({ stillExpression: 'quiet_hours' }));
    await waitFor(() => expect(screen.getByRole('img', { name: /Ruhezeit/ })).toBeDefined());
    expect(document.querySelector('[data-badge="quiet_hours"]')?.textContent).toContain('Ruhezeit');
  });

  it('writes the offline mode and the sleeping reason together', async () => {
    const figure = getFigure('funzel')!;
    const input = toInput({ ...INITIAL_STATE, connected: true, sleep: 'offline', rest: 'microphone_off' });
    render(
      <FigurePet
        figure={figure}
        baseUrl="/"
        input={input}
        params={deriveAnim(input)}
        interactive={false}
        onInteract={() => {}}
        t={petTranslator('de')}
        still
        onUnavailable={() => {}}
      />,
    );
    expect(screen.getByRole('img', { name: /Offline-Modus · Mikrofon aus/ })).toBeDefined();
    const chip = document.querySelector('[data-badge="offline_mode"]');
    expect(chip?.getAttribute('data-extra')).toBe('mic_off');
    expect(chip?.textContent).toContain('Offline-Modus · Mikrofon aus');
  });

  it('writes the posture, the offline mode and the resting reason, and the question wins over sleep', async () => {
    const figure = getFigure('funzel')!;
    const input = toInput({
      ...INITIAL_STATE,
      connected: true,
      sleep: 'offline',
      rest: 'microphone_off',
      posture: 'asking',
    });
    render(
      <FigurePet
        figure={figure}
        baseUrl="/"
        input={input}
        params={deriveAnim(input)}
        interactive={false}
        onInteract={() => {}}
        t={petTranslator('de')}
        still
        onUnavailable={() => {}}
      />,
    );
    expect(screen.getByRole('img', { name: /wartet auf Antwort · Offline-Modus · Mikrofon aus/ })).toBeDefined();
    const chip = document.querySelector('[data-badge="asking"]');
    expect(chip?.getAttribute('data-extra')).toBe('offline_mode mic_off');
    expect(chip?.textContent).toContain('Mikrofon aus');
  });

  it('falls back to the 2D pet without WebGL', async () => {
    gpu.webgl = false;
    render(app());
    await waitFor(() => expect(screen.getByTestId('procedural')).toBeDefined());
  });

  it('falls back to the 2D pet when the model does not load', async () => {
    gpu.load = 'fail';
    render(app());
    await waitFor(() => expect(screen.getByTestId('procedural')).toBeDefined());
  });

  it('does not stay invisible when the model never arrives', async () => {
    gpu.load = 'hang';
    vi.useFakeTimers();
    render(app());
    // the renderer chunk first, then the load deadline
    await vi.dynamicImportSettled();
    await act(() => vi.advanceTimersByTimeAsync(FIGURE_LOAD_TIMEOUT_MS + 10));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByTestId('procedural')).toBeDefined();
  });
});
