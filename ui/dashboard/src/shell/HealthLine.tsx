/** The one-line health summary on Heute. Green only when every part is known and available. */

import { type T, fill } from '../i18n';
import type { DashboardState } from '../model';
import { troublesOf } from './presence';

export function HealthLine({ t, state, onDetails }: { t: T; state: DashboardState; onDetails: () => void }) {
  const troubles = troublesOf(state).length;
  const allFine = state.health !== null && state.health.components.every((c) => c.status === 'available');
  const dot = troubles > 0 ? 'warn' : allFine ? 'ok' : 'unknown';
  return (
    <p className="health-line">
      <span className={`dot dot--${dot}`} aria-hidden="true" />
      {state.health === null
        ? t('ux_health_unknown')
        : troubles > 0
          ? fill(troubles === 1 ? t('ux_health_one') : t('ux_health_many'), troubles)
          : t(allFine ? 'ux_health_ok' : 'ux_health_limited')}{' '}
      <button type="button" className="more-link" onClick={onDetails}>
        {t('ux_health_details')}
      </button>
    </p>
  );
}
