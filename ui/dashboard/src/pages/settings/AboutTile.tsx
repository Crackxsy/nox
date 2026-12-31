/**
 * Settings, System: where a new version is found, and the way back into the first start. Nox does
 * not look for versions itself, so nothing is asked of the network until the link is opened.
 */

import { type T, fill } from '../../i18n';
import type { IpcClient } from '../../ipc';

const RELEASES_URL = 'https://github.com/Crackxsy/nox/releases/latest';

export interface AboutTileProps {
  t: T;
  client: IpcClient | null;
  version?: string;
  /** A paired device: setting Nox up belongs to the machine it runs on. */
  device?: boolean;
}

export function AboutTile({ t, client, version, device }: AboutTileProps) {
  return (
    <section className="sec" aria-labelledby="h-about">
      <h2 id="h-about" className="sec-title">
        {t('about_title')}
      </h2>
      {version && <p>{fill(t('about_version'), version)}</p>}
      <p className="hint">{t('about_update_how')}</p>
      <a className="link" href={RELEASES_URL} target="_blank" rel="noreferrer">
        {t('about_update_link')}
      </a>
      {!device && (
        <>
          <p className="hint">{t('about_setup_hint')}</p>
          <button
            type="button"
            className="btn btn--sm"
            disabled={client === null}
            // The shell owns the first start and listens for this.
            onClick={() => window.dispatchEvent(new Event('nox:first-run'))}
          >
            {t('about_setup_again')}
          </button>
        </>
      )}
    </section>
  );
}
