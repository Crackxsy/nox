/**
 * A loaded figure: clips with crossfades, morph targets, its own light. No renderer here, so the
 * contract can be tested against the shipped file without a GPU.
 */

import {
  AnimationAction,
  AnimationClip,
  AnimationMixer,
  Box3,
  Euler,
  LoopOnce,
  LoopRepeat,
  Material,
  Mesh,
  MeshStandardMaterial,
  Object3D,
  Quaternion,
  Texture,
  Vector3,
} from 'three';

import { BONES, type BoneName, type ClipName, FACE_MORPHS, IDLE_CLIP, MORPHS, type MorphName, type Pose } from './contract';

export const CROSSFADE_S = 0.35;
/** The pose a held clip (reduced motion, still frames) shows, as a fraction of its length. */
const HELD_AT = 0.5;

interface MorphSlot {
  influences: number[];
  index: Partial<Record<MorphName, number>>;
  /** What the clips alone say: the mixer only writes a weight when it changes, so keep it. */
  fromClips: number[];
  /** `zu` moves this mesh, so it is part of an eye. */
  eye: boolean;
}

const EXPRESSIVE = FACE_MORPHS.filter((name) => name !== 'zu');

/** Whether the morph target `i` really displaces the mesh (exporters list all names on all). */
function moves(mesh: Mesh, i: number): boolean {
  const target = mesh.geometry.morphAttributes.position?.[i];
  if (!target) return false;
  for (let v = 0; v < target.count; v += 1) {
    if (Math.abs(target.getX(v)) + Math.abs(target.getY(v)) + Math.abs(target.getZ(v)) > 1e-5) return true;
  }
  return false;
}

/**
 * Morph targets add up. On an eye that goes wrong: a blink on top of a wide-eyed face, or two faces
 * at once, push the lids through each other. So the expressions share one eye (their sum stays at
 * most 1) and give way to `zu` as the eye shuts. A smile stays with the mouth and brows: an eye
 * squinting into an arc reads as a hollow socket at this size, so the eyes stay open.
 * Mouth and brows are not touched by any of this.
 */
function settleEye(slot: MorphSlot): void {
  const { influences, index } = slot;
  if (index.froh !== undefined) influences[index.froh] = 0;
  let sum = 0;
  for (const name of EXPRESSIVE) {
    const i = index[name];
    if (i !== undefined) sum += influences[i];
  }
  const shut = index.zu === undefined ? 0 : Math.min(1, influences[index.zu]);
  const scale = ((sum > 1 ? 1 / sum : 1) * (1 - shut));
  for (const name of EXPRESSIVE) {
    const i = index[name];
    if (i !== undefined) influences[i] *= scale;
  }
}

export interface Framing {
  center: Vector3;
  size: Vector3;
}

export class FigureModel {
  /** Add this to the scene; it carries the lean and the lift. */
  readonly root: Object3D;
  readonly framing: Framing;
  readonly clipNames: readonly string[];
  readonly morphNames: readonly MorphName[];
  private readonly mixer: AnimationMixer;
  private readonly actions = new Map<string, AnimationAction>();
  private readonly slots: MorphSlot[] = [];
  private readonly lights: { material: MeshStandardMaterial; base: number }[] = [];
  private readonly bones: { name: BoneName; node: Object3D; fromClips: Quaternion }[] = [];
  private readonly turn = new Quaternion();
  private readonly angles = new Euler();
  private current: AnimationAction | null = null;
  private currentName: ClipName | null = null;

  constructor(scene: Object3D, animations: readonly AnimationClip[]) {
    if (!animations.some((c) => c.name === IDLE_CLIP)) {
      throw new Error(`the figure has no "${IDLE_CLIP}" animation`);
    }
    this.root = new Object3D();
    this.root.add(scene);
    this.mixer = new AnimationMixer(scene);
    for (const clip of animations) this.actions.set(clip.name, this.mixer.clipAction(clip));
    this.clipNames = animations.map((c) => c.name);

    const found = new Set<MorphName>();
    const seen = new Set<Material>();
    scene.traverse((node) => {
      if (!(node instanceof Mesh)) return;
      // the clips move meshes beyond their rest bounds; there is only one figure to draw anyway
      node.frustumCulled = false;
      for (const material of ([] as Material[]).concat(node.material)) {
        if (seen.has(material)) continue;
        seen.add(material);
        if (material instanceof MeshStandardMaterial && material.emissive.getHex() !== 0) {
          this.lights.push({ material, base: material.emissiveIntensity });
        }
      }
      const influences = node.morphTargetInfluences;
      const dictionary = node.morphTargetDictionary;
      if (!influences || !dictionary) return;
      const index: Partial<Record<MorphName, number>> = {};
      for (const name of MORPHS) {
        if (dictionary[name] === undefined) continue;
        index[name] = dictionary[name];
        found.add(name);
      }
      const eye = index.zu !== undefined && moves(node, index.zu);
      this.slots.push({ influences, index, eye, fromClips: influences.slice() });
    });
    this.morphNames = MORPHS.filter((m) => found.has(m));

    this.show(IDLE_CLIP, false, true);
    this.mixer.update(0);
    // after the first update: the mixer only writes a bone again when the clip moves it
    for (const name of BONES) {
      const node = scene.getObjectByName(name);
      if (node) this.bones.push({ name, node, fromClips: node.quaternion.clone() });
    }
    this.root.updateMatrixWorld(true);
    const box = new Box3().setFromObject(this.root, true);
    this.framing = { center: box.getCenter(new Vector3()), size: box.getSize(new Vector3()) };
  }

