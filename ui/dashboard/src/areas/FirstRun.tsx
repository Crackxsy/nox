/**
 * The first start: full-screen steps - the person's name, what Nox thinks with (recognised, or a
 * local model set up on request), which voice engine speaks, the two
 * downloads (voice and speech recognition) it needs to talk and listen, each with its size and its
 * own button, how private Nox should be (Standard preselected), whether it may use the microphone,
 * what it remembers, an optional security PIN, and how to talk to Nox. Privacy
 * comes after the downloads because a strict level allows none. Every step can be skipped and everything can be
 * changed later in Einstellungen; nothing is written or fetched before a click.
 *
 * Shown on the machine Nox runs on, while no name is set, and again after a reload until it is
 * finished or put off; that is remembered in this browser (`nox.firstRun`), so it never comes back
 * uninvited.
 */

import { Suspense, lazy, useEffect, useId, useRef, useState } from 'react';

import { errorText } from '../../../shared/errors';
import { type Key, type Lang, type T, fill, optionLabel, privacyLabel, withPinCopy } from '../i18n';
import { type IpcClient, api } from '../ipc';
import { PRIVACY_MODES, parseConfigSetResult, parseEditableConfig, parseVoiceModelStatus } from '../model';
import { VoiceModelTile } from '../pages/settings/VoiceModelTile';
import { PinCancelled } from '../shell/pinCancelled';
import { usePinGate } from '../shell/pinGate';
import { StopButton } from '../shell/stop';
import { LEARN_PATH, MIC_PATH, MemoryStep, MicStep } from './FirstRunConsent';
import { TalkStep } from './FirstRunTalk';
import { ThinkStep, useThinking } from './FirstRunThinking';
import { markFirstRunDone, markFirstRunOpen } from './firstRunFlag';
import type { Heard } from './firstRunHeard';

const PinManage = lazy(() => withPinCopy(() => import('../pages/settings/PinManage')));

const PRIVACY_DESC: Record<string, Key> = {
  full: 'ux_privacy_desc_full',
  balanced: 'ux_privacy_desc_balanced',
  private: 'ux_privacy_desc_private',
  offline: 'ux_privacy_desc_offline',
};

/** The levels in which the core downloads nothing and uses no cloud model. */
const NO_DOWNLOADS: readonly string[] = ['private', 'offline'];

const STEPS = ['name', 'think', 'voice', 'download', 'privacy', 'mic', 'memory', 'pin', 'talk'] as const;

const TITLES: Record<(typeof STEPS)[number], Key> = {
  name: 'ux_first_name_title',
  think: 'first_think_title',
  voice: 'ux_first_voice_title',
  download: 'ux_first_download_title',
  privacy: 'ux_first_privacy_title',
  mic: 'first_mic_title',
  memory: 'first_mem_title',
  pin: 'first_pin_title',
  talk: 'first_talk_title',
};

/** A level without cloud and downloads leaves only fixed sentences when there is no local model. */
function ThinkingWarning({ t, client, onBack }: { t: T; client: IpcClient; onBack: () => void }) {
  const [{ local, downloading }] = useThinking(t, client);
  const none = local === 'none' || downloading;
  if (!none) return null;
  return (
    <div role="alert" className="alert">
      <p>{t('first_privacy_no_thinking')}</p>
      {downloading && <p>{t('first_privacy_stops_model')}</p>}
      <button type="button" className="link" onClick={onBack}>
        {t('first_back_think')}
      </button>
    </div>
  );
}

/** What a level without downloads would leave missing, said before it is saved. */
function DownloadWarning({ t, client, onBack }: { t: T; client: IpcClient; onBack: () => void }) {
  const [state, setState] = useState<{ missing: Key[]; running: boolean }>({ missing: [], running: false });

  useEffect(() => {
    let cancelled = false;
    const read = (request: Promise<unknown>) =>
      request.then(parseVoiceModelStatus).catch(() => null);
    void Promise.all([read(api.voiceModelStatus(client)), read(api.voiceHearingStatus(client))]).then((found) => {
      if (cancelled) return;
      const titles: Key[] = ['voicemodel_title', 'voicehearing_title'];
      setState({
        // No answer counts as missing: better one warning too many than a silent dead end.
        missing: titles.filter((_, i) => {
          const s = found[i];
          return !s || (!s.present && !s.checking && s.files > 0);
        }),
        running: found.some((s) => s?.running),
      });
    });
    return () => {
      cancelled = true;
    };
  }, [client]);

  if (state.missing.length === 0) return null;
  return (
    <div role="alert" className="alert">
      <p>{fill(t('ux_first_privacy_blocks'), state.missing.map((key) => t(key)).join(', '))}</p>
      {state.running && <p>{t('ux_first_privacy_stops_download')}</p>}
      <button type="button" className="link" onClick={onBack}>
        {t('ux_first_back_downloads')}
      </button>
    </div>
  );
}

