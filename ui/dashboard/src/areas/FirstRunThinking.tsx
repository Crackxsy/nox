/**
 * The first start's "How Nox thinks": what is there is recognised from the health report (a
 * signed-in Claude Code, a local model in Ollama); without a local model the "Local AI" tile
 * offers one, with its size, started only by its button.
 */

import { useCallback, useEffect, useState } from 'react';

import { errorText } from '../../../shared/errors';
import { type Lang, type T } from '../i18n';
import { type IpcClient, api } from '../ipc';
import { parseHealthReport, parseLocalAiStatus } from '../model';
import { LocalAiTile } from '../pages/settings/LocalAiTile';

/** How often the health report is asked again while the models are not checked yet. */
const RECHECK_MS = 2000;
/** The phases of a setup run that bring a model in (a dry run only measures). */
const BRINGING = new Set(['install', 'pull', 'probe', 'write']);
/** Of those, the ones that still have a download ahead: a strict privacy level ends them. */
const DOWNLOADING = new Set(['install', 'pull']);

export interface Thinking {
  known: boolean;
  claude: boolean;
  /** A local model answers now, is set up for the next start, or is on its way. */
  local: 'ready' | 'restart' | 'coming' | 'none';
  /** The running setup has not finished downloading. */
  downloading: boolean;
  error: string;
}

const UNKNOWN: Thinking = { known: false, claude: false, local: 'none', downloading: false, error: '' };

export function useThinking(t: T, client: IpcClient | null): [Thinking, () => void] {
  const [thinking, setThinking] = useState<Thinking>(UNKNOWN);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!client) return;
    let cancelled = false;
    let timer: number | undefined;
    const read = async () => {
      try {
        const [report, setup] = await Promise.all([
          api.healthGet(client),
          api.localAiStatus(client).catch(() => null),
        ]);
        if (cancelled) return;
        const components = parseHealthReport(report)?.components ?? [];
        const status = (name: string) => components.find((c) => c.component === name)?.status;
        const claude = status('ai.claude_code');
        const ollama = status('ai.ollama');
        const run = parseLocalAiStatus(setup);
        const local =
          ollama === 'available'
            ? 'ready'
            : run.outcome === 'done'
              ? 'restart'
              : run.running && BRINGING.has(run.phase)
                ? 'coming'
                : 'none';
        const known = local !== 'none' || (claude !== undefined && ollama !== undefined);
        setThinking({
          known,
          claude: claude === 'available' || claude === 'limited',
          local,
          downloading: local === 'coming' && DOWNLOADING.has(run.phase),
          error: '',
        });
        if (!known) timer = window.setTimeout(() => void read(), RECHECK_MS);
      } catch (e) {
        if (!cancelled) setThinking({ ...UNKNOWN, error: errorText(t('first_think_failed'), e) });
      }
    };
    void read();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [client, attempt, t]);

  const recheck = useCallback(() => setAttempt((n) => n + 1), []);
  return [thinking, recheck];
}

export function ThinkStep({
  t,
  lang,
  client,
  cloudBlocked,
}: {
  t: T;
  lang: Lang;
  client: IpcClient | null;
  /** The privacy level in force keeps Claude out. */
  cloudBlocked: boolean;
}) {
  const [{ known, claude, local, error }, recheck] = useThinking(t, client);

  if (error) {
    return (
      <>
        <p role="alert" className="alert">
          {error}
        </p>
        <button type="button" className="link" onClick={recheck}>
          {t('localai_recheck')}
        </button>
      </>
    );
  }
  if (!known) {
    return (
      <p role="status" className="muted">
        {t('first_think_checking')}
      </p>
    );
  }
  // Claude answers first wherever the level allows it: with a local model too, nothing may say
  // that the questions stay here.
  const claudeFirst = claude && !cloudBlocked && (local === 'ready' || local === 'restart');
  return (
    <>
      {claudeFirst && <p>{t('first_think_claude_first')}</p>}
      {claude && !claudeFirst && <p>{t(cloudBlocked ? 'first_think_claude_blocked' : 'first_think_claude')}</p>}
      {local === 'ready' && !claudeFirst && <p>{t('first_think_local')}</p>}
      {local === 'restart' && <p>{t('first_think_local_restart')}</p>}
      {local === 'none' && !claude && <p>{t('first_think_none')}</p>}
      {local === 'none' && claude && !cloudBlocked && <p className="hint">{t('first_think_optional')}</p>}
      {(local === 'none' || local === 'coming') && <LocalAiTile t={t} lang={lang} client={client} />}
    </>
  );
}
