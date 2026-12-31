/**
 * Where the pet window is solid: the page tells the shell which boxes are painted, so a click
 * beside the figure reaches the program underneath.
 */

import { cleanup, render } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { figureHitBox } from '../figure/hitBox';
import { hitRegions, installHitRegions } from '../hitRegions';

function place(el: Element, x: number, y: number, width: number, height: number): void {
  el.getBoundingClientRect = () => ({ x, y, width, height }) as DOMRect;
}

afterEach(cleanup);

describe('the painted regions', () => {
  it('are the figure itself and the chips, not the square the figure is drawn in', () => {
    const { container } = render(
      <div>
        <button type="button" className="pet-hit">
          <span data-hit-box="" />
        </button>
        <span className="pet-chip pet-capture" />
      </div>,
    );
    place(container.querySelector('.pet-hit')!, 0, 0, 260, 260);
    place(container.querySelector('[data-hit-box]')!, 80, 30, 100, 220);
    place(container.querySelector('.pet-chip')!, 6, 6, 60, 20);
    expect(hitRegions(container)).toEqual([
      [80, 30, 100, 220],
      [6, 6, 60, 20],
    ]);
  });

  it('are the whole drawing for a pet that does not say more', () => {
    const { container } = render(<button type="button" className="pet-hit" />);
    place(container.querySelector('.pet-hit')!, 0, 0, 260, 260);
    expect(hitRegions(container)).toEqual([[0, 0, 260, 260]]);
  });

  it('are unknown while no pet is up, so the window stays solid', () => {
    const { container } = render(<span className="pet-chip" />);
    expect(hitRegions(container)).toBeNull();
  });

  it('are offered to the shell under one name', () => {
    installHitRegions();
    expect((window as Window & { __noxPetHit?: () => unknown }).__noxPetHit?.()).toBeNull();
  });
});

describe('figureHitBox', () => {
  it('is as narrow as the figure and leaves the margin around it free', () => {
    const box = figureHitBox({ x: 1, y: 2 }, 1.25);
    expect(box.width).toBeCloseTo(0.4 + 0.04);
    expect(box.height).toBeCloseTo(0.8 + 0.04);
    expect(box.left).toBeCloseTo((1 - box.width) / 2);
    expect(box.top).toBeCloseTo((1 - box.height) / 2);
  });

  it('never leaves the canvas', () => {
    const box = figureHitBox({ x: 3, y: 3 }, 1);
    expect(box).toEqual({ left: 0, top: 0, width: 1, height: 1 });
  });
});
