// @vitest-environment node
/** The contract held against the shipped model file: no GPU needed to load, only to draw. */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { beforeAll, describe, expect, it } from 'vitest';

import { CLIPS, MORPHS, type Pose, noMorphs } from '../figure/contract';
import { FigureModel } from '../figure/model';
import { getFigure } from '../figure/registry';

const PUBLIC = join(process.cwd(), 'public');

/** The `.gltf` + `.bin` pair packed as one GLB, which parses without fetching anything. */
function asGlb(path: string): ArrayBuffer {
  const json = JSON.parse(readFileSync(path, 'utf-8')) as { buffers: { uri?: string }[] };
  const bin = readFileSync(join(path, '..', json.buffers[0].uri!));
  delete json.buffers[0].uri;
  const pad = (b: Buffer, fill: number) => Buffer.concat([b, Buffer.alloc((4 - (b.length % 4)) % 4, fill)]);
  const chunk = (type: string, body: Buffer) => {
    const head = Buffer.alloc(8);
    head.writeUInt32LE(body.length, 0);
    head.write(type, 4, 'latin1');
    return Buffer.concat([head, body]);
  };
  const body = Buffer.concat([
    chunk('JSON', pad(Buffer.from(JSON.stringify(json)), 0x20)),
    chunk('BIN\0', pad(bin, 0)),
  ]);
  const header = Buffer.alloc(12);
  header.write('glTF', 0, 'latin1');
  header.writeUInt32LE(2, 4);
  header.writeUInt32LE(12 + body.length, 8);
  return new Uint8Array(Buffer.concat([header, body])).buffer;
}

const pose = (over: Partial<Pose> = {}): Pose => ({
  clip: 'ruhe',
  once: false,
  speed: 1,
  morphs: noMorphs(),
  tilt: 0,
  lift: 0,
  glow: 1,
  ...over,
});

describe('the shipped figure', () => {
  let model: FigureModel;

  beforeAll(async () => {
    const gltf = await new GLTFLoader().parseAsync(asGlb(join(PUBLIC, getFigure('funzel')!.model)), '');
    model = new FigureModel(gltf.scene, gltf.animations);
  });

  it('has every clip and morph the renderer drives, and a size to frame', () => {
    for (const clip of CLIPS) expect(model.clipNames).toContain(clip);
    expect([...model.morphNames]).toEqual([...MORPHS]);
    expect(model.framing.size.y).toBeGreaterThan(0);
    expect(Number.isFinite(model.framing.center.length())).toBe(true);
  });

  it('opens and closes the mouth through every clip', () => {
    for (const clip of CLIPS) {
      const open = pose({ clip, morphs: { ...noMorphs(), reden: 0.7 } });
      model.apply(open, 0.05);
      model.apply(open, 0.5);
      expect(model.weight('reden'), clip).toBeCloseTo(0.7);
      model.apply(pose({ clip }), 0.05);
      expect(model.weight('reden'), clip).toBe(0);
    }
  });

  it('lets a face go again instead of keeping what was laid over the clip', () => {
    const base = () => {
      model.apply(pose(), 1, true);
      model.apply(pose({ speed: 0 }), 0);
      return model.weight('froh', false)!;
    };
    const before = base();
    model.apply(pose({ speed: 0, morphs: { ...noMorphs(), froh: 1 } }), 0);
    expect(model.weight('froh', false)).toBe(1);
    model.apply(pose({ speed: 0 }), 0);
    expect(model.weight('froh', false)).toBeCloseTo(before);
  });

  it('shuts the eyes without the expression pushing through them, mouth untouched', () => {
    const face = pose({ speed: 0, morphs: { ...noMorphs(), ueberrascht: 1, froh: 1 } });
    model.apply(face, 0, true);
    expect(model.weight('froh', true)).toBe(0);
    expect(model.weight('ueberrascht', true)).toBeLessThanOrEqual(1.0001);
    expect(model.weight('froh', false)).toBe(1);
    model.apply({ ...face, morphs: { ...face.morphs, zu: 1 } }, 0);
    expect(model.weight('ueberrascht', true)).toBe(0);
    expect(model.weight('ueberrascht', false)).toBe(1);
  });

  it('refuses a model without the idle animation', () => {
    expect(() => new FigureModel(model.root, [])).toThrow(/ruhe/);
  });
});

describe('figure model gestures', () => {
  it('turns the arms of the shipped figure on top of the clip, and lets go again', async () => {
    const gltf = await new GLTFLoader().parseAsync(asGlb(join(PUBLIC, getFigure('funzel')!.model)), '');
    const model = new FigureModel(gltf.scene, gltf.animations);
    const rest = () => model.quaternionOf('arm_R')!;
    for (let i = 0; i < 5; i += 1) model.apply(pose(), 0.1);
    const before = rest();
    // held still, so the clip itself cannot move the arm between the readings
    for (let i = 0; i < 5; i += 1) model.apply(pose({ speed: 0 }), 0.1);
    const held = rest();
    for (let i = 0; i < 5; i += 1) model.apply(pose({ speed: 0, turns: { arm_R: [0, 0, 2] } }), 0.1);
    expect(rest().angleTo(held)).toBeCloseTo(2, 1);
    model.apply(pose({ speed: 0 }), 0.1);
    expect(rest().angleTo(held)).toBeCloseTo(0, 3);
    expect(before.angleTo(held)).toBeLessThan(1);
  });
});
