/**
 * Where the pet window is solid. The window is a transparent rectangle; the shell asks
 * `window.__noxPetHit()` for the boxes that are painted and lets every click beside them through
 * (`nox.shell.pet_hit`). Boxes are `[x, y, width, height]` in the page's pixels.
 */

/** Chips and the caption: whatever the pet is, these take the pointer. */
const CHROME = '.pet-chip, .pet-ai-voice, .pet-subtitle';

export function hitRegions(root: ParentNode = document): number[][] | null {
  // A creature that knows its outline says so; otherwise the square it is drawn in counts.
  let bodies = root.querySelectorAll('[data-hit-box]');
  if (bodies.length === 0) bodies = root.querySelectorAll('.pet-hit');
  if (bodies.length === 0) return null; // nothing to go by: the window stays solid
  return [...bodies, ...root.querySelectorAll(CHROME)]
    .map((el) => el.getBoundingClientRect())
    .filter((r) => r.width > 0 && r.height > 0)
    .map((r) => [r.x, r.y, r.width, r.height]);
}

export function installHitRegions(): void {
  (window as Window & { __noxPetHit?: () => number[][] | null }).__noxPetHit = () => hitRegions();
}
