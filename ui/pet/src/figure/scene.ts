/**
 * The figure on a transparent canvas: loading, lights, a camera that frames whatever model it got.
 */

import {
  DirectionalLight,
  HemisphereLight,
  NeutralToneMapping,
  PerspectiveCamera,
  Scene,
  WebGLRenderer,
} from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

import type { Pose } from './contract';
import { type HitBox, figureHitBox } from './hitBox';
import { FigureModel } from './model';

const FOV = 28;
/** Room around the figure for waving arms and hops. */
const MARGIN = 1.2;
const MAX_PIXEL_RATIO = 2;

export interface FigureScene {
  readonly model: FigureModel;
  /** The part of the canvas the figure stands in. */
  readonly hitBox: HitBox;
  resize(size: number, pixelRatio: number): void;
  frame(pose: Pose, dt: number, snap?: boolean): void;
  dispose(): void;
}

export interface SceneOptions {
  /** Draw even on a software GPU (dev previews, screenshots). */
  allowSoftware?: boolean;
  onContextLost: () => void;
}

export async function loadModel(url: string): Promise<FigureModel> {
  const gltf = await new GLTFLoader().loadAsync(url);
  return new FigureModel(gltf.scene, gltf.animations);
}

/** Throws without a usable WebGL2; the caller falls back to the 2D pet. */
export function createRenderer(canvas: HTMLCanvasElement, options: SceneOptions): WebGLRenderer {
  const renderer = new WebGLRenderer({
    canvas,
    alpha: true,
    antialias: true,
    powerPreference: 'low-power',
    // a software rasteriser would spend a whole CPU core on the figure; the 2D pet does not
    failIfMajorPerformanceCaveat: !options.allowSoftware,
  });
  renderer.setClearColor(0x000000, 0);
  renderer.toneMapping = NeutralToneMapping;
  return renderer;
}

export function createScene(
  canvas: HTMLCanvasElement,
  renderer: WebGLRenderer,
  model: FigureModel,
  options: SceneOptions,
): FigureScene {
  const scene = new Scene();
  scene.add(model.root);
  scene.add(new HemisphereLight(0xfff4e6, 0x4a3a52, 1.5));
  const key = new DirectionalLight(0xfff1dc, 2.2);
  key.position.set(1.5, 2.5, 3);
  const rim = new DirectionalLight(0xbcd0ff, 1.1);
  rim.position.set(-3, 1.5, -2);
  scene.add(key, rim);

  const { center, size } = model.framing;
  // a square canvas: the larger of width and height decides, measured at the figure's front
  const half = (Math.max(size.x, size.y) / 2) * MARGIN;
  const distance = half / Math.tan((FOV * Math.PI) / 360) + size.z / 2;
  const camera = new PerspectiveCamera(FOV, 1, distance / 20, distance * 4);
  camera.position.set(center.x, center.y + distance * 0.08, center.z + distance);
  camera.lookAt(center);

  const lost = (event: Event): void => {
    event.preventDefault();
    options.onContextLost();
  };
  canvas.addEventListener('webglcontextlost', lost);

  return {
    model,
    hitBox: figureHitBox(size, MARGIN),
    resize(pixels, pixelRatio) {
      renderer.setPixelRatio(Math.min(pixelRatio, MAX_PIXEL_RATIO));
      renderer.setSize(pixels, pixels, false);
    },
    frame(pose, dt, snap) {
      model.apply(pose, dt, snap);
      renderer.render(scene, camera);
    },
    dispose() {
      canvas.removeEventListener('webglcontextlost', lost);
      model.dispose();
      renderer.dispose();
    },
  };
}
