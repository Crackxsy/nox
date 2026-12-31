/**
 * The first start's last page: how to talk to Nox. The key is the configured one, and every
 * reason it would not work yet is said - microphone off or failing, voice not running, files
 * missing or only used after a restart. The global key belongs to the Windows desktop shell.
 */

import { useEffect, useState } from 'react';

import { showCombo } from '../combo';
import { type Key, type Lang, type T, fill } from '../i18n';
import { type IpcClient, api } from '../ipc';
import { parseEditableConfig, parseHealthReport, parseVoiceModelStatus } from '../model';
import type { Heard } from './firstRunHeard';

interface Facts {
  key: string;
  wake: boolean;
  micOff: boolean;
  trouble: Key | null;
  missing: Key[];
  restart: boolean;
}

async function readFacts(client: IpcClient): Promise<Facts> {
  const quiet = (request: Promise<unknown>) => request.catch(() => null);
  const [rawConfig, rawHealth, ...rawModels] = await Promise.all([
    quiet(api.configGet(client)),
    quiet(api.healthGet(client)),
    quiet(api.voiceModelStatus(client)),
    quiet(api.voiceHearingStatus(client)),
  ]);
  const values = parseEditableConfig(rawConfig)?.values ?? {};
  const voice = parseHealthReport(rawHealth)?.components.find((c) => c.component === 'voice');
  const models = rawModels.map((raw) => (raw === null ? null : parseVoiceModelStatus(raw)));
  const titles: Key[] = ['voicemodel_title', 'voicehearing_title'];
  return {
    key: String(values['voice.stt.push_to_talk_hotkey'] ?? ''),
    wake: values['voice.stt.listening_mode'] === 'continuous',
    micOff: values['privacy.capture.microphone'] === false,
    trouble:
      voice?.status === 'unavailable'
        ? 'first_talk_voice_down'
        : voice?.reason.startsWith('mic_')
          ? 'first_talk_mic_trouble'
          : null,
    missing: titles.filter((_, i) => {
      const s = models[i];
      return s && !s.present && !s.checking && s.files > 0;
    }),
    restart: models.some((s) => s?.restartRequired),
  };
}

/** "Say hello": what arrived, and what to check when nothing does. */
function Probe({ t, heard }: { t: T; heard: Heard | null }) {
  let lines: string[];
  if (!heard) lines = [t('first_probe_waiting')];
  else if (heard.kind === 'listening') lines = [t('first_probe_listening')];
  else if (heard.kind === 'unclear') lines = [t('first_probe_unclear')];
  else {
    lines = [
      fill(t('first_probe_heard'), heard.text),
      t(heard.addressed ? 'first_probe_answer' : 'first_probe_not_addressed'),
    ];
  }
  return (
    <div role="status" data-testid="first-talk-probe">
      {lines.map((line) => (
        <p key={line}>{line}</p>
      ))}
    </div>
  );
}

export function TalkStep({
  t,
  lang,
  client,
  heard = null,
}: {
  t: T;
  lang: Lang;
  client: IpcClient | null;
  heard?: Heard | null;
}) {
  const [facts, setFacts] = useState<Facts | null>(null);

  useEffect(() => {
    if (!client) return;
    let cancelled = false;
    void readFacts(client).then((read) => {
      if (!cancelled) setFacts(read);
    });
    return () => {
      cancelled = true;
    };
  }, [client]);

  if (!facts) return null;
  const windows = /Windows/.test(navigator.userAgent);
  return (
    <>
      {!windows ? (
        <p>{t('first_talk_no_hotkey')}</p>
      ) : facts.micOff ? (
        <p>{t('first_talk_mic_off')}</p>
      ) : facts.key ? (
        <>
          <p>{fill(t('first_talk_hold'), showCombo(facts.key, lang))}</p>
          <p className="hint">{t(facts.wake ? 'first_talk_wake' : 'first_talk_closed')}</p>
        </>
      ) : (
        <p>{t('first_talk_no_key')}</p>
      )}
      {facts.missing.length > 0 ? (
        <p className="alert">{fill(t('first_talk_pending'), facts.missing.map((key) => t(key)).join(', '))}</p>
      ) : (
        facts.restart && <p className="alert">{t('first_talk_restart')}</p>
      )}
      {facts.trouble && <p className="alert">{t(facts.trouble)}</p>}
      {/* Only when a spoken sentence can arrive at all. */}
      {!facts.micOff && !facts.restart && facts.missing.length === 0 && <Probe t={t} heard={heard} />}
      <p>{t('first_talk_type')}</p>
    </>
  );
}
