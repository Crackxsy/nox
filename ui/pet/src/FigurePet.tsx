/**
 * The 3D figure as a pet, driven by the same state machine as the 2D renderers. Its own chunk
 * (with three.js), fetched only when a figure is the chosen creature.
 *
 * Frames: at most what the pet is allowed (`params.fps`), less while it only idles or rests
 * (`fpsCap`), none at all while the window is hidden. `prefers-reduced-motion`: the clips hold one
 * pose; face, blink and mouth still tell the state. No WebGL2, a model that will not load or a lost
 * context call `onUnavailable`, and `App.tsx` falls back to the 2D pet.
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import { FigureAnimator, fpsCap } from './figure/animator';
import { directiveFor } from './figure/mapping';
import type { FigureDef } from './figure/registry';
import { type FigureScene, createRenderer, createScene, loadModel } from './figure/scene';
import type { AnimParams, PetInput } from './petState';
import { FrameClock, watchMedia, watchPixelRatio } from './relief/clock';
import type { PetKey, PetT } from './strings';

export const FIGURE_LOAD_TIMEOUT_MS = 8000;
const REDUCED_MOTION = '(prefers-reduced-motion: reduce)';
const BADGE_ICONS = {
  offline: '⊘',
  offline_mode: '⊘',
  unavailable: '■',
  error: '!',
  muted: '✕',
  privacy: '⛨',
  unsure: '?',
  asking: '…',
  mic_off: '✕',
  quiet_hours: '☾',
} as const;

export interface FigurePetProps {
  figure: FigureDef;
  baseUrl: string;
  input: PetInput;
  /** `fps` and `paused`. */
  params: AnimParams;
  interactive: boolean;
  onInteract: (type: 'click' | 'feed', x: number, y: number) => void;
  t: PetT;
  size?: number;
  still?: boolean;
  /** Dev preview: draw on a software GPU too (screenshots). */
  preview?: boolean;
  /** The figure cannot be shown here; the caller switches to its fallback. */
  onUnavailable: (reason: string) => void;
}

