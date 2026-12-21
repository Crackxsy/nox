/**
 * Which pet the 3D variant ends up with, through `App`: the figure when it can be drawn, the 2D
 * pet whenever it cannot, and the states nobody may miss spelled out. The GPU is a stand-in.
 */

import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from '../App';
import { FIGURE_LOAD_TIMEOUT_MS } from '../FigurePet';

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
