/**
 * How much of its square canvas the figure fills, as fractions: the camera frames the larger of
 * width and height with `margin` around it, the figure in the middle. No three.js here.
 */

export interface HitBox {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** A little room around the figure, so a moving ear or arm still takes the click. */
const PAD = 0.02;

export function figureHitBox(size: { x: number; y: number }, margin: number): HitBox {
  const span = Math.max(size.x, size.y) * margin;
  const width = Math.min(1, size.x / span + 2 * PAD);
  const height = Math.min(1, size.y / span + 2 * PAD);
  return { left: (1 - width) / 2, top: (1 - height) / 2, width, height };
}
