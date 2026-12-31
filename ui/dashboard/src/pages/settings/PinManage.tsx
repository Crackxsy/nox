/**
 * Set, change or remove the security PIN (`security.pin.set`), and the way back when it is
 * forgotten. Its own chunk with the PIN copy (`de.pin` / `en.pin`); no `<form>`, because the first
 * start renders it inside one. The PIN lives in the fields, is emptied after every attempt and is
 * never stored or logged.
 */

import { useEffect, useId, useState } from 'react';

import { errorText } from '../../../../shared/errors';
import type { Key, T } from '../../i18n';
import { type IpcClient, api } from '../../ipc';
import { parsePinConfigured } from '../../model';

const MIN_LENGTH = 6;

const REFUSALS: Record<string, Key> = {
  wrong_pin: 'pingate_wrong',
  locked: 'pingate_locked',
  too_short: 'pinmanage_short',
  too_simple: 'pinmanage_simple',
  not_saved: 'pinmanage_not_saved',
};

export interface PinManageProps {
  t: T;
  client: IpcClient | null;
  onChanged?: (client: IpcClient) => void;
  /** The first start: only a first PIN is set here. */
  setupOnly?: boolean;
  /** Whether something is typed that has not been saved. */
  onPending?: (pending: boolean) => void;
}

export default function PinManage({ t, client, onChanged, setupOnly = false, onPending }: PinManageProps) {
  const id = useId();
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [again, setAgain] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [done, setDone] = useState<Key | ''>('');

  useEffect(() => {
    if (!client) return;
    let cancelled = false;
    void api
      .pinStatus(client)
      .then((payload) => {
        if (!cancelled) setConfigured(parsePinConfigured(payload));
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(errorText(t('error_prefix'), e));
      });
    return () => {
      cancelled = true;
    };
  }, [client, t]);

  const pending = next !== '' || again !== '';
  useEffect(() => {
    onPending?.(pending);
    return () => onPending?.(false);
  }, [pending, onPending]);

  const send = async (newPin: string, message: Key) => {
    if (!client) return;
    setBusy(true);
    setError('');
    setDone('');
    try {
      await api.pinSet(client, current, newPin);
      setDone(message);
      setConfigured(newPin !== '');
      setNext('');
      setAgain('');
      onChanged?.(client);
    } catch (e) {
      const reason = (e as { details?: { reason?: unknown } }).details?.reason;
      const key = typeof reason === 'string' ? REFUSALS[reason] : undefined;
      setError(key ? t(key) : errorText(t('error_prefix'), e));
    }
    setCurrent('');
    setBusy(false);
  };

  const save = () => {
    if (busy || (configured && current === '')) return;
    setDone('');
    if (next.length < MIN_LENGTH) setError(t('pinmanage_short'));
    else if (next !== again) setError(t('pinmanage_differ'));
    else void send(next, 'pinmanage_saved');
  };

  if (configured === null) {
    return error ? (
      <p role="alert" className="alert">
        {error}
      </p>
    ) : null;
  }

  const field = (name: string, label: Key, value: string, set: (v: string) => void) => (
    <div className="field">
      <label htmlFor={`${id}-${name}`} className="label">
        {t(label)}
      </label>
      <input
        id={`${id}-${name}`}
        type="password"
        className="input"
        autoComplete="off"
        maxLength={128}
        value={value}
        readOnly={busy}
        onChange={(e) => set(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== 'Enter') return;
          e.preventDefault();
          save();
        }}
      />
    </div>
  );

  const kept = setupOnly && configured && done === '';

  return (
    <div>
      <p className="hint">{t(kept ? 'pinmanage_exists' : 'pinmanage_lede')}</p>
      {!(setupOnly && configured) && (
        <>
          {configured && field('current', 'pinmanage_current', current, setCurrent)}
          {field('new', 'pinmanage_new', next, setNext)}
          {field('again', 'pinmanage_again', again, setAgain)}
          <button
            type="button"
            className="btn"
            disabled={busy || next === '' || (configured && current === '')}
            onClick={save}
          >
            {t(configured ? 'pinmanage_change' : 'pinmanage_set')}
          </button>
        </>
      )}
      {error && (
        <p role="alert" className="alert">
          {error}
        </p>
      )}
      {done !== '' && (
        <p role="status" className="note">
          {t(done)}
        </p>
      )}
      {configured && !setupOnly && (
        <>
          <p className="hint">{t('pinmanage_remove_hint')}</p>
          <button
            type="button"
            className="btn btn--quiet"
            disabled={busy || current === ''}
            onClick={() => void send('', 'pinmanage_removed')}
          >
            {t('pinmanage_remove')}
          </button>
          <details className="more">
            <summary>{t('pinmanage_forgot')}</summary>
            <p>{t('pinmanage_forgot_body')}</p>
          </details>
        </>
      )}
    </div>
  );
}
