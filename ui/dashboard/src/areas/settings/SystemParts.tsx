/**
 * The voice pipeline's live facts, shown on Stimme › Mehr Optionen. The health report and the AI
 * providers, which the old Status page showed as well, are in `HealthParts.tsx`.
 */

import { type T, routingLabel } from '../../i18n';
import type { DashboardState } from '../../model';

/** What the voice pipeline reports right now; Stimme › Mehr Optionen. */
export function VoiceFacts({ t, state }: { t: T; state: DashboardState }) {
  const unknown = t('unknown');
  const voice = state.voice;
  if (!voice) return <p className="muted">{unknown}</p>;
  return (
    <dl className="facts">
      <dt>{t('voice_stt')}</dt>
      <dd>{voice.sttEngine || unknown}</dd>
      <dt>{t('voice_tts')}</dt>
      <dd>{voice.ttsEngine || unknown}</dd>
      <dt>{t('voice_routing')}</dt>
      <dd>{voice.routing ? routingLabel(t, voice.routing) : unknown}</dd>
      <dt>{t('voice_latency')}</dt>
      <dd>{voice.lastLatencyMs === null ? unknown : `${voice.lastLatencyMs} ms`}</dd>
      <dt>{t('voice_listening')}</dt>
      <dd>{voice.listening ? t('capture_on') : t('capture_off')}</dd>
      <dt>{t('voice_speaking')}</dt>
      <dd>{voice.speaking ? t('capture_on') : t('capture_off')}</dd>
    </dl>
  );
}
