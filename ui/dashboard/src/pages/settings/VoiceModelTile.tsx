/**
 * "Stimme": the default voice's model files (Supertonic 3, about 400 MB) — what is there, what is
 * missing, the license that comes with them, and a download started with one click.
 *
 * The click is the consent; the core then runs the download as its own process and the tile polls
 * `voice.model.status` once a second while it runs. Every outcome is said as it is: downloaded
 * (used from Nox's next start, because the voice worker loads its engine once), already there,
 * refused by the privacy mode, or failed with the reason the download gave. While the core is still
 * checking the speech model's files against their pinned hashes (`checking`, a few seconds for the
 * large one, never on its event loop) the tile says so, polls again and offers no download.
 *
 * `kind="hearing"` is the same tile for the speech-recognition model (`voice.hearing.*`).
 */

import { useCallback, useEffect, useState } from 'react';

import { errorText } from '../../../../shared/errors';
import { useRefreshOnConnect } from '../../hooks';
import { type Key, type T, fill, optionLabel, privacyLabel } from '../../i18n';
import { type IpcClient, api } from '../../ipc';
import {
  IDLE_VOICE_MODEL,
  type VoiceModelStatus,
  canDownloadVoiceModel,
  parseVoiceModelStatus,
  voiceModelFraction,
} from '../../model';
import { Tile } from '../../ui';

/** How often the tile asks for progress while a download is running. */
export const VOICE_MODEL_POLL_MS = 1000;

const OUTCOME_KEYS: Record<string, Key> = {
  already_present: 'voicemodel_out_already_present',
  privacy_blocked: 'voicemodel_out_privacy_blocked',
};

const OK_OUTCOMES = new Set(['done', 'already_present']);

/** What to do after a failed download, by what the download said (first match wins). */
const NEXT_STEPS: readonly (readonly [RegExp, Key])[] = [
  [/HTTP (401|403|404|410)\b/, 'voicemodel_next_update'],
  [/HTTP (408|429|5\d\d)\b/, 'voicemodel_next_later'],
  [/Connect|Timeout|NetworkError|ProtocolError|ReadError/, 'voicemodel_next_network'],
  [/PermissionError|OSError/, 'voicemodel_next_disk'],
];

function nextStepKey(detail: string): Key {
  return NEXT_STEPS.find(([pattern]) => pattern.test(detail))?.[1] ?? 'voicemodel_next_retry';
}

type Kind = 'voice' | 'hearing';

interface Copy {
  id: string;
  title: Key;
  hint: Key;
  loading: Key;
  unavailable: Key;
  running: Key;
  done: Key;
  failed: Key;
}

const COPY: Record<Kind, Copy> = {
  voice: {
    id: 'voicemodel',
    title: 'voicemodel_title',
    hint: 'voicemodel_hint',
    loading: 'voicemodel_loading',
    unavailable: 'voicemodel_unavailable',
    running: 'voicemodel_running',
    done: 'voicemodel_out_done',
    failed: 'voicemodel_out_failed',
  },
  hearing: {
    id: 'voicehearing',
    title: 'voicehearing_title',
    hint: 'voicehearing_hint',
    loading: 'voicehearing_loading',
    unavailable: 'voicehearing_unavailable',
    running: 'voicehearing_running',
    done: 'voicehearing_out_done',
    failed: 'voicehearing_out_failed',
  },
};

const REQUESTS = {
  voice: { status: 'voiceModelStatus', download: 'voiceModelDownload' },
  hearing: { status: 'voiceHearingStatus', download: 'voiceHearingDownload' },
} as const;

function mb(bytes: number, lang: string): string {
  return Math.round(bytes / 1e6).toLocaleString(lang);
}

export interface VoiceModelTileProps {
  t: T;
  lang: string;
  client: IpcClient | null;
  kind?: Kind;
}

