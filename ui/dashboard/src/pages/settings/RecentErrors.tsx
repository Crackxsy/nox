/**
 * The last errors of every Nox process, which survive a restart: time, module, event and the kind
 * of exception. Codes only, asked for on click.
 */

import { useState } from 'react';

import { formatTimestamp } from '../../../../shared/format';
import { useIpcAction } from '../../hooks';
import type { Lang, T } from '../../i18n';
import { type IpcClient, api } from '../../ipc';
import { type ErrorEntry, parseErrors } from '../../model/health';

export function RecentErrors({ t, lang, client }: { t: T; lang: Lang; client: IpcClient | null }) {
  const { busy, error, run } = useIpcAction(client, t);
  const [entries, setEntries] = useState<ErrorEntry[] | null>(null);
  const load = () =>
    void run('errors', async (c) => {
      setEntries(parseErrors(await api.healthErrors(c)));
    });

  return (
    <section className="sec" aria-labelledby="h-errors">
      <div className="sec-h">
        <h2 id="h-errors" className="sec-title">
          {t('errors_title')}
        </h2>
        <button type="button" className="btn btn--sm btn--plain" onClick={load} disabled={client === null || busy !== null}>
          {t('errors_show')}
        </button>
      </div>
      {error && (
        <p role="alert" className="alert">
          {error}
        </p>
      )}
      {entries?.length === 0 && <p className="muted">{t('errors_none')}</p>}
      {entries && entries.length > 0 && (
        <ul className="list list--rows">
          {entries.map((e, index) => (
            <li key={`${e.ts}-${index}`} className="row">
              <span className="grow">
                <span className="row-t break">{e.event || e.source}</span>
                <span className="row-d break">
                  <span title={e.ts}>{formatTimestamp(e.ts, lang)}</span>
                  {e.event && e.source && (
                    <>
                      {' · '}
                      <span>{e.source}</span>
                    </>
                  )}
                  {e.errorType && (
                    <>
                      {' · '}
                      <span>{e.errorType}</span>
                    </>
                  )}
                </span>
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