export interface FirstRunProps {
  t: T;
  lang: Lang;
  client: IpcClient | null;
  /** The privacy level in force now: shown until one is chosen, so "Weiter" never changes it unasked. */
  currentPrivacy?: string | null;
  onDone: () => void;
  /** What Nox heard last, for the "say hello" on the final page. */
  heard?: Heard | null;
}

export default function FirstRun({ t, lang, client, currentPrivacy, onDone, heard = null }: FirstRunProps) {
  const base = useId();
  const [index, setStep] = useState(0);
  const step = STEPS[index]!;
  const [name, setName] = useState('');
  const livePrivacy = currentPrivacy && (PRIVACY_MODES as readonly string[]).includes(currentPrivacy) ? currentPrivacy : 'balanced';
  // Only an explicit choice is kept: the level in force may change elsewhere while this is open.
  const [chosen, setChosen] = useState<string | null>(null);
  // Only the level in force or a stricter one (PRIVACY_MODES runs from open to strict): relaxing
  // privacy belongs in Einstellungen, where the core can ask for the PIN and "Alles erlaubt" for
  // an explicit yes.
  const rank = (mode: string) => (PRIVACY_MODES as readonly string[]).indexOf(mode);
  const privacyModes = PRIVACY_MODES.filter((_, i) => i >= rank(livePrivacy));
  // A choice counts only while it is stricter than the level in force: a tightening that came
  // from elsewhere after it is never taken back.
  const tightens = chosen !== null && rank(chosen) > rank(livePrivacy);
  const privacy = tightens ? chosen : livePrivacy;
  const [engine, setEngine] = useState('');
  const [engines, setEngines] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [pinPending, setPinPending] = useState(false);
  // The two consent answers; null until the person gives one, and nothing is written without it.
  const [mic, setMic] = useState<boolean | null>(null);
  const [learn, setLearn] = useState<boolean | null>(null);
  const pinGate = usePinGate(t);
  const headingRef = useRef<HTMLHeadingElement | null>(null);

  useEffect(() => {
    if (!client) return;
    let cancelled = false;
    void api
      .configGet(client)
      .then((payload) => {
        const config = parseEditableConfig(payload);
        const spec = config?.schema.find((s) => s.path === 'voice.tts.engine');
        if (cancelled || !config || !spec) return;
        setEngines(spec.options);
        setEngine(String(config.values['voice.tts.engine'] ?? spec.options[0] ?? ''));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [client]);

  useEffect(() => {
    headingRef.current?.focus();
  }, [index]);

  useEffect(() => {
    markFirstRunOpen();
  }, []);

  const finish = () => {
    markFirstRunDone();
    onDone();
  };

  const last = index === STEPS.length - 1;

  /** A consent switch has to hold at once: saved but not in force counts as a failure. */
  const setSwitch = async (core: IpcClient, path: string, value: boolean) => {
    const reply = await pinGate.withPin((pin) => api.configSet(core, { [path]: value }, pin));
    const result = parseConfigSetResult(reply);
    if (!result.ok || result.restartRequired.includes(path)) throw new Error(t('first_not_applied'));
  };

  /** Saves this step's answer, then moves on; a failure stays on the step and says why. */
  const next = async (save: boolean) => {
    if (save && client) {
      setBusy(true);
      setError('');
      try {
        if (step === 'name' && name.trim()) await api.configSet(client, { 'identity.user_display_name': name.trim() });
        if (step === 'privacy' && tightens) await api.setPrivacy(client, privacy, '', false);
        if (step === 'voice' && engine) await api.configSet(client, { 'voice.tts.engine': engine });
        if (step === 'mic' && mic !== null) await setSwitch(client, MIC_PATH, mic);
        if (step === 'memory' && learn !== null) await setSwitch(client, LEARN_PATH, learn);
      } catch (e) {
        if (!(e instanceof PinCancelled)) setError(errorText(t('error_prefix'), e));
        setBusy(false);
        return;
      }
      setBusy(false);
    }
    if (last) finish();
    else setStep(index + 1);
  };

  return (
    <div className="first" role="dialog" aria-modal="true" aria-labelledby={`${base}-h`}>
      <StopButton placement="corner" />
      <div className="first-in">
        <p className="brand">
          <span className="lamp lamp--brand" aria-hidden="true" />
          {/* The product name, not translated. */}
        <span className="brand-word">Nox</span>
        </p>
        <div className="progress" aria-hidden="true">
          {STEPS.map((id, i) => (
            <span key={id} className={i <= index ? 'on' : undefined} />
          ))}
        </div>
        <p className="hint">{`${t('ux_first_step')} ${index + 1} / ${STEPS.length}`}</p>
        <h1 id={`${base}-h`} ref={headingRef} tabIndex={-1}>
          {t(TITLES[step])}
        </h1>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void next(true);
          }}
        >
          {step === 'name' && (
            <div className="field">
              <label htmlFor={`${base}-name`} className="label">
                {t('ux_first_name_label')}
              </label>
              <input
                id={`${base}-name`}
                className="input"
                autoComplete="given-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
              <p className="hint">{t('ux_first_name_hint')}</p>
            </div>
          )}
          {step === 'privacy' && (
            <fieldset className="choice">
              <legend className="sr-only">{t('ux_first_privacy_title')}</legend>
              {privacyModes.map((mode) => (
                <label key={mode} className={privacy === mode ? 'opt opt--sel' : 'opt'}>
                  <input
                    type="radio"
                    name={`${base}-privacy`}
                    value={mode}
                    checked={privacy === mode}
                    onChange={() => setChosen(mode)}
                  />
                  <span className="opt-t">
                    {privacyLabel(t, mode)}
                    {mode === 'balanced' && <span className="badge badge--soft">{t('ux_recommended')}</span>}
                  </span>
                  <span className="opt-d">{t(PRIVACY_DESC[mode]!)}</span>
                </label>
              ))}
            </fieldset>
          )}
          {step === 'voice' &&
            (engines.length > 0 ? (
              <fieldset className="choice">
                <legend className="sr-only">{t('ux_first_voice_title')}</legend>
                {engines.map((option) => (
                  <label key={option} className={engine === option ? 'opt opt--sel' : 'opt'}>
                    <input
                      type="radio"
                      name={`${base}-voice`}
                      value={option}
                      checked={engine === option}
                      onChange={() => setEngine(option)}
                    />
                    <span className="opt-t">{optionLabel(t, 'voice.tts.engine', option)}</span>
                  </label>
                ))}
              </fieldset>
            ) : (
              <p className="muted">{t('ux_first_voice_unknown')}</p>
            ))}
          {step === 'privacy' && client && NO_DOWNLOADS.includes(privacy) && (
            <div key={privacy}>
              <ThinkingWarning t={t} client={client} onBack={() => setStep(STEPS.indexOf('think'))} />
              <DownloadWarning t={t} client={client} onBack={() => setStep(STEPS.indexOf('download'))} />
            </div>
          )}
          {step === 'think' && (
            <ThinkStep t={t} lang={lang} client={client} cloudBlocked={NO_DOWNLOADS.includes(livePrivacy)} />
          )}
          {step === 'mic' && <MicStep t={t} client={client} name={`${base}-mic`} choice={mic} onChoose={setMic} />}
          {step === 'memory' && <MemoryStep t={t} client={client} choice={learn} onChoose={setLearn} />}
          {step === 'pin' && (
            <Suspense fallback={null}>
              <PinManage t={t} client={client} setupOnly onPending={setPinPending} />
            </Suspense>
          )}
          {step === 'pin' && pinPending && <p className="hint">{t('first_pin_unsaved')}</p>}
          {step === 'talk' && <TalkStep t={t} lang={lang} client={client} heard={heard} />}
          {step === 'download' && (
            <>
              <p className="hint">{t('ux_first_download_hint')}</p>
              <VoiceModelTile t={t} lang={lang} client={client} />
              <VoiceModelTile kind="hearing" t={t} lang={lang} client={client} />
            </>
          )}
          <p className="hint">{t('ux_first_later')}</p>
          {error && (
            <p role="alert" className="alert">
              {error}
            </p>
          )}
          <div className="btns first-btns">
            <button
              type="submit"
              className="btn btn--primary"
              disabled={busy || !client || (step === 'pin' && pinPending) || (step === 'mic' && mic === null)}
            >
              {last ? t('ux_first_done') : t('ux_first_next')}
            </button>
            <button type="button" className="btn btn--plain" disabled={busy} onClick={() => void next(false)}>
              {t('ux_first_skip')}
            </button>
            <button type="button" className="btn btn--plain" disabled={busy} onClick={finish}>
              {t('ux_first_skip_all')}
            </button>
          </div>
        </form>
        {pinGate.dialog}
      </div>
    </div>
  );
}
