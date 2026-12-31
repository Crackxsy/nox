/**
 * The first start's two consent steps: may Nox use the microphone (yes or no, neither chosen
 * beforehand), and what Nox remembers - what, for how long, where to delete it - with the learning
 * switch. Each step reads how things stand now, so an earlier installation sees its own values.
 */

import { useEffect, useState } from 'react';

import { type Key, type T, fill } from '../i18n';
import { type IpcClient, api } from '../ipc';
import { parseEditableConfig } from '../model';

export const MIC_PATH = 'privacy.capture.microphone';
export const LEARN_PATH = 'memory.capture_enabled';

/** The settings in force: undefined while they are read, null when they cannot be. */
function useValues(client: IpcClient | null): Record<string, unknown> | null | undefined {
  const [values, setValues] = useState<Record<string, unknown> | null>();
  useEffect(() => {
    if (!client) return;
    let cancelled = false;
    void api
      .configGet(client)
      .then((payload) => parseEditableConfig(payload)?.values ?? null)
      .catch(() => null)
      .then((read) => {
        if (!cancelled) setValues(read);
      });
    return () => {
      cancelled = true;
    };
  }, [client]);
  return values;
}

interface StepProps {
  t: T;
  client: IpcClient | null;
  /** The answer given on this page; null while there is none. */
  choice: boolean | null;
  onChoose: (value: boolean) => void;
}

const ANSWERS: readonly { value: boolean; title: Key; description: Key }[] = [
  { value: true, title: 'first_mic_yes', description: 'first_mic_yes_desc' },
  { value: false, title: 'first_mic_no', description: 'first_mic_no_desc' },
];

export function MicStep({ t, client, name, choice, onChoose }: StepProps & { name: string }) {
  const now = useValues(client)?.[MIC_PATH];
  return (
    <>
      <p>{t('first_mic_lede')}</p>
      {typeof now === 'boolean' && <p className="hint">{t(now ? 'first_mic_now_on' : 'first_mic_now_off')}</p>}
      <fieldset className="choice">
        <legend className="sr-only">{t('first_mic_title')}</legend>
        {ANSWERS.map(({ value, title, description }) => (
          <label key={title} className={choice === value ? 'opt opt--sel' : 'opt'}>
            <input type="radio" name={name} checked={choice === value} onChange={() => onChoose(value)} />
            <span className="opt-t">{t(title)}</span>
            <span className="opt-d">{t(description)}</span>
          </label>
        ))}
      </fieldset>
      {choice === null && <p className="hint">{t('first_mic_pick')}</p>}
      <p className="hint">{t('first_mic_change')}</p>
    </>
  );
}

/** How long the text of a conversation is kept, in words. */
function kept(t: T, days: unknown): string {
  if (days === null) return t('first_mem_keep_forever');
  if (days === 0) return t('first_mem_keep_none');
  if (days === 1) return t('first_mem_keep_day');
  return typeof days === 'number' ? fill(t('first_mem_keep_days'), days) : '';
}

export function MemoryStep({ t, client, choice, onChoose }: StepProps) {
  const values = useValues(client);
  const now = values?.[LEARN_PATH];
  return (
    <>
      <h2 className="sec-title">{t('first_mem_talk_title')}</h2>
      <p>
        {t('first_mem_talk')} {kept(t, values?.['privacy.retention.raw_transcripts_days'])}
      </p>
      <p className="hint">{t('first_mem_talk_where')}</p>
      <h2 className="sec-title">{t('first_mem_facts_title')}</h2>
      <p>{t('first_mem_facts')}</p>
      <p className="hint">{t('first_mem_facts_where')}</p>
      <p className="hint">{t('first_mem_cloud')}</p>
      <p className="hint">{t('first_mem_backup')}</p>
      {typeof now === 'boolean' ? (
        <div className="choice">
          <label className={(choice ?? now) ? 'opt opt--sel' : 'opt'}>
            <input
              type="checkbox"
              checked={choice ?? now}
              aria-labelledby="first-learn-t"
              aria-describedby="first-learn-d"
              onChange={(e) => onChoose(e.target.checked)}
            />
            <span id="first-learn-t" className="opt-t">
              {t('setting_memory_capture_enabled')}
            </span>
            <span id="first-learn-d" className="opt-d">
              {t('first_mem_switch_desc')}
            </span>
          </label>
        </div>
      ) : (
        values !== undefined && <p className="alert">{t('first_mem_unknown')}</p>
      )}
    </>
  );
}
