import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { AiVoiceLabel } from './AiVoiceLabel';
import { CaptureIndicator } from './CaptureIndicator';
import { getFigure } from './figure/registry';
import type { FigurePet as FigurePetView } from './FigurePet';
import {
  type ConnStatus,
  type Envelope,
  type IpcClient,
  type PetRole,
  createPetClient,
  forThisPet,
  petVariantChanged,
  variantFromStateReply,
} from './ipc';
import { fpsCeiling, useFrameBudget } from './frameBudget';
import { Pet } from './Pet';
import {
  INITIAL_STATE,
  type PetState,
  aiVoiceLabelFromSnapshot,
  captureFromSnapshot,
  privateSessionFromSnapshot,
  restFromSnapshot,
  deriveAnim,
  reduceEvent,
  stillState,
  toInput,
} from './petState';
import type { LoadedRelief } from './relief/reliefFile';
import type { ReliefPet as ReliefPetView } from './ReliefPet';
import { type LoadedRig, type RigRenderer, loadRig } from './rig';
import { RiggedPet } from './RiggedPet';
import { SpritePet, loadImageElement } from './SpritePet';
import { Subtitle } from './Subtitle';
import { captionSuppressed } from './captionLogic';
import { type Lang, petTranslator } from './strings';
import { useThemeMode } from './theme';
import { getVariant } from './variants';
import {
  type LoadedSprite,
  loadSprite,
  reasonOf,
  spriteBaseUrl,
  spriteExpressionFor,
  spriteVariantId,
} from './variants/sprite';

/** How long the relief renderer may take to load before the older rig is used instead. */
export const RELIEF_LOAD_TIMEOUT_MS = 5000;

export interface AppProps {
  token: string | null;
  /** Which IPC role the token is for: `overlay` when OBS loaded the page with `#overlay=`. */
  ipcRole?: PetRole;
  /** One language per window; chosen once in `main.tsx` and reflected on `<html lang>`. */
  lang: Lang;
  /** OBS browser-source mode: no interaction, no capture indicator, transparent. */
  overlay: boolean;
  /** Creature concept, from `?variant=`; falls back to `neutral` for unknown/missing ids.
   * `sprite:<id>` selects a sprite set instead of a procedural variant (#19). */
  variantId: string | null;
  /** Dev-only still-frame override (`?still=1`): renders one frame with no WebSocket, used by
   * `scripts/render_variants.py` to screenshot each variant/expression combination headlessly. */
  still: boolean;
  /** Dev-only motion preview (`?animate=1`): the `?still=1` state presets with the loop running,
   * so `scripts/render_rig.py` can screenshot a rig in motion without a core behind it. */
  animate: boolean;
  /** `?expression=` for still mode: one of petState.ts STILL_EXPRESSIONS, else falls back to `normal`. */
  stillExpression: string | null;
  /** `?size=` canvas size override in px, for exact-size screenshots (default 260). */
  size?: number;
  /** Dev-only (`?animate=1&tour=a,b,c`): step through preview states; `feed` gives a treat. */
  tour?: readonly string[] | null;
  tourEveryMs?: number;
  /** Dev-only (`?renderer=rig`): keep the older rig renderer even for a relief creature. */
  forceRig?: boolean;
  /** `?device=<id>`: the pet of one paired node (its overlay relay) - it follows that node's
   * speech, not the core's. */
  device?: string | null;
}