export function VoiceModelTile({ t, lang, client, kind = 'voice' }: VoiceModelTileProps) {
  const copy = COPY[kind];
  const requests = REQUESTS[kind];
  const [status, setStatus] = useState<VoiceModelStatus | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    async (c: IpcClient, cancelled: () => boolean = () => false) => {
      try {
        const parsed = parseVoiceModelStatus(await api[requests.status](c));
        if (cancelled()) return;
        setStatus(parsed);
        setError('');
      } catch (e) {
        if (cancelled()) return;
        setError(errorText(t(copy.unavailable), e));
      }
    },
    [t, copy, requests],
  );
  useRefreshOnConnect(client, load);

  const running = status?.running ?? false;
  const checking = status?.checking ?? false;
  useEffect(() => {
    if (!client || !(running || checking)) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      void api[requests.status](client)
        .then((reply) => {
          if (!cancelled) setStatus(parseVoiceModelStatus(reply));
        })
        .catch((e: unknown) => {
          if (!cancelled) setError(errorText(t(copy.unavailable), e));
        });
    }, VOICE_MODEL_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [client, running, checking, t, copy, requests]);

  const download = async () => {
    if (!client || busy) return;
    setBusy(true);
    setError('');
    try {
      setStatus(parseVoiceModelStatus(await api[requests.download](client)));
    } catch (e) {
      setError(errorText(t('error_prefix'), e));
    } finally {
      setBusy(false);
    }
  };

  const current = status ?? IDLE_VOICE_MODEL;
  const fraction = voiceModelFraction(current.progress);
  const outcomeKey =
    current.outcome === 'done'
      ? copy.done
      : current.outcome === 'failed'
        ? copy.failed
        : current.outcome
          ? OUTCOME_KEYS[current.outcome]
          : undefined;
  const ok = OK_OUTCOMES.has(current.outcome ?? '');
  const otherEngine =
    current.configuredEngine !== '' && current.configuredEngine !== current.engine;

  return (
    <Tile id={copy.id} title={t(copy.title)} lede={t(copy.hint)}>
      {status === null && !error && <p className="muted">{t(copy.loading)}</p>}
      {kind === 'hearing' && status && status.files === 0 && !status.present && (
        <p className="hint">{t('voicehearing_unpinned')}</p>
      )}

      {status && current.files > 0 && (
        <dl className="facts">
          <dt>{t(kind === 'hearing' ? 'voicehearing_model' : 'voicemodel_engine')}</dt>
          <dd>
            {kind === 'hearing'
              ? current.engine
              : optionLabel(t, 'voice.tts.engine', current.configuredEngine)}
          </dd>
          <dt>{t('voicemodel_files')}</dt>
          <dd>
            {kind === 'hearing'
              ? t(
                  current.present
                    ? 'voicehearing_present'
                    : current.checking
                      ? 'voicehearing_checking'
                      : 'voicehearing_missing',
                )
              : current.present
                ? fill(t('voicemodel_files_present'), current.files)
                : fill(t('voicemodel_files_missing'), current.missing.length, current.files)}
          </dd>
          {!current.present && !current.checking && (
            <>
              <dt>{t('voicemodel_size')}</dt>
              <dd>{fill(t('voicemodel_size_value'), mb(current.missingBytes, lang))}</dd>
            </>
          )}
          <dt>{t('voicemodel_folder')}</dt>
          <dd className="break">
            <code>{current.directory}</code>
          </dd>
          {current.license && (
            <>
              <dt>{t('voicemodel_license')}</dt>
              <dd>{current.license}</dd>
            </>
          )}
        </dl>
      )}

      {current.license === 'OpenRAIL-M' && (
        <p className="hint">{t('voicemodel_license_openrail')}</p>
      )}
      {otherEngine && (
        <p className="hint">
          {fill(
            t('voicemodel_other_engine'),
            optionLabel(t, 'voice.tts.engine', current.configuredEngine),
          )}
        </p>
      )}
      {!current.present && current.downloadBlocked && (
        <p className="hint">
          {fill(t('voicemodel_blocked'), privacyLabel(t, current.privacyMode))}
        </p>
      )}

      {running && (
        <div role="status" aria-live="polite">
          <p>{t(copy.running)}</p>
          <progress
            className="localai-progress"
            aria-label={t('voicemodel_progress_label')}
            max={1}
            value={fraction ?? undefined}
          />
          {fraction !== null && current.progress && (
            <p className="muted">
              {fill(
                t('voicemodel_progress'),
                Math.round(fraction * 100),
                mb(current.progress.total, lang),
                current.progress.index,
                current.progress.count,
              )}
            </p>
          )}
        </div>
      )}

      {!running && outcomeKey && (
        <p role={ok ? 'status' : 'alert'} className={ok ? 'hint' : 'alert'}>
          {fill(t(outcomeKey), current.detail || '–')}
          {current.outcome === 'failed' &&
            current.files > 0 &&
            ` ${t(nextStepKey(current.detail))}`}
        </p>
      )}
      {error && (
        <p role="alert" className="alert">
          {error}
        </p>
      )}

      {current.checking && (
        <p role="status" aria-live="polite" className="muted">
          {t('voicehearing_checking_note')}
        </p>
      )}

      {current.checkFailed && !current.present && (
        <p role="alert" className="alert">
          {t('voicehearing_check_failed')}
        </p>
      )}

      {status && !current.present && !current.checking && current.files > 0 && (
        <div className="tile-actions">
          <button
            type="button"
            className="btn"
            disabled={!client || busy || !canDownloadVoiceModel(current)}
            onClick={() => void download()}
          >
            {t('voicemodel_download')}
          </button>
        </div>
      )}
    </Tile>
  );
}
