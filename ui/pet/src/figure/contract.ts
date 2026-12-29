/**
 * What a figure's model file has to offer. The names are the whole interface: no mesh, bone or
 * material name of a particular figure appears anywhere in the code.
 *
 * - Animations (loops of any length): `ruhe` (required), `zuhoeren`, `nachdenken`, `arbeiten`,
 *   `fehler`, `verabschieden`. A missing one falls back to `ruhe`.
 * - Morph targets, 0..1, on any mesh: `froh`, `nachdenklich`, `ueberrascht`, `schlaefrig`, `zu`
 *   (eyes shut, also used for blinking) and `reden` (mouth, follows the voice). A missing one is
 *   ignored.
 * - Nodes, optional: `kopf`, `arm_L`, `arm_R` — gestures turn them on top of the clips (a wave, a
 *   look around, the dance). A missing one stays with what the clip says.
 * - Materials with an emissive colour are the figure's own light; the renderer dims and raises it.
 * - The model faces +Z (the glTF convention); size and origin are free, the camera frames it.
 */

export const IDLE_CLIP = 'ruhe';
export const CLIPS = [
  IDLE_CLIP,
  'zuhoeren',
  'nachdenken',
  'arbeiten',
  'fehler',
  'verabschieden',
] as const;
export type ClipName = (typeof CLIPS)[number];

export const FACE_MORPHS = ['froh', 'nachdenklich', 'ueberrascht', 'schlaefrig', 'zu'] as const;
export type FaceMorph = (typeof FACE_MORPHS)[number];
export const MOUTH_MORPH = 'reden';
export const MORPHS = [...FACE_MORPHS, MOUTH_MORPH] as const;
export type MorphName = (typeof MORPHS)[number];

export type Morphs = Record<MorphName, number>;

export const BONES = ['kopf', 'arm_L', 'arm_R'] as const;
export type BoneName = (typeof BONES)[number];
/** Extra rotation in radians: pitch, yaw, roll. */
export type Turns = Partial<Record<BoneName, readonly [number, number, number]>>;

export function noMorphs(): Morphs {
  return { froh: 0, nachdenklich: 0, ueberrascht: 0, schlaefrig: 0, zu: 0, reden: 0 };
}

/** One frame's worth of what the figure should look like. */
export interface Pose {
  clip: ClipName;
  /** Play once and hold the last frame (the farewell). */
  once: boolean;
  /** Playback rate; 0 holds the clip still. */
  speed: number;
  morphs: Morphs;
  /** Sideways lean in radians. */
  tilt: number;
  /** Raise (positive) or sink, as a fraction of the figure's height. */
  lift: number;
  /** Factor on the model's own emissive light. */
  glow: number;
  /** Bones turned on top of the clip. */
  turns?: Turns;
}