export function App({
  token,
  ipcRole = 'pet',
  lang,
  overlay,
  variantId,
  still,
  animate,
  stillExpression,
  size,
  tour = null,
  tourEveryMs = 3500,
  forceRig = false,
  device = null,
}: AppProps) {
  const t = useMemo(() => petTranslator(lang), [lang]);
  // The variant is state, not just a prop: `config.set pet.variant` swaps it live, without a page
  // reload (#24). `variantId` is only the value the shell put in the URL at load time.
  const [activeVariant, setActiveVariant] = useState<string | null>(variantId);
  // A new URL value wins over a live swap. Adjusted while rendering, not in an effect, so the
  // stale variant is never painted for a frame (react.dev: "adjusting state when a prop changes").
  const [urlVariant, setUrlVariant] = useState<string | null>(variantId);
  if (urlVariant !== variantId) {
    setUrlVariant(variantId);
    setActiveVariant(variantId);
  }

  // What the loaders below last delivered. A procedural variant uses neither, so for it they are
  // ignored here rather than cleared from an effect; switching between two sprite variants keeps
  // the previous creature on screen until the next one has loaded.
  const [loadedSprite, setSprite] = useState<LoadedSprite | null>(null);
  const [loadedRig, setRig] = useState<LoadedRig | null>(null);
  // The relief renderer is its own chunk, fetched only for a variant that switches it on, so the
  // creatures still on the older rig do not pay for it.
  const [loadedRelief, setRelief] = useState<{ data: LoadedRelief; View: typeof ReliefPetView } | null>(null);
  // The relief renderer could not run here (no WebGL2, context lost): use the older rig for good.
  const [reliefFailed, setReliefFailed] = useState(false);
  // A variant whose relief assets would not load: that one stays on the older rig.
  const [reliefBroken, setReliefBroken] = useState<string | null>(null);
  // A creature without relief does not keep the previous creature's relief (and its textures)
  // alive. Adjusted while rendering, like the variant above, not from an effect.
  if (
    loadedRelief &&
    loadedRig &&
    (!loadedRig.definition.relief?.enabled || loadedRelief.data.definition.id !== loadedRig.definition.id)
  ) {
    setRelief(null);
  }
  const spriteId = spriteVariantId(activeVariant);
  const sprite = spriteId === null ? null : loadedSprite;
  const rig = spriteId === null ? null : loadedRig;
  const reliefUsable = !!rig && !reliefFailed && !forceRig && reliefBroken !== rig.definition.id;
  const relief =
    reliefUsable && loadedRelief?.data.definition.id === rig?.definition.id ? loadedRelief : null;
  // Switched on but still loading: show nothing rather than the older rig for a moment and then a
  // visibly different creature.
  const reliefPending = reliefUsable && !!rig?.definition.relief?.enabled && !relief;
  // A 3D figure: its renderer (three.js) is its own chunk. Whatever keeps it from showing - no
  // WebGL2, a model that will not load - leaves the 2D pet.
  const figure = getFigure(activeVariant);
  const [figureView, setFigureView] = useState<{ View: typeof FigurePetView } | null>(null);
  const [figureBroken, setFigureBroken] = useState<string | null>(null);
  // Choosing another creature gives the figure a fresh chance next time.
  if (figureBroken !== null && figureBroken !== activeVariant) setFigureBroken(null);
  const figureUsable = figure !== null && figureBroken !== figure.id;
  const variant = useMemo(() => getVariant(activeVariant), [activeVariant]);
  const theme = useThemeMode();
  const [state, setState] = useState<PetState>(() =>
    still || animate ? stillState(stillExpression) : INITIAL_STATE,
  );
  const [status, setStatus] = useState<ConnStatus>(still || animate ? 'online' : 'offline');
  const [statusDetail, setStatusDetail] = useState<string | undefined>(undefined);
  const clientRef = useRef<IpcClient | null>(null);

  // `settings.changed` carries paths only, never values (Event Model), so the new variant has to be
  // read back. The pet role may call `state.get`; if the core does not expose `pet.variant` there
  // the swap does not happen here and the shell's page reload (shell/app.py) is what applies it.
  const onEvent = useCallback((env: Envelope) => {
    if (!forThisPet(env, device)) return;
    setState((s) => reduceEvent(s, env.name, env.payload));
    if (!petVariantChanged(env)) return;
    const client = clientRef.current;
    if (!client || client.status !== 'online') return;
    client
      .request('state.get', { path: 'pet.variant' })
      .then((reply) => {
        const next = variantFromStateReply(reply);
        if (next) setActiveVariant(next);
        else console.info('pet.variant_not_readable', 'waiting for the shell to reload the page');
      })
      .catch((err: unknown) => console.info('pet.variant_read_failed', reasonOf(err)));
  }, [device]);

  useEffect(() => {
    if (still || animate || !token) return;
    let cancelled = false;
    createPetClient(
      token,
      {
        onEvent,
        onStatus: (s, detail) => {
          setStatus(s);
          setStatusDetail(detail);
          setState((prev) => ({ ...prev, connected: s === 'online' }));
        },
      },
      ipcRole,
    ).then((c) => {
      if (cancelled) c.close();
      else clientRef.current = c;
    });
    return () => {
      cancelled = true;
      clientRef.current?.close();
      clientRef.current = null;
    };
  }, [token, ipcRole, still, animate, onEvent]);

  // Dev preview tour: one state after another on a timer, so transitions can be recorded.
  useEffect(() => {
    if (!animate || !tour || tour.length === 0) return;
    let step = 0;
    const apply = (name: string): void =>
      setState((s) =>
        name === 'feed' ? { ...s, feeds: s.feeds + 1 } : { ...stillState(name), feeds: s.feeds },
      );
    apply(tour[0]);
    const timer = window.setInterval(() => {
      step = (step + 1) % tour.length;
      apply(tour[step]);
    }, tourEveryMs);
    return () => window.clearInterval(timer);
  }, [animate, tour, tourEveryMs]);

  // The overlay's AI-voice label is set once at core start, before OBS usually connects, so the
  // overlay reads it from its public state snapshot on every (re)connect; later changes arrive as
  // `state.changed`. The desktop pet never shows it and does not ask.
  useEffect(() => {
    if (!overlay || status !== 'online') return;
    const client = clientRef.current;
    if (!client) return;
    let cancelled = false;
    client
      .request('state.get', {})
      .then((reply) => {
        const label = aiVoiceLabelFromSnapshot(reply);
        if (!cancelled && label !== null) setState((s) => ({ ...s, aiVoiceLabel: label }));
      })
      .catch((err: unknown) => console.info('pet.ai_voice_label_unread', reasonOf(err)));
    return () => {
      cancelled = true;
    };
  }, [overlay, status]);

  // The desktop pet reads private mode on every (re)connect, so the indicator is right even when
  // the switch happened while this page was not connected.
  useEffect(() => {
    if (overlay || status !== 'online') return;
    const client = clientRef.current;
    if (!client) return;
    let cancelled = false;
    client
      .request('state.get', {})
      .then((reply) => {
        const on = privateSessionFromSnapshot(reply);
        const rest = restFromSnapshot(reply);
        const capture = captureFromSnapshot(reply);
        if (cancelled) return;
        if (on !== null) setState((s) => ({ ...s, privateSession: on }));
        if (rest !== null) setState((s) => ({ ...s, ...rest }));
        if (capture !== null) setState((s) => ({ ...s, capture }));
      })
      .catch((err: unknown) => console.info('pet.private_session_unread', reasonOf(err)));
    return () => {
      cancelled = true;
    };
  }, [overlay, status]);

  // Sprite variants (#19): fetch + validate + preload the whole set before showing anything. Any
  // failure logs a reason and leaves `sprite` null, which renders the procedural variant instead.
  useEffect(() => {
    if (spriteId === null) return;
    let cancelled = false;
    loadSprite(spriteId, {
      base: import.meta.env.BASE_URL,
      fetchJson: async (url) => {
        const res = await fetch(url, { cache: 'no-store' });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      },
      loadImage: loadImageElement,
    })
      .then((loaded) => {
        if (!cancelled) setSprite(loaded);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        console.warn('pet.sprite_fallback', { variant: activeVariant, reason: reasonOf(err) });
        setSprite(null);
      });
    return () => {
      cancelled = true;
    };
  }, [spriteId, activeVariant]);

  // Deformation rig (`rig.json`). Strictly an upgrade on top of the sprite set: a variant without
  // one, or with one that will not load, keeps the sprite renderer and its static frames, and the
  // reason is logged rather than swallowed.
  useEffect(() => {
    if (spriteId === null) return;
    let cancelled = false;
    loadRig(spriteId, {
      variantBase: spriteBaseUrl(import.meta.env.BASE_URL, spriteId),
      fetchJson: async (url) => {
        const res = await fetch(url, { cache: 'no-store' });
        if (res.status === 404) return null;
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      },
      loadImage: loadImageElement,
    })
      .then((loaded) => {
        if (!cancelled) setRig(loaded);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        console.warn('pet.rig_fallback', { variant: activeVariant, reason: reasonOf(err) });
        setRig(null);
      });
    return () => {
      cancelled = true;
    };
  }, [spriteId, activeVariant]);

  // Relief (2.5D) renderer: only for a variant whose `rig.json` switches it on. Any failure keeps
  // the older rig renderer, which is already loaded, and says why.
  const reliefFlag = loadedRig?.definition.relief ?? null;
  const reliefRigId = loadedRig?.definition.id ?? null;
  useEffect(() => {
    if (!reliefFlag?.enabled || reliefRigId === null) return;
    let cancelled = false;
    // A request that never answers must not leave the pet invisible (OBS included): after
    // RELIEF_LOAD_TIMEOUT_MS the load is abandoned and the older rig takes over.
    const abort = new AbortController();
    const timer = window.setTimeout(
      () => abort.abort(new Error(`relief load timed out after ${RELIEF_LOAD_TIMEOUT_MS} ms`)),
      RELIEF_LOAD_TIMEOUT_MS,
    );
    const aborted = new Promise<never>((_, reject) => {
      abort.signal.addEventListener('abort', () => reject(abort.signal.reason), { once: true });
    });
    const load = Promise.all([import('./relief/reliefFile'), import('./ReliefPet')]).then(
      async ([file, view]) => {
        const data = await file.loadRelief(reliefRigId, {
          variantBase: spriteBaseUrl(import.meta.env.BASE_URL, reliefRigId),
          dir: reliefFlag.dir,
          fetchJson: async (url) => {
            const res = await fetch(url, { cache: 'no-store', signal: abort.signal });
            if (res.status === 404) return null;
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            return res.json();
          },
          loadImage: loadImageElement,
        });
        return { data, View: view.ReliefPet };
      },
    );
    Promise.race([load, aborted])
      .then((loaded) => {
        if (!cancelled) setRelief(loaded);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        console.warn('pet.relief_fallback', { variant: reliefRigId, reason: reasonOf(err) });
        setRelief(null);
        setReliefBroken(reliefRigId);
      })
      .finally(() => window.clearTimeout(timer));
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      abort.abort(new Error('relief load cancelled'));
    };
  }, [reliefFlag, reliefRigId]);

  const figureId = figure?.id ?? null;
  useEffect(() => {
    if (figureId === null) return;
    let cancelled = false;
    import('./FigurePet')
      .then((module) => {
        if (!cancelled) setFigureView({ View: module.FigurePet });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        console.warn('pet.figure_fallback', { variant: figureId, reason: reasonOf(err) });
        setFigureBroken(figureId);
      });
    return () => {
      cancelled = true;
    };
  }, [figureId]);

  const onFigureUnavailable = useCallback(
    (reason: string) => {
      console.warn('pet.figure_fallback', { variant: figureId, reason });
      setFigureBroken(figureId);
    },
    [figureId],
  );

  const onReliefUnavailable = useCallback((reason: string) => {
    console.warn('pet.relief_unavailable', reason);
    setReliefFailed(true);
  }, []);

  // A rig running on Canvas 2D is a working pet with a coarser mesh, not a failure — but it is a
  // downgrade, and the reason for it belongs in the log rather than nowhere.
  const onRigBackend = useCallback((backend: RigRenderer['backend'], reason: string | null) => {
    if (reason) console.info('pet.rig_backend', backend, reason);
  }, []);

  // The shell says whether a game is running; the pet then draws at `pet.fps_in_game`.
  const budget = useFrameBudget();
  const frameCeiling = fpsCeiling(budget);
  // A caption is for the user's own desktop pet, when nothing asks for quiet (`captionSuppressed`).
  const subtitleSuppressed = captionSuppressed({
    overlay,
    preview: still || animate,
    gameActive: budget.gameActive,
    connected: state.connected,
    muted: state.muted,
    privateSession: state.privateSession,
    privacyMode: state.privacyMode,
  });
  const input = useMemo(() => ({ ...toInput(state), fpsCeiling: frameCeiling }), [state, frameCeiling]);
  const params = useMemo(() => {
    const derived = deriveAnim(input, {
      hue: variant.palette.bodyHue,
      sat: variant.palette.bodySat,
      // #25: the window is transparent, so the creature sits on whatever the active theme paints
      // behind it. Each variant ships a lightness tuned for each case; pick the matching one.
      light: theme === 'dark' ? variant.palette.bodyLightOnDark : variant.palette.bodyLightOnLight,
    });
    // A still frame is by definition paused: `render_variants.py` wants one frame, not a loop.
    return still ? { ...derived, paused: true } : derived;
  }, [input, variant, theme, still]);

  const onSpeakingDecay = useCallback((level: number) => {
    setState((s) => (s.speakingLevel === level ? s : { ...s, speakingLevel: level }));
  }, []);

  const onInteract = useCallback((type: 'click' | 'feed', x: number, y: number) => {
    const c = clientRef.current;
    if (!c || c.status !== 'online') return;
    c.request('pet.interact', { type, x, y }).catch(() => {
      /* permission/unavailable errors are the core's decision; nothing to fake here */
    });
  }, []);

  return (
    <div className="pet-root">
      {figure && figureUsable ? (
        figureView && (
          <figureView.View
            figure={figure}
            baseUrl={import.meta.env.BASE_URL}
            input={input}
            params={params}
            interactive={!overlay && !still}
            onInteract={onInteract}
            t={t}
            size={size}
            still={still}
            preview={still || animate}
            onUnavailable={onFigureUnavailable}
          />
        )
      ) : sprite && reliefPending ? null : sprite && rig && relief ? (
        <relief.View
          relief={relief.data}
          rig={rig}
          input={input}
          params={params}
          expression={spriteExpressionFor(input)}
          interactive={!overlay && !still}
          onInteract={onInteract}
          size={size}
          still={still}
          preview={still || animate}
          petLabel={sprite.manifest.name}
          onUnavailable={onReliefUnavailable}
        />
      ) : sprite && rig ? (
        <RiggedPet
          rig={rig}
          input={input}
          params={params}
          expression={spriteExpressionFor(input)}
          interactive={!overlay && !still}
          onInteract={onInteract}
          size={size}
          still={still}
          preview={still || animate}
          petLabel={sprite.manifest.name}
          onBackend={onRigBackend}
        />
      ) : sprite ? (
        <SpritePet
          sprite={sprite}
          expression={spriteExpressionFor(input)}
          params={params}
          interactive={!overlay && !still}
          onInteract={onInteract}
          size={size}
          still={still}
          petLabel={sprite.manifest.name}
        />
      ) : (
        <Pet
          params={params}
          speakingLevel={state.speakingLevel}
          onSpeakingDecay={onSpeakingDecay}
          interactive={!overlay && !still}
          onInteract={onInteract}
          variant={variant}
          size={size}
          theme={theme}
          label={variant.name}
        />
      )}
      <AiVoiceLabel label={state.aiVoiceLabel} overlay={overlay && !still} />
      <Subtitle subtitle={state.subtitle} suppressed={subtitleSuppressed} />
      {overlay && !still && !animate && token && !state.connected && (
        <span className="pet-overlay-offline" role="status" data-testid="overlay-offline">
          {t('offline')}
        </span>
      )}
      {!overlay && !still && (
        <CaptureIndicator
          t={t}
          capture={state.capture}
          connected={state.connected}
          privacyMode={state.privacyMode}
          privateSession={state.privateSession}
          muted={state.muted}
        />
      )}
      {!overlay && !still && !token && (
        <p role="alert" className="pet-chip pet-note">
          {t('no_token')}
        </p>
      )}
      {!overlay && !still && status === 'auth_failed' && (
        <p role="alert" className="pet-chip pet-note">
          {t('auth_denied')}
          {statusDetail ? `: ${statusDetail}` : ''}
        </p>
      )}
    </div>
  );
}