  private show(name: ClipName, once: boolean, snap: boolean): void {
    if (name === this.currentName) return;
    const action = this.actions.get(name) ?? this.actions.get(IDLE_CLIP)!;
    this.currentName = name;
    if (action === this.current) return;
    action.reset();
    action.setLoop(once ? LoopOnce : LoopRepeat, once ? 1 : Infinity);
    action.clampWhenFinished = once;
    action.play();
    if (this.current) {
      if (snap) this.current.stop();
      else {
        this.current.fadeOut(CROSSFADE_S);
        action.fadeIn(CROSSFADE_S);
      }
    }
    this.current = action;
  }

  /** Advance by `dt` seconds and take on `pose`. `snap` skips the crossfade. */
  apply(pose: Pose, dt: number, snap = false): void {
    this.show(pose.clip, pose.once, snap);
    // give the mixer back what it wrote last, then lay the pose over its result
    for (const slot of this.slots) {
      for (let i = 0; i < slot.fromClips.length; i += 1) slot.influences[i] = slot.fromClips[i];
    }
    for (const bone of this.bones) bone.node.quaternion.copy(bone.fromClips);
    const action = this.current!;
    if (pose.speed === 0) {
      // held still: finish any fade and stand in the middle of the clip
      for (const other of this.actions.values()) if (other !== action) other.stop();
      action.stopFading();
      action.setEffectiveWeight(1);
      action.time = action.getClip().duration * HELD_AT;
      this.mixer.update(0);
    } else {
      // the mixer keeps real time (crossfades take as long at any pace), the action the pace
      action.setEffectiveTimeScale(pose.speed);
      this.mixer.update(dt);
    }
    for (const slot of this.slots) {
      for (let i = 0; i < slot.fromClips.length; i += 1) slot.fromClips[i] = slot.influences[i];
      for (const [name, i] of Object.entries(slot.index) as [MorphName, number][]) {
        // the voice alone owns the mouth; a face adds to what the clip already shows
        slot.influences[i] = name === 'reden' ? pose.morphs.reden : Math.max(slot.fromClips[i], pose.morphs[name]);
      }
      if (slot.eye) settleEye(slot);
    }
    for (const bone of this.bones) {
      bone.fromClips.copy(bone.node.quaternion);
      const [pitch, yaw, roll] = pose.turns?.[bone.name] ?? [0, 0, 0];
      bone.node.quaternion.premultiply(this.turn.setFromEuler(this.angles.set(pitch, yaw, roll)));
    }
    this.root.rotation.z = pose.tilt;
    this.root.position.y = pose.lift * this.framing.size.y;
    for (const light of this.lights) light.material.emissiveIntensity = light.base * pose.glow;
  }

  /** How a bone is turned now (tests). */
  quaternionOf(name: BoneName): Quaternion | null {
    return this.bones.find((b) => b.name === name)?.node.quaternion.clone() ?? null;
  }

  /** The current weight of a morph on the first mesh that has it, optionally only among the eyes
   * or the rest (tests). */
  weight(name: MorphName, eye?: boolean): number | null {
    for (const slot of this.slots) {
      if (eye !== undefined && slot.eye !== eye) continue;
      const i = slot.index[name];
      if (i !== undefined) return slot.influences[i];
    }
    return null;
  }

  dispose(): void {
    this.mixer.stopAllAction();
    this.root.traverse((node) => {
      if (!(node instanceof Mesh)) return;
      node.geometry.dispose();
      for (const material of ([] as Material[]).concat(node.material)) {
        for (const value of Object.values(material)) if (value instanceof Texture) value.dispose();
        material.dispose();
      }
    });
  }
}