export function FigurePet({
  figure,
  baseUrl,
  input,
  params,
  interactive,
  onInteract,
  t,
  size = 260,
  still = false,
  preview = false,
  onUnavailable,
}: FigurePetProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const inputRef = useRef(input);
  const paramsRef = useRef(params);
  /** Draws the next frame at once: a change must not wait out a slow resting rate. */
  const wakeRef = useRef<() => void>(() => {});
  const [ready, setReady] = useState(false);

  useEffect(() => {
    inputRef.current = input;
    paramsRef.current = params;
    wakeRef.current();
  }, [input, params]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let cancelled = false;
    let scene: FigureScene | null = null;
    let raf = 0;
    const cleanups: (() => void)[] = [];
    const fail = (error: unknown): void => {
      if (cancelled) return;
      cancelled = true;
      cancelAnimationFrame(raf);
      onUnavailable(error instanceof Error ? error.message : String(error));
    };
    const options = { allowSoftware: preview, onContextLost: () => fail('WebGL context lost') };

    const start = async (): Promise<void> => {
      // the GPU first: without it the model need not be fetched
      const renderer = createRenderer(canvas, options);
      let timer = 0;
      const timeout = new Promise<never>((_, reject) => {
        timer = window.setTimeout(
          () => reject(new Error(`figure load timed out after ${FIGURE_LOAD_TIMEOUT_MS} ms`)),
          FIGURE_LOAD_TIMEOUT_MS,
        );
      });
      const loading = loadModel(`${baseUrl}${figure.model}`);
      try {
        const model = await Promise.race([loading, timeout]);
        if (cancelled) {
          model.dispose();
          renderer.dispose();
          return;
        }
        scene = createScene(canvas, renderer, model, options);
      } catch (error) {
        renderer.dispose();
        loading.then((late) => late.dispose()).catch(() => {});
        throw error;
      } finally {
        window.clearTimeout(timer);
      }
      run(scene);
    };

    const run = (view: FigureScene): void => {
      let reduced = !!window.matchMedia?.(REDUCED_MOTION).matches;
      const animator = new FigureAnimator();
      const startMs = performance.now();
      const clock = new FrameClock(startMs);
      let lastFrameMs = 0;
      let cap = 0;

      const draw = (nowMs: number, first: boolean): void => {
        const { dt } = clock.tick(nowMs, first);
        const current = inputRef.current;
        const directive = directiveFor(current);
        const snap = first || still;
        const pose = animator.sample(nowMs, dt, current, directive, { reduced: reduced || still, snap });
        view.frame(pose, dt, snap);
        cap = fpsCap(paramsRef.current.fps, directive, animator.busy, reduced);
      };

      view.resize(size, window.devicePixelRatio || 1);
      draw(startMs, true);
      setReady(true);

      const loop = (nowMs: number): void => {
        raf = requestAnimationFrame(loop);
        if (nowMs - lastFrameMs < 1000 / cap - 1) return;
        lastFrameMs = nowMs;
        try {
          draw(nowMs, false);
        } catch (error) {
          fail(error);
        }
      };
      const stop = (): void => {
        cancelAnimationFrame(raf);
        raf = 0;
      };
      // a hidden or paused pet asks for no frames at all
      const resume = (): void => {
        if (still || cancelled || document.hidden || paramsRef.current.paused) {
          stop();
          return;
        }
        if (raf !== 0) return;
        clock.resume(performance.now());
        raf = requestAnimationFrame(loop);
      };
      wakeRef.current = () => {
        cap = paramsRef.current.fps;
        if (still) draw(performance.now(), false);
        else resume();
      };
      document.addEventListener('visibilitychange', resume);
      cleanups.push(
        () => document.removeEventListener('visibilitychange', resume),
        watchMedia(REDUCED_MOTION, (on) => {
          reduced = on;
        }),
        watchPixelRatio((ratio) => {
          view.resize(size, ratio);
          wakeRef.current();
        }),
      );
      resume();
    };

    start().catch(fail);
    return () => {
      cancelled = true;
      cancelAnimationFrame(raf);
      wakeRef.current = () => {};
      for (const cleanup of cleanups) cleanup();
      scene?.dispose();
      setReady(false);
    };
  }, [figure, baseUrl, size, still, preview, onUnavailable]);

  const handleClick = useCallback(
    (event: React.MouseEvent<HTMLButtonElement>) => {
      const rect = event.currentTarget.getBoundingClientRect();
      const centred = event.clientX === 0 && event.clientY === 0;
      onInteract(
        event.shiftKey ? 'feed' : 'click',
        Math.round(centred ? rect.width / 2 : event.clientX - rect.left),
        Math.round(centred ? rect.height / 2 : event.clientY - rect.top),
      );
    },
    [onInteract],
  );

  const { badge, extra, dim } = directiveFor(input);
  const words: Record<NonNullable<typeof badge>, PetKey> = {
    offline: 'offline',
    offline_mode: 'badge_offline_mode',
    unavailable: 'badge_unavailable',
    error: 'badge_error',
    muted: 'muted',
    privacy: 'privacy',
    unsure: 'badge_unsure',
    asking: 'badge_asking',
    mic_off: 'badge_mic_off',
    quiet_hours: 'badge_quiet_hours',
  };
  const extraWord = extra ? t(words[extra]) : null;
  const word = badge ? [t(words[badge]), extraWord].filter(Boolean).join(' · ') : null;
  const name = ['Nox', word, figure.name].filter(Boolean).join(' · ');

  const creature = (
    <span className="pet-figure" data-ready={ready} style={{ width: size, height: size }}>
      <canvas
        ref={canvasRef}
        className="pet-figure-canvas"
        style={{ width: size, height: size, filter: `grayscale(${dim}) brightness(${1 - 0.25 * dim})` }}
        aria-hidden="true"
      />
      {badge && (
        <span
          className="pet-chip pet-badge"
          data-badge={badge}
          data-extra={extra ?? undefined}
          aria-hidden="true"
        >
          <span className="pet-badge-icon">{BADGE_ICONS[badge]}</span>
          {word}
        </span>
      )}
    </span>
  );

  if (!interactive) {
    return (
      <div role="img" aria-label={name}>
        {creature}
      </div>
    );
  }
  return (
    <button type="button" className="pet-hit" aria-label={name} onClick={handleClick}>
      {creature}
    </button>
  );
}
