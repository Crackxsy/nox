/**
 * Verlauf und Sicherungen löschen: the two things on this computer only Nox can tidy up.
 *
 * Neither can be undone, so each takes the security PIN and a second click that says what goes.
 * The PIN lives in state until that click, is sent once and is cleared whatever the outcome.
 */

import { useCallback, useEffect, useState } from 'react';

import { errorText } from '../../../../shared/errors';
import { formatTimestamp } from '../../../../shared/format';
import { isRecord, str } from '../../../../shared/guards';
import { type Key, type Lang, type T, fill } from '../../i18n';
import { type IpcClient, IpcError } from '../../ipc';
import { Tile } from '../../ui';

export interface DataStatus {
  backups: number;
  newest: string;
  automatic: boolean;
  held: boolean;
  pinSet: boolean;
}

export function parseDataStatus(payload: unknown): DataStatus | null {
  if (!isRecord(payload) || typeof payload.backups !== 'number') return null;
  return {
    backups: payload.backups,
    newest: str(payload.newest),
    automatic: payload.automatic === true,
    held: payload.held === true,
    pinSet: payload.pin_set === true,
  };
}

const REFUSALS: Readonly<Record<string, Key>> = {
  wrong_pin: 'data_err_wrong_pin',
  locked: 'data_err_locked',
  not_in_store: 'data_err_not_in_store',
  no_pin: 'data_need_pin',
  held: 'data_held',
  audit_broken: 'data_err_audit',
  not_deleted: 'data_err_not_deleted',
  not_saved: 'data_err_not_saved',
};

type Action = 'backups' | 'history';

export interface DataTileProps {
  t: T;
  lang: Lang;
  client: IpcClient | null;
  /** Whether the core has a security PIN; without one nothing here can be deleted. */
  pinConfigured: boolean;
}

export function DataTile({ t, lang, client, pinConfigured }: DataTileProps) {
  const [status, setStatus] = useState<DataStatus | null>(null);
  const [pin, setPin] = useState('');
  const [withBackups, setWithBackups] = useState(false);
  const [asking, setAsking] = useState<Action | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState<Key | ''>('');

  const load = useCallback(async () => {
    if (!client) return;
    try {
      setStatus(parseDataStatus(await client.request('data.status', {})));
    } catch (e) {
      setError(errorText(t('error_prefix'), e));
    }
  }, [client, t]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- load() sets state only after awaiting the core
    void load();
  }, [load]);

  const hasPin = pinConfigured || status?.pinSet === true;
  const held = status?.held === true;
  const ready = client !== null && hasPin && pin !== '' && !busy;

  const ask = (action: Action) => {
    setAsking(action);
    setError('');
    setNotice('');
  };

  const run = async (action: Action) => {
    if (!client || busy) return;
    const sentPin = pin;
    const backups = withBackups && !held;
    setBusy(true);
    try {
      if (action === 'backups') {
        await client.request('data.backups.delete', { pin: sentPin });
        setNotice('data_done_backups');
      } else {
        await client.request('data.history.delete', { pin: sentPin, backups });
        setNotice('data_done_history');
      }
    } catch (e) {
      const reason = e instanceof IpcError ? str(e.details.reason) : '';
      const key = REFUSALS[reason];
      setError(key ? t(key) : errorText(t('error_prefix'), e));
      // The history is gone by the time its copies are deleted.
      if (action === 'history' && reason === 'not_deleted') setNotice('data_done_history');
    } finally {
      setPin('');
      setAsking(null);
      setBusy(false);
      await load();
    }
  };

  const kept =
    status === null
      ? t('data_loading')
      : status.backups === 0
        ? t('data_backups_none')
        : fill(
            t(status.backups === 1 ? 'data_backups_one' : 'data_backups_many'),
            status.backups,
            formatTimestamp(status.newest, lang),
          );

  return (
    <Tile id="data-delete" title={t('data_title')} lede={t('data_hint')}>
      <p className="muted">
        {kept}
        {status?.automatic && status.backups > 0 ? ` ${t('data_backups_auto')}` : ''}
      </p>
      {held && <p className="note">{t('data_held')}</p>}
      {status !== null && !hasPin && <p className="note">{t('data_need_pin')}</p>}

      {hasPin && (
        <div className="field field--spaced">
          <label htmlFor="data-pin" className="label">
            {t('data_pin')}
          </label>
          <input
            id="data-pin"
            type="password"
            className="input"
            autoComplete="off"
            disabled={client === null || busy}
            value={pin}
            onChange={(e) => {
              setPin(e.target.value);
              setError('');
            }}
          />
        </div>
      )}
      <label className="choice-label">
        <input
          type="checkbox"
          checked={withBackups && !held}
          disabled={client === null || busy || held}
          onChange={(e) => {
            setWithBackups(e.target.checked);
            setAsking(null);
          }}
        />
        <span>{t('data_with_backups')}</span>
      </label>
      <p className="hint">{t('data_with_backups_hint')}</p>

      {asking === null ? (
        <div className="tile-actions">
          <button type="button" className="btn btn--quiet" disabled={!ready || held} onClick={() => ask('backups')}>
            {t('data_delete_backups')}
          </button>
          <button type="button" className="btn btn--quiet" disabled={!ready} onClick={() => ask('history')}>
            {t('data_delete_history')}
          </button>
        </div>
      ) : (
        <div role="group" aria-labelledby="data-confirm-text">
          <p id="data-confirm-text" className="setting-error">
            {t(asking === 'backups' ? 'data_confirm_backups' : 'data_confirm_history')}
            {asking === 'history' && withBackups && !held ? ` ${t('data_confirm_backups')}` : ''}
          </p>
          <div className="tile-actions">
            <button type="button" className="btn" disabled={!ready} onClick={() => void run(asking)}>
              {busy ? t('data_working') : t('data_confirm')}
            </button>
            <button type="button" className="btn btn--plain" disabled={busy} onClick={() => setAsking(null)}>
              {t('data_cancel')}
            </button>
          </div>
        </div>
      )}
      {error && (
        <p role="alert" className="alert">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="ok-note">
          {t(notice)}
        </p>
      )}
    </Tile>
  );
}
