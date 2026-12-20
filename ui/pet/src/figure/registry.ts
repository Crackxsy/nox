/**
 * The 3D figures the pet window can draw. No three.js here: the main bundle imports this to decide
 * whether to fetch the renderer chunk at all.
 *
 * A figure is only a model file. Everything the renderer drives is found by name in that file
 * (`contract.ts`), so another figure with the same clip and morph names needs no code - replace the
 * files, or add one line here.
 */

export interface FigureDef {
  id: string;
  /** Name shown to a screen reader. */
  name: string;
  /** `.gltf` or `.glb`, relative to the page's base URL. */
  model: string;
}

const FIGURES: Readonly<Record<string, FigureDef>> = {
  funzel: { id: 'funzel', name: 'Funzel', model: 'models/funzel/funzel.gltf' },
};

export function getFigure(id: string | null | undefined): FigureDef | null {
  return id && Object.prototype.hasOwnProperty.call(FIGURES, id) ? FIGURES[id] : null;
}
